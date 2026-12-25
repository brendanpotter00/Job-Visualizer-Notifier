"""run_ts.py <plan.json> <old tree> <lane> <lanes>: plant each bug; do surviving test files notice, and if not, would a deleted or trimmed test?"""
import json, os, subprocess, sys, tempfile, time
plan, old, lane, lanes = json.load(open(sys.argv[1])), sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
here = os.getcwd(); tmp = tempfile.mkdtemp()
def run(tree, files, bail=True):
    out = f"{tmp}/r.json"
    if os.path.exists(out): os.remove(out)
    cmd = ["node", f"{here}/node_modules/vitest/vitest.mjs", "--run", "--reporter=json", f"--outputFile={out}", "--testTimeout=20000"] + (["--bail", "1"] if bail else []) + files
    try: r = subprocess.run(cmd, cwd=f"{tree}/src/frontend", capture_output=True, text=True, timeout=400)
    except subprocess.TimeoutExpired: return 1, [("timeout", "timeout")], "timeout"
    failed = []; why = ""
    if os.path.exists(out):
        for f in json.load(open(out))["testResults"]:
            nm = f["name"].split("/src/frontend/")[-1]
            if f["status"] == "failed" and not any(a["status"] == "failed" for a in f["assertionResults"]): failed.append((nm, "(file)")); why = why or (f.get("message") or "")[:200]
            for a in f["assertionResults"]:
                if a["status"] == "failed": failed.append((nm, " > ".join(a["ancestorTitles"] + [a["title"]]))); why = why or (a["failureMessages"] or [""])[0][:200]
    return r.returncode, failed, why or (r.stdout + r.stderr)[-200:] if r.returncode else ""
for i, p in enumerate(plan):
    if i % lanes != lane: continue
    t = time.time(); src = open(p["f"], "rb").read(); new = src[:p["a"]] + p["new"].encode() + src[p["z"]:]
    assert open(f"{old}/{p['f']}", "rb").read() == src, p["f"]
    open(p["f"], "wb").write(new); res = "MISSED"; failed = []; why = ""
    for files in (p["keep"][:4], p["keep"][4:]):
        if not files: continue
        rc, failed, why = run(here, files)
        if rc: res = "caught"; break
    if res == "MISSED":
        open(f"{old}/{p['f']}", "wb").write(new); gone = {tuple(g) for g in p["gone"]}
        rc, failed, why = run(old, sorted({g[0] for g in p["gone"]}), bail=False)
        res = "nobody" if not rc else "LOST" if gone & set(failed) else "old suite only"
        failed = [f for f in failed if f in gone] or failed
        open(f"{old}/{p['f']}", "wb").write(src)
    open(p["f"], "wb").write(src); ctl = ""
    if res == "caught" and i % 7 == 0:  # the same files must pass without the bug, or "caught" means nothing
        rc, f2, w2 = run(here, files); ctl = "ok" if not rc else f"CONTROL FAILED {f2[:2]} {w2[:100]}"
    print("AUTO", json.dumps({"r": res, "t": round(time.time() - t), "f": p["f"], "n": p["n"], "k": p["k"], "was": p["was"], "new": p["new"][:60], "nkeep": p["nkeep"], "for": p["for"], "ctl": ctl, "dead": [" :: ".join(f) for f in failed[:4]] if res in ("LOST", "old suite only") else [g[1] for g in p["gone"][:2]] if res == "nobody" else [], "why": why[:220] if res != "nobody" else ""}), flush=True)
