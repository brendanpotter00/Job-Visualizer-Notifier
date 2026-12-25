"""run_mut.py <plan.json> <old tree> <lane> <lanes>: plant each bug; do surviving tests notice, and if not, would a deleted one?"""
import json, os, subprocess, sys, time
plan, old, lane, lanes = json.load(open(sys.argv[1])), sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
CWD = {"be": "src/backend", "scripts": "scripts"}
def run(tree, s, nodes, par):
    cmd = [sys.executable, "-m", "pytest", "-q", "-x", "--no-header", "--timeout", "60", "-p", "no:cacheprovider"] + (["-n", "4", "--dist", "loadfile"] if par else []) + nodes
    try: r = subprocess.run(cmd, cwd=f"{tree}/{CWD[s]}", capture_output=True, text=True, timeout=240)
    except subprocess.TimeoutExpired: return 1, "timeout"
    out = r.stdout.splitlines(); return r.returncode, next((l for l in out if l.startswith(("FAILED", "ERROR"))), out[-1] if out else r.stderr[-200:])
here = os.getcwd(); text = {}
def exists(s, node):
    f = f"{CWD[s]}/{node.split('::')[0]}"
    if f not in text: text[f] = open(f).read() if os.path.exists(f) else ""
    return f"def {node.split('::')[-1]}(" in text[f]
for i, p in enumerate(plan):
    if i % lanes != lane: continue
    t = time.time(); src = open(p["f"], "rb").read(); new = src[:p["a"]] + p["new"].encode() + src[p["z"]:]
    assert open(f"{old}/{p['f']}", "rb").read() == src, p["f"]
    open(p["f"], "wb").write(new); res = "MISSED"; why = ""
    kept = [x for x in p["keep"] if exists(p["s"], x)]; first, rest = kept[:30], kept[30:500]
    for nodes, par in ((first, False), (rest, p["s"] == "be")):
        if not nodes: continue
        rc, why = run(here, p["s"], nodes, par)
        if rc != 0: res = "caught" if rc == 1 else f"rc{rc}"; break
    if res == "MISSED":
        open(f"{old}/{p['f']}", "wb").write(new); rc, why = run(old, p["s"], p["dead"], False); res = "LOST" if rc == 1 else "nobody" if rc == 0 else f"deadrc{rc}"
        open(f"{old}/{p['f']}", "wb").write(src)
    open(p["f"], "wb").write(src); ctl = ""
    if res == "caught" and i % 5 == 0:  # the same tests must pass without the bug, or "caught" means nothing
        rc, w = run(here, p["s"], nodes, par); ctl = "ok" if rc == 0 else f"CONTROL FAILED {w[:120]}"
    print("AUTO", json.dumps({"r": res, "t": round(time.time() - t), "f": p["f"], "n": p["n"], "k": p["k"], "was": src[p["a"]:p["z"]].decode()[:120], "new": p["new"][:60], "nkeep": p["nkeep"], "for": p.get("for"), "ctl": ctl, "dead": p["dead"][:4] if res in ("LOST", "nobody") else [], "why": why[:300] if res != "nobody" else ""}), flush=True)
