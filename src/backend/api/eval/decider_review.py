"""The Decider review queue: pick up to 50 jobs, render one page, read the picks back.

Used by the `decider-review` skill (.claude/skills/decider-review/) through the
``review-build`` / ``review-serve`` / ``review-apply`` commands in ``decider_eval.py``.

* `build_queue` picks jobs from a `run` predictions file against the
  golden set: every job where Opus gold and Decider disagree (category, level,
  primary subcategory, or the subcategory set), then low-confidence answers,
  spread across categories by round-robin. Jobs already decided are skipped.
* `render_html` writes ONE self-contained page. Per job, a box at the top shows
  both answers side by side (Opus: labels + its two-sentence why; Decider:
  labels + probabilities), radio buttons (Opus / Decider / neither) and a note.
  The job description goes below the box. Job text is untrusted scraped data:
  it is embedded as escaped JSON and rendered with textContent, never as HTML.
* Decisions save as JSONL two ways: `serve` (a loopback-only server that writes
  the file on every change) or the page's Download button when it is opened
  from a static server. The page also keeps a draft in localStorage when the
  view allows it; when it can save nowhere (no server, no storage) or a server
  save fails, it shows a NOT SAVED banner and asks before closing.
* `read_decisions` / `apply_decisions` read the picks back: picks for Opus or
  Decider become human-verified eval rows; "neither" rows keep the note and
  are listed for hand labelling.
"""

from __future__ import annotations

import json
import threading
from collections import defaultdict
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast

from .decider_eval import _filter_consistent, key

MAX_QUEUE = 50
LOW_CATEGORY_P = 0.9
LOW_LEVEL_P = 0.6
LOW_SUBCATEGORY_P = 0.5
PICKS = ("opus", "decider", "neither")
_MAX_POST_BYTES = 2_000_000


def _primary(subs: Any) -> str | None:
    return subs[0] if isinstance(subs, list) and subs else None


def _reasons(g: dict[str, Any], p: dict[str, Any]) -> list[str]:
    gold = g["gold"]
    out = []
    if p.get("category") != gold["category"]:
        out.append("category")
    if not _filter_consistent(p.get("level"), gold["level"]):
        out.append("level")
    gs, ps = gold.get("subcategories") or [], p.get("subcategories") or []
    if _primary(gs) != _primary(ps):
        out.append("subcategory")
    elif set(gs) != set(ps):
        out.append("second subcategory")
    cat_p = (p.get("category_probs") or {}).get(p.get("category"), 1.0)
    lvl_p = (p.get("level_probs") or {}).get(p.get("level"), 1.0)
    sub_p = (p.get("subcategory_probs") or {}).get(_primary(ps) or "none", 1.0)
    if cat_p < LOW_CATEGORY_P:
        out.append("low category confidence")
    if lvl_p < LOW_LEVEL_P:
        out.append("low level confidence")
    if p.get("subcategory_probs") and sub_p < LOW_SUBCATEGORY_P:
        out.append("low subcategory confidence")
    return out


def _priority(reasons: list[str]) -> int:
    for rank, r in enumerate(("category", "subcategory", "level", "second subcategory")):
        if r in reasons:
            return rank
    return 4  # low confidence only


def build_queue(
    golden: list[dict[str, Any]],
    preds: list[dict[str, Any]],
    *,
    reviewed: set[tuple[str, str]] | None = None,
    limit: int = MAX_QUEUE,
) -> list[dict[str, Any]]:
    """Up to `limit` jobs, disagreements first, spread across gold categories."""
    by_key = {key(p): p for p in preds if "error" not in p}
    reviewed = reviewed or set()
    buckets: dict[str, list[tuple[int, float, dict[str, Any]]]] = defaultdict(list)
    for g in golden:
        if g["gold"].get("fits_no_category") or key(g) in reviewed:
            continue
        p = by_key.get(key(g))
        if p is None:
            continue
        reasons = _reasons(g, p)
        if not reasons:
            continue
        top_p = (p.get("category_probs") or {}).get(p.get("category"), 1.0)
        entry = _entry(g, p, reasons)
        buckets[g["gold"]["category"]].append((_priority(reasons), top_p, entry))
    for b in buckets.values():
        b.sort(key=lambda t: (t[0], t[1], t[2]["job_listing_id"]))
    # round-robin over categories, each pass taking the next best from each
    queue: list[dict[str, Any]] = []
    order = sorted(buckets, key=lambda c: (-len(buckets[c]), c))
    while len(queue) < limit and any(buckets.values()):
        for cat in order:
            if buckets[cat] and len(queue) < limit:
                queue.append(buckets[cat].pop(0)[2])
    queue.sort(key=lambda e: (_priority(e["reasons"]), e["gold_category"]))
    return queue


