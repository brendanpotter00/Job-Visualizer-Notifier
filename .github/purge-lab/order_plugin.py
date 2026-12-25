"""Temporary: run the test files in a random order (SHUF=<seed>) and refuse outside network calls, naming the test that made one."""
import os, random, socket
_real, _now = socket.getaddrinfo, {"t": "?"}
_ok = {None, "", "localhost", "127.0.0.1", "::1", "0.0.0.0", socket.gethostname()}
def _guard(host, *a, **k):
    h = host.decode() if isinstance(host, bytes) else host
    if h in _ok: return _real(host, *a, **k)
    with open(os.environ["NETLOG"], "a") as f: f.write(f"{h} {_now['t']}\n")
    raise socket.gaierror(socket.EAI_NONAME, f"network blocked in tests: {h}")
socket.getaddrinfo = _guard
def pytest_runtest_logstart(nodeid, location): _now["t"] = nodeid
def pytest_collection_modifyitems(items):
    files = {}
    for i in items: files.setdefault(i.nodeid.split("::")[0], []).append(i)
    order = sorted(files); random.Random(int(os.environ["SHUF"])).shuffle(order)
    items[:] = [i for f in order for i in files[f]]
