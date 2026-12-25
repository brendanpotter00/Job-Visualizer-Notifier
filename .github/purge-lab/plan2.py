"""plan2.py <new tree> <old tree> <coverage dir> <out dir> <seed>: small bugs on the lines the deleted tests ran, with who ran each line.
For each deleted test, pick up to N bugs on the lines the fewest surviving tests run."""
import ast, collections as C, json, os, random, re, sqlite3, subprocess, sys
REPO, OLD, COV, OUT, SEED = sys.argv[1:6]; random.seed(int(SEED))
# how many bugs per target test: (deleted, trimmed)
WANT = {"be": (2, 4), "scripts": (5, 5)}
def tests(tree, f):
    out = {}
    if not os.path.exists(f"{tree}/{f}"): return out
    def rec(n, p):
        for c in n.body:
            if isinstance(c, ast.ClassDef): rec(c, p + [c.name])
            elif isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef)) and c.name.startswith("test"):
                if isinstance(c.body[0], ast.Expr) and isinstance(c.body[0].value, ast.Constant): c.body = c.body[1:] or [ast.Pass()]
                out["::".join([f] + p + [c.name])] = ast.dump(c)
    rec(ast.parse(open(f"{tree}/{f}").read()), []); return out
STATE = {}
for f in subprocess.run(["git", "ls-files", "src/backend/api/tests/*.py", "scripts/tests/*.py"], cwd=OLD, capture_output=True, text=True).stdout.split():
    o, n = tests(OLD, f), tests(REPO, f)
    for k in o:
        if k not in n: STATE[k] = "deleted"
        elif n[k] != o[k]: STATE[k] = "trimmed"
print({x: sum(v == x for v in STATE.values()) for x in ("deleted", "trimmed")})
CMP = {ast.Lt: "<=", ast.LtE: "<", ast.Gt: ">=", ast.GtE: ">", ast.Eq: "!=", ast.NotEq: "==", ast.Is: "is not", ast.IsNot: "is", ast.In: "not in", ast.NotIn: "in"}
SQL = [(r"\bAND\b", "OR"), (r"\bDESC\b", "ASC"), (r"\bIS NOT NULL\b", "IS NULL"), (r"\bIS NULL\b", "IS NOT NULL"), (r">=", ">"), (r"<=", "<"), (r"\bNOT EXISTS\b", "EXISTS"), (r"\bLIMIT 1\b", "LIMIT 2"), (r"\bCOALESCE\(", "NULLIF("), (r"\bDO UPDATE SET\b", "DO UPDATE SET id = EXCLUDED.id, ")]
def pymuts(path):
    src = open(f"{REPO}/{path}").read(); L = src.split("\n"); off = [0]
    for l in L: off.append(off[-1] + len(l.encode()) + 1)
    b = src.encode(); out = []; pos = lambda ln, c: off[ln - 1] + c
    def add(a, z, new, stmt, kind): out.append((a, z, new, stmt.lineno, kind))
    def walk(n, stmt):
        if isinstance(n, ast.stmt): stmt = n
        if isinstance(n, ast.Expr):
            if isinstance(n.value, ast.Constant): return
            t = ast.unparse(n.value)
            if re.match(r"(await )?(logger|logging|log|print|warnings)\b", t): return
            if isinstance(n.value, (ast.Call, ast.Await)): add(pos(n.lineno, n.col_offset), pos(n.end_lineno, n.end_col_offset), "pass", stmt, "drop call")
        if isinstance(n, ast.Call) and re.match(r"(logger|logging|warnings)\b", ast.unparse(n.func)): return
        if isinstance(n, ast.Raise): return
        if isinstance(n, ast.Compare) and len(n.ops) == 1 and type(n.ops[0]) in CMP:
            a, z = pos(n.left.end_lineno, n.left.end_col_offset), pos(n.comparators[0].lineno, n.comparators[0].col_offset); mid = b[a:z].decode()
            if "(" not in mid and ")" not in mid and "#" not in mid: add(a, z, f" {CMP[type(n.ops[0])]} ", stmt, "flip compare")
        if isinstance(n, ast.BoolOp) and len(n.values) == 2:
            a, z = pos(n.values[0].end_lineno, n.values[0].end_col_offset), pos(n.values[1].lineno, n.values[1].col_offset); mid = b[a:z].decode(); w, r = ("and", "or") if isinstance(n.op, ast.And) else ("or", "and")
            if mid.count(w) == 1 and "#" not in mid: add(a, z, mid.replace(w, r), stmt, "and/or")
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not): add(pos(n.lineno, n.col_offset), pos(n.operand.lineno, n.operand.col_offset), "", stmt, "drop not")
        if isinstance(n, (ast.If, ast.IfExp)) and isinstance(n.test, (ast.Name, ast.Call, ast.Attribute)): add(pos(n.test.lineno, n.test.col_offset), pos(n.test.lineno, n.test.col_offset), "not ", stmt, "negate if")
        if isinstance(n, ast.Constant) and type(n.value) in (bool, int) and n.lineno == n.end_lineno: add(pos(n.lineno, n.col_offset), pos(n.lineno, n.end_col_offset), str(not n.value) if isinstance(n.value, bool) else str(n.value + 1), stmt, "constant")
        if isinstance(n, ast.Return) and n.value is not None and not (isinstance(n.value, ast.Constant) and n.value.value is None): add(pos(n.value.lineno, n.value.col_offset), pos(n.value.end_lineno, n.value.end_col_offset), "None", stmt, "return None") if b[pos(n.value.lineno, n.value.col_offset) - 1:pos(n.value.lineno, n.value.col_offset)] != b"(" else None
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and re.search(r"\b(SELECT|UPDATE|INSERT|DELETE|WHERE|FROM)\b", n.value):
            a, z = pos(n.lineno, n.col_offset), pos(n.end_lineno, n.end_col_offset); s = b[a:z].decode()
            for pat, new in SQL:
                for m in re.finditer(pat, s):
                    p = a + len(s[:m.start()].encode()); add(p, p + len(m.group().encode()), new, stmt, "sql")
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            for c in n.body: walk(c, stmt)
            return
        for c in ast.iter_child_nodes(n): walk(c, stmt)
    t = ast.parse(src)
    for n in t.body: walk(n, n)
    ok = []
    for m in out:
        try: ast.parse((b[:m[0]] + m[2].encode() + b[m[1]:]).decode()); ok.append(m)
        except SyntaxError: pass
    return ok
