"""Lab only: per-phase, per-file and per-worker timing for a pytest run (controller side)."""
import collections, json, os, time

phase = collections.Counter(); files = collections.defaultdict(collections.Counter)
workers = collections.defaultdict(lambda: [None, None, 0.0]); tests = collections.Counter(); T0 = time.time()

def pytest_runtest_logreport(report):
    if os.environ.get("PYTEST_XDIST_WORKER"):
        return
    f = report.nodeid.split("::")[0]
    phase[report.when] += report.duration
    files[f][report.when] += report.duration
    tests[report.nodeid] += report.duration
    w = getattr(getattr(report, "node", None), "gateway", None)
    w = w.id if w else "main"
    now = time.time() - T0
    s = workers[w]
    s[0] = now if s[0] is None else s[0]; s[1] = now; s[2] += report.duration

def pytest_terminal_summary(terminalreporter):
    if os.environ.get("PYTEST_XDIST_WORKER"):
        return
    tr = terminalreporter
    tr.write_line("LAB phases " + json.dumps({k: round(v, 1) for k, v in phase.items()}))
    for w, (a, b, c) in sorted(workers.items()):
        tr.write_line(f"LAB worker {w} first={a:.1f} last={b:.1f} busy={c:.1f}")
    tot = sorted(((sum(c.values()), f, dict(c)) for f, c in files.items()), reverse=True)
    for t, f, c in tot[:25]:
        tr.write_line(f"LAB file {t:7.1f}s setup={c.get('setup',0):6.1f} call={c.get('call',0):6.1f} {f}")
    for n, t in tests.most_common(25):
        tr.write_line(f"LAB test {t:6.2f}s {n}")
    out = os.environ.get("LAB_OUT")
    if out:
        json.dump({"phases": phase, "files": {f: dict(c) for f, c in files.items()}, "tests": tests,
                   "workers": {w: v for w, v in workers.items()}}, open(out, "w"))
