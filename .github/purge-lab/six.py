"""mutate.py <lane> <lanes>: plant one bug at a time and see whether the remaining tests notice."""
import json, os, subprocess, sys, time
lane, lanes = int(sys.argv[1]), int(sys.argv[2])
muts = [m for m in json.load(open(".github/purge-lab/mutations.json")) if any(w in m["name"] for w in ("last seen not", "remote scope", "region ignores", "infinite scroll", "double-encoded"))]
for m in muts:
    src = open(m["file"]).read()
    assert src.count(m["old"]) == 1, m["name"]
    open(m["file"], "w").write(src.replace(m["old"], m["new"])); t = time.time()
    if m["file"].startswith("scripts/"):
        cmd, cwd = [sys.executable, "-m", "pytest", "-q", "-x", "--no-header", "tests"], "scripts"
    else:
        cmd, cwd = ["npx", "vitest", "related", "--run", "--bail", "1", "--reporter=dot", os.path.abspath(m["file"])], "src/frontend"
    if os.environ.get("TREE"): cmd = [c.replace(os.getcwd(), os.environ["TREE"]) for c in cmd]
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=900)
    out = (r.stdout + r.stderr).splitlines()
    first = next((l.strip() for l in out if l.strip().startswith(("FAILED", "ERROR", "FAIL"))), out[-1] if out else "")
    print("RESULT", "caught" if r.returncode == 1 else "MISSED" if r.returncode == 0 else f"rc{r.returncode}", f"{time.time()-t:.0f}s", m["name"], "|", first[:200], flush=True)
    open(m["file"], "w").write(src)