plan = []
for db, prefix, tag in ((f"{COV}/all-be-cov/cov.sqlite", "src/backend/", "be"), (f"{COV}/all-scripts-cov/cov.sqlite", "scripts/", "scripts")):
    c = sqlite3.connect(db); files = {}
    for i, p in c.execute("select id, path from file"):
        p = p.split("Job-Visualizer-Notifier/")[-1]; files[i] = None if "/tests/" in p or p.endswith("conftest.py") or "alembic" in p or "/eval/" in p else p
    ctx = {}; 
    for i, x in c.execute("select id, context from context"):
        if x and x.endswith("|run"):
            node = re.sub(r"\[.*$", "", x.rsplit("|", 1)[0], flags=re.S); ctx[i] = (node, STATE.get(prefix + node))
    who = C.defaultdict(set); size = C.Counter()
    for f, cx, a, z in c.execute("select file_id, context_id, fromno, tono from arc"):
        if files.get(f) and cx in ctx:
            for n in (a, z):
                if n > 0: who[(files[f], n)].add(ctx[cx])
            size[ctx[cx][0]] += 1
    muts = {}; bytest = C.defaultdict(list)
    for (f, n), t in who.items():
        for node, k in t:
            if k is not None: bytest[(node, k)].append((f, n))
    at = {}
    for f in {f for f, _ in who}:
        at[f] = C.defaultdict(list)
        for m in pymuts(f): at[f][m[3]].append(m)
    used = {}
    for (node, k), lines in sorted(bytest.items()):
        want = WANT[tag][k == "trimmed"]
        cand = [(sum(1 for _, q in who[l] if q != "deleted"), random.random(), l) for l in sorted(set(lines)) if at[l[0]].get(l[1])]; cand.sort(); got = 0
        for _, _, (f, n) in cand:
            if got >= want: break
            free = [m for m in at[f][n] if (f, m) not in used]; got += 1
            if not free: continue
            m = random.choice(free); used[(f, m)] = 1; t = who[(f, n)]
            keep = sorted({x for x, q in t if q != "deleted"}, key=lambda x: (size[x], x)); D = sorted({x for x, q in t if q}, key=lambda x: (size[x], x))
            plan.append({"s": tag, "f": f, "n": n, "a": m[0], "z": m[1], "new": m[2], "k": m[4], "keep": keep, "nkeep": len(keep), "dead": D[:40], "for": k})
    print(tag, "deleted tests with source lines", len(bytest), "bugs", sum(1 for p in plan if p["s"] == tag))
random.shuffle(plan); os.makedirs(OUT, exist_ok=True)
json.dump(plan, open(f"{OUT}/plan.json", "w"), separators=(",", ":")); print("planned", len(plan), C.Counter((p["s"], p["for"]) for p in plan), C.Counter(p["k"] for p in plan))