def _top(probs: dict[str, float] | None, k: int = 3) -> list[list[Any]]:
    items = sorted((probs or {}).items(), key=lambda kv: -kv[1])[:k]
    return [[o, round(p, 3)] for o, p in items]


def _entry(g: dict[str, Any], p: dict[str, Any], reasons: list[str]) -> dict[str, Any]:
    gold = g["gold"]
    return {
        "source_id": g["source_id"], "job_listing_id": g["job_listing_id"],
        "title": g.get("title"), "company": g.get("company"),
        "location": g.get("raw_location"), "split": g.get("split"),
        "description": g.get("clean_description") or "",
        "reasons": reasons, "gold_category": gold["category"],
        "opus": {"category": gold["category"], "level": gold["level"],
                 "subcategories": gold.get("subcategories") or [], "why": gold.get("why")},
        "decider": {
            "category": p.get("category"), "level": p.get("level"),
            "subcategories": p.get("subcategories") or [],
            "category_top": _top(p.get("category_probs")),
            "level_top": _top(p.get("level_probs")),
            "subcategory_top": _top(p.get("subcategory_probs"), 4),
            "rubric": f"{p.get('rubric_version')}.{p.get('rubric_hash')}",
        },
    }


# --- the page -------------------------------------------------------------------
def _json_for_script(obj: Any) -> str:
    # Safe inside <script type="application/json">: no "</script>", no "<!--".
    return (json.dumps(obj, ensure_ascii=False)
            .replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026"))


def render_html(
    queue: list[dict[str, Any]], *, title: str, run_label: str,
    serve_command: str | None = None,
) -> str:
    """`serve_command` is shown on the page when it cannot save (opened without
    the server, in a view with no browser storage), so the reviewer knows how
    to open it properly."""
    meta = {"title": title, "run": run_label, "serve_command": serve_command,
            "built_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")}
    return (_PAGE
            .replace("__TITLE__", _html_text(title))
            .replace("__DATA__", _json_for_script({"meta": meta, "jobs": queue})))


def _html_text(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# --- decisions --------------------------------------------------------------------
def validate_decision(d: Any) -> str | None:
    if not isinstance(d, dict):
        return "not an object"
    if not d.get("source_id") or not d.get("job_listing_id"):
        return "missing ids"
    if d.get("pick") not in PICKS:
        return f"pick must be one of {PICKS}"
    if d.get("note") is not None and not isinstance(d["note"], str):
        return "note must be a string"
    return None


def read_decisions(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            d = json.loads(line)
            if validate_decision(d) is None:
                out.append(d)
    return out


def write_decisions(path: Path, decisions: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        for d in decisions:
            fh.write(json.dumps(d, ensure_ascii=False) + "\n")
    tmp.replace(path)


def apply_decisions(decisions: list[dict[str, Any]], queue: list[dict[str, Any]]) -> dict[str, Any]:
    """Turn picks into human-verified eval rows.

    Opus or Decider picked -> that answer's labels, `label_source: human_pick`.
    "neither" -> no labels; listed in `needs_label` with the note."""
    by_key = {key(e): e for e in queue}
    rows, needs_label, unknown = [], [], 0
    for d in decisions:
        e = by_key.get(key(d))
        if e is None:
            unknown += 1
            continue
        base = {"source_id": d["source_id"], "job_listing_id": d["job_listing_id"],
                "title": e.get("title"), "note": d.get("note") or None, "pick": d["pick"],
                "decided_at": d.get("decided_at")}
        if d["pick"] == "neither":
            needs_label.append(base)
            continue
        ans = e[d["pick"]]
        rows.append({**base, "label_source": "human_pick",
                     "category": ans["category"], "level": ans["level"],
                     "subcategories": ans["subcategories"], "decider_rubric": e["decider"]["rubric"]})
    picks = {p: sum(1 for d in decisions if d["pick"] == p) for p in PICKS}
    return {"rows": rows, "needs_label": needs_label, "picks": picks,
            "unknown_jobs": unknown, "decided": len(decisions), "queue": len(queue)}


# --- the loopback server ------------------------------------------------------------
def make_server(page_path: Path, decisions_path: Path, port: int) -> ThreadingHTTPServer:
    """GET / -> the page; GET /api/decisions -> current decisions; POST
    /api/decisions -> merge the posted ones over them by job (decisions for jobs
    outside the current queue are kept). Binds 127.0.0.1 only: it writes a file
    and has no auth."""
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:  # quiet
            return

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            if self.path in ("/", "/index.html"):
                self._send(200, page_path.read_bytes(), "text/html; charset=utf-8")
            elif self.path == "/api/decisions":
                body = json.dumps(read_decisions(decisions_path)).encode()
                self._send(200, body, "application/json")
            else:
                self._send(404, b"not found", "text/plain")

        def do_POST(self) -> None:  # noqa: N802
            if self.path != "/api/decisions":
                self._send(404, b"not found", "text/plain")
                return
            port_ = cast(tuple[str, int], self.server.server_address)[1]
            origin = self.headers.get("Origin")
            if origin is not None and origin not in (
                f"http://127.0.0.1:{port_}", f"http://localhost:{port_}",
            ):
                self._send(403, b"cross-origin", "text/plain")
                return
            ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if ctype != "application/json":
                self._send(415, b"need application/json", "text/plain")
                return
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0 or n > _MAX_POST_BYTES:
                self._send(413, b"bad size", "text/plain")
                return
            try:
                data = json.loads(self.rfile.read(n))
            except ValueError:
                self._send(400, b"bad json", "text/plain")
                return
            if not isinstance(data, list) or any(validate_decision(d) for d in data):
                self._send(400, b"bad decisions", "text/plain")
                return
            keep = ("source_id", "job_listing_id", "pick", "note", "decided_at", "title")
            clean = [{k: d.get(k) for k in keep} for d in data]
            with lock:
                merged = {(d["source_id"], d["job_listing_id"]): d
                          for d in read_decisions(decisions_path)}
                merged.update({(d["source_id"], d["job_listing_id"]): d for d in clean})
                write_decisions(decisions_path, list(merged.values()))
            self._send(200, json.dumps({"saved": len(merged)}).encode(), "application/json")

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


_PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
:root{--bg:#fafaf9;--fg:#1c1917;--muted:#78716c;--line:#e7e5e4;--card:#fff;--opus:#eef2ff;--dec:#ecfdf5;--diff:#fef3c7;--pick:#1d4ed8}
@media (prefers-color-scheme:dark){:root{--bg:#121212;--fg:#e7e5e4;--muted:#a8a29e;--line:#2e2b29;--card:#1b1a19;--opus:#1e2235;--dec:#13261f;--diff:#3b2f12;--pick:#60a5fa}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.5 -apple-system,system-ui,sans-serif}
header{position:sticky;top:0;background:var(--bg);border-bottom:1px solid var(--line);padding:10px 16px;z-index:2;display:flex;gap:12px;align-items:center;flex-wrap:wrap}
header h1{font-size:16px;margin:0}#status{color:var(--muted);font-size:12px}
button{font:inherit;padding:6px 12px;border-radius:6px;border:1px solid var(--line);background:var(--card);color:var(--fg);cursor:pointer}
main{max-width:1100px;margin:0 auto;padding:16px}
.job{background:var(--card);border:1px solid var(--line);border-radius:10px;margin:0 0 18px;padding:14px}
.job.done{opacity:.75}.head{display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap}
.title{font-weight:600;font-size:15px}.sub{color:var(--muted);font-size:12px}
.tags span{display:inline-block;font-size:11px;padding:1px 6px;border-radius:9px;background:var(--diff);margin:2px 4px 0 0}
.box{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin:10px 0}
@media (max-width:700px){.box{grid-template-columns:1fr}}
.side{border:1px solid var(--line);border-radius:8px;padding:10px}.side.opus{background:var(--opus)}.side.decider{background:var(--dec)}
.side h3{margin:0 0 6px;font-size:13px}.side.chosen{outline:2px solid var(--pick)}
dl{display:grid;grid-template-columns:110px 1fr;gap:2px 8px;margin:0}dt{color:var(--muted)}dd{margin:0}
dd.diff{background:var(--diff);border-radius:4px;padding:0 4px}
.why{margin-top:6px;font-size:13px}.probs{color:var(--muted);font-size:12px}
.pick{display:flex;gap:16px;flex-wrap:wrap;align-items:center;margin:6px 0}
textarea{width:100%;min-height:44px;font:inherit;padding:6px;border-radius:6px;border:1px solid var(--line);background:var(--bg);color:var(--fg)}
details{margin-top:8px}summary{cursor:pointer;color:var(--muted)}
.desc{white-space:pre-wrap;max-height:420px;overflow:auto;border-top:1px solid var(--line);padding-top:8px;margin-top:6px;font-size:13px}
#warn{margin:0;padding:10px 16px;background:#b91c1c;color:#fff;font-weight:600}
#warn code{font-weight:400;background:rgba(0,0,0,.25);padding:1px 4px;border-radius:4px;word-break:break-all}
#status.bad{color:#b91c1c;font-weight:600}
</style></head><body>
<header><h1 id="h"></h1><span id="status"></span>
<button id="save">Download decisions.jsonl</button><button id="next">Next undecided</button></header>
<p id="warn" hidden></p>
<main id="list"></main>
<script type="application/json" id="data">__DATA__</script>
<script>
(function(){
var data=JSON.parse(document.getElementById('data').textContent);
var jobs=data.jobs, meta=data.meta;
var storeKey='decider-review:'+meta.title+':'+meta.built_at;
var decisions={};
function k(j){return j.source_id+'\u0000'+j.job_listing_id;}
// Where picks can be kept: the server (writes the JSONL) or, failing that, a
// browser draft. Some views (a file opened in an app's preview pane) allow
// neither, and the page must say so instead of claiming it saved.
var storageOK=false;
try{localStorage.setItem(storeKey+':probe','1');localStorage.removeItem(storeKey+':probe');storageOK=true;}catch(e){}
if(storageOK){try{var saved=JSON.parse(localStorage.getItem(storeKey)||'{}');if(saved&&typeof saved==='object')decisions=saved;}catch(e){}}
var serverMode=false, serverChecked=false, lastSaveFailed=false;
function el(tag,cls,text){var e=document.createElement(tag);if(cls)e.className=cls;if(text!=null)e.textContent=text;return e;}
function fmtSubs(s){return (s&&s.length)?s.join(', '):'none';}
function fmtTop(t){return t.map(function(x){return x[0]+' '+x[1].toFixed(2);}).join(' · ');}
function row(dl,label,value,diff){dl.appendChild(el('dt',null,label));var d=el('dd',diff?'diff':null,value);dl.appendChild(d);}
function render(){
  document.getElementById('h').textContent=meta.title;
  var list=document.getElementById('list');list.textContent='';
  jobs.forEach(function(j,i){
    var d=decisions[k(j)]||{};
    var card=el('section','job'+(d.pick?' done':''));card.id='job-'+i;
    var head=el('div','head');var left=el('div');
    left.appendChild(el('div','title',(i+1)+'. '+(j.title||'')));
    left.appendChild(el('div','sub',[j.company,j.location,j.split,j.source_id+' / '+j.job_listing_id].filter(Boolean).join(' · ')));
    var tags=el('div','tags');j.reasons.forEach(function(r){tags.appendChild(el('span',null,r));});left.appendChild(tags);
    head.appendChild(left);card.appendChild(head);
    var box=el('div','box');
    var o=j.opus,dc=j.decider;
    var so=el('div','side opus'+(d.pick==='opus'?' chosen':''));so.appendChild(el('h3',null,'Opus (gold)'));
    var dl=el('dl');row(dl,'category',o.category,o.category!==dc.category);row(dl,'level',o.level,o.level!==dc.level);
    row(dl,'subcategories',fmtSubs(o.subcategories),fmtSubs(o.subcategories)!==fmtSubs(dc.subcategories));so.appendChild(dl);
    so.appendChild(el('div','why',o.why||''));
    var sd=el('div','side decider'+(d.pick==='decider'?' chosen':''));sd.appendChild(el('h3',null,'Decider ('+dc.rubric+')'));
    var dl2=el('dl');row(dl2,'category',dc.category,o.category!==dc.category);row(dl2,'level',dc.level,o.level!==dc.level);
    row(dl2,'subcategories',fmtSubs(dc.subcategories),fmtSubs(o.subcategories)!==fmtSubs(dc.subcategories));sd.appendChild(dl2);
    var p=el('div','probs');
    p.appendChild(el('div',null,'category: '+fmtTop(dc.category_top)));
    p.appendChild(el('div',null,'level: '+fmtTop(dc.level_top)));
    if(dc.subcategory_top.length)p.appendChild(el('div',null,'subcategory: '+fmtTop(dc.subcategory_top)));
    sd.appendChild(p);
    box.appendChild(so);box.appendChild(sd);card.appendChild(box);
    var pick=el('div','pick');pick.appendChild(el('strong',null,'Which is right?'));
    [['opus','Opus'],['decider','Decider'],['neither','Neither']].forEach(function(opt){
      var lab=el('label');var r=document.createElement('input');r.type='radio';r.name='p'+i;r.value=opt[0];r.checked=d.pick===opt[0];
      r.addEventListener('change',function(){setPick(j,opt[0]);});lab.appendChild(r);lab.appendChild(document.createTextNode(' '+opt[1]));pick.appendChild(lab);
    });
    card.appendChild(pick);
    var ta=document.createElement('textarea');ta.placeholder='Note (optional): what is right, and why';ta.value=d.note||'';
    ta.addEventListener('change',function(){setNote(j,ta.value);});card.appendChild(ta);
    var det=document.createElement('details');det.open=i<1;det.appendChild(el('summary',null,'Job description'));
    det.appendChild(el('div','desc',j.description||'(no description captured; title only)'));card.appendChild(det);
    list.appendChild(card);
  });
  status();
}
function now(){return new Date().toISOString();}
function setPick(j,v){var d=decisions[k(j)]||{};d.pick=v;d.decided_at=now();decisions[k(j)]=d;persist();render();}
function setNote(j,v){var d=decisions[k(j)]||{};d.note=v;decisions[k(j)]=d;persist();}
function asList(){return jobs.filter(function(j){var d=decisions[k(j)];return d&&d.pick;}).map(function(j){var d=decisions[k(j)];
  return {source_id:j.source_id,job_listing_id:j.job_listing_id,title:j.title,pick:d.pick,note:d.note||null,decided_at:d.decided_at||null};});}
function notSaving(){return serverChecked&&((!serverMode&&!storageOK)||lastSaveFailed);}
function status(msg){
  var n=asList().length, s=document.getElementById('status');
  var where=serverMode?(lastSaveFailed?'NOT SAVED: the last save to the file failed':'saving to the local file')
    :(storageOK?'draft kept in this browser only; use Download':'NOT SAVED anywhere');
  s.textContent=n+' of '+jobs.length+' decided · '+where+(msg?' · '+msg:'');
  s.className=notSaving()?'bad':'';
  var w=document.getElementById('warn');
  w.hidden=!notSaving();
  if(notSaving()){
    w.textContent='';
    w.appendChild(document.createTextNode(serverMode
      ?'The server rejected or missed the last save, so recent picks are only on this page. Check the terminal running review-serve, then pick again or use Download. '
      :'Your picks are NOT being saved: this page is not connected to review-serve, and this view cannot keep a browser draft. Start the server and open the page from it: '));
    if(!serverMode){var c=el('code',null,meta.serve_command||'PYTHONPATH=. python -m src.backend.api.eval.decider_eval review-serve --page <page> --decisions <file>');w.appendChild(c);
      w.appendChild(document.createTextNode(' then http://127.0.0.1:8766/ . Until then, use Download before closing.'));}
  }
}
function persist(){
  if(storageOK){try{localStorage.setItem(storeKey,JSON.stringify(decisions));}catch(e){storageOK=false;}}
  if(!serverMode){status();return;}
  fetch('api/decisions',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(asList())})
   .then(function(r){lastSaveFailed=!r.ok;status(r.ok?'saved':'save failed ('+r.status+')');})
   .catch(function(){lastSaveFailed=true;status('save failed');});
}
window.addEventListener('beforeunload',function(e){
  if(asList().length&&notSaving()){e.preventDefault();e.returnValue='';}
});
document.getElementById('save').addEventListener('click',function(){
  var text=asList().map(function(d){return JSON.stringify(d);}).join('\n')+'\n';
  var a=document.createElement('a');a.href=URL.createObjectURL(new Blob([text],{type:'application/x-ndjson'}));a.download='decisions.jsonl';
  document.body.appendChild(a);a.click();a.remove();
});
document.getElementById('next').addEventListener('click',function(){
  for(var i=0;i<jobs.length;i++){var d=decisions[k(jobs[i])];if(!d||!d.pick){document.getElementById('job-'+i).scrollIntoView({behavior:'smooth'});return;}}
});
fetch('api/decisions').then(function(r){if(!r.ok)throw 0;return r.json();}).then(function(list){
  serverMode=true;serverChecked=true;list.forEach(function(d){decisions[d.source_id+'\u0000'+d.job_listing_id]={pick:d.pick,note:d.note,decided_at:d.decided_at};});render();
}).catch(function(){serverChecked=true;render();});
render();
})();
</script></body></html>
"""
