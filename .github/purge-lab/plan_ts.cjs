// plan_ts.cjs <new tree> <old tree> <coverage dir> <stmts.json> <new tests.json> <out.json> <seed>
// Small bugs on the statements that deleted or trimmed frontend tests ran, with who else ran each one.
const fs = require('fs');
const path = require('path');
const readline = require('readline');
const [NEW, OLD, COV, STMTS, LIST, OUT, SEED] = process.argv.slice(2).map((p, i) => (i < 6 ? path.resolve(p) : p));
const need = (m) => require(require.resolve(m, { paths: [NEW, `${NEW}/src/frontend`] }));
const ts = need('typescript');
const { TraceMap, originalPositionFor } = need('@jridgewell/trace-mapping');
const WANT = { deleted: 2, trimmed: 4 };

let seed = Number(SEED);
const rnd = () => ((seed = (seed * 1103515245 + 12345) % 2147483648) / 2147483648);
const pick = (a) => a[Math.floor(rnd() * a.length)];

// ---- which tests were deleted or trimmed ------------------------------------------------------
const key = (file, name) => `${file}\n${name}`;
const now = new Set(
  JSON.parse(fs.readFileSync(LIST, 'utf8')).map((t) => key(t.file.split('/src/frontend/')[1], t.name))
);
const printer = ts.createPrinter({ removeComments: true });
const HOLE = '\u0000';
const literal = (a) =>
  !a ? null
  : ts.isStringLiteralLike(a) ? a.text
  : ts.isTemplateExpression(a) ? a.head.text + a.templateSpans.map((s) => HOLE + s.literal.text).join('')
  : ts.isIdentifier(a) || ts.isPropertyAccessExpression(a) ? HOLE
  : null;
const pattern = (name) =>
  name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&').replace(/%[sdifjoOc#%]|\\\$[\w.]+/g, '[\\s\\S]*').split(HOLE).join('[\\s\\S]*');
function testCalls(tree, file) {
  const p = `${tree}/src/frontend/${file}`;
  if (!fs.existsSync(p)) return [];
  const sf = ts.createSourceFile(p, fs.readFileSync(p, 'utf8'), ts.ScriptTarget.Latest, true, p.endsWith('x') ? ts.ScriptKind.TSX : ts.ScriptKind.TS);
  const out = [];
  const walk = (n, names) => {
    if (ts.isCallExpression(n)) {
      let c = n.expression;
      while (!ts.isIdentifier(c) && (c.expression || c.tag)) c = c.expression || c.tag;
      const id = ts.isIdentifier(c) ? c.text : '';
      const nm = ['describe', 'it', 'test'].includes(id) && n.arguments.length >= 2 ? literal(n.arguments[0]) : null;
      if (nm != null) {
        const all = [...names, nm];
        if (id === 'describe') return n.arguments.slice(1).forEach((a) => ts.forEachChild(a, (x) => walk(x, all)));
        const text = n.arguments.slice(1).map((a) => printer.printNode(ts.EmitHint.Unspecified, a, sf)).join(',').replace(/\s+/g, ' ');
        out.push({ id: all.join(' > '), re: new RegExp(`^${all.map(pattern).join(' > ')}$`), text });
        return undefined;
      }
    }
    return ts.forEachChild(n, (x) => walk(x, names));
  };
  walk(sf, []);
  return out;
}
const callCache = {};
const callsOf = (tree, file) => (callCache[tree + file] ??= testCalls(tree, file));
function stateOf(file, name) {
  if (!now.has(key(file, name))) return 'deleted';
  const o = callsOf(OLD, file).filter((c) => c.re.test(name)).sort((a, b) => b.id.length - a.id.length)[0];
  const n = o && callsOf(NEW, file).find((c) => c.id === o.id);
  return o && n && o.text !== n.text ? 'trimmed' : null;
}

// ---- bugs -------------------------------------------------------------------------------------
const FLIP = { '===': '!==', '!==': '===', '==': '!=', '!=': '==', '<': '<=', '<=': '<', '>': '>=', '>=': '>', '&&': '||', '||': '&&', '??': '&&' };
const LOOKS = new Set(['key', 'sx', 'style', 'className', 'variant', 'size', 'color', 'component', 'data-testid', 'spacing', 'direction', 'alignItems', 'justifyContent', 'gutterBottom', 'fontWeight', 'elevation', 'width', 'height', 'maxWidth', 'fontSize', 'noWrap', 'sizes', 'fullWidth', 'margin', 'padding', 'ref', 'timeout', 'container', 'square', 'dense', 'disableGutters', 'underline', 'textAlign', 'edge', 'placement', 'severity', 'loading', 'decoding']);
const QUIET = /^(await )?(console|logger|log)\b/;
function bugsIn(file, base = 'src/frontend') {
  const p = `${NEW}/${base}/${file}`;
  if (!fs.existsSync(p)) return [];
  const src = fs.readFileSync(p, 'utf8');
  const sf = ts.createSourceFile(p, src, ts.ScriptTarget.Latest, true, p.endsWith('x') ? ts.ScriptKind.TSX : ts.ScriptKind.TS);
  const at = (o) => { const { line, character } = sf.getLineAndCharacterOfPosition(o); return `${line + 1}:${character}`; };
  const byte = (o) => Buffer.byteLength(src.slice(0, o));
  const out = [];
  const stmtStarts = (n) => {
    for (let c = n, q = n.parent; ; c = q, q = q.parent) {
      if (ts.isExpressionStatement(c) || ts.isReturnStatement(c) || ts.isIfStatement(c) || ts.isThrowStatement(c) || ts.isForOfStatement(c) || ts.isWhileStatement(c) || ts.isSwitchStatement(c)) return [c.getStart(sf)];
      if (!q) return [];
      if ((ts.isVariableDeclaration(q) || ts.isPropertyDeclaration(q)) && q.initializer === c) return [c.getStart(sf)];
      if (ts.isArrowFunction(q) && q.body === c && !ts.isBlock(c)) {
        let e = c; const r = [e.getStart(sf)];
        while (ts.isParenthesizedExpression(e)) { e = e.expression; r.push(e.getStart(sf)); }
        return r;
      }
    }
  };
  const add = (n, a, z, text, kind, weak) => {
    const starts = stmtStarts(n).map(at);
    if (starts.length) out.push({ file, a: byte(a), z: byte(z), new: text, k: kind, weak, starts, line: sf.getLineAndCharacterOfPosition(a).line + 1, was: src.slice(a, z).slice(0, 140) });
  };
  const wrap = (n) => add(n, n.getStart(sf), n.end, `!(${n.getText(sf)})`, 'negate condition');
  const walk = (n) => {
    if (ts.isTypeNode(n) || ts.isImportDeclaration(n) || ts.isInterfaceDeclaration(n) || ts.isTypeAliasDeclaration(n)) return;
    if (ts.isJsxAttribute(n)) {
      const nm = n.name.getText(sf);
      if (LOOKS.has(nm)) return;
      add(n, n.getStart(sf), n.end, '', `drop ${nm}`);
    }
    if (ts.isCallExpression(n) && /^(styled|keyframes|createTheme|css)\b/.test(n.expression.getText(sf))) return;
    if (ts.isExpressionStatement(n) && QUIET.test(n.expression.getText(sf))) return;
    if (ts.isExpressionStatement(n) && (ts.isCallExpression(n.expression) || ts.isAwaitExpression(n.expression)) && !n.expression.getText(sf).startsWith('super(')) add(n, n.getStart(sf), n.end, 'void 0;', 'drop call');
    if (ts.isBinaryExpression(n)) {
      const op = n.operatorToken.getText(sf);
      if (FLIP[op]) add(n, n.operatorToken.getStart(sf), n.operatorToken.end, FLIP[op], `${op} to ${FLIP[op]}`);
    }
    if (ts.isPrefixUnaryExpression(n) && n.operator === ts.SyntaxKind.ExclamationToken) add(n, n.getStart(sf), n.operand.getStart(sf), '', 'drop !');
    if (ts.isConditionalExpression(n)) wrap(n.condition);
    if (ts.isIfStatement(n)) wrap(n.expression);
    if (n.questionDotToken && ts.isPropertyAccessExpression(n)) add(n, n.questionDotToken.getStart(sf), n.questionDotToken.end, '.', 'drop ?.');
    if (n.kind === ts.SyntaxKind.TrueKeyword) add(n, n.getStart(sf), n.end, 'false', 'flip boolean');
    if (n.kind === ts.SyntaxKind.FalseKeyword) add(n, n.getStart(sf), n.end, 'true', 'flip boolean');
    if (ts.isNumericLiteral(n) && !(ts.isPropertyAssignment(n.parent) && /^(xs|sm|md|lg|xl|p|m|px|py|pt|pb|pl|pr|mx|my|mt|mb|ml|mr|gap|zIndex|flex|opacity)$/.test(n.parent.name.getText(sf)))) add(n, n.getStart(sf), n.end, String(Number(n.text) + 1), 'number + 1');
    if (ts.isReturnStatement(n) && n.expression) add(n, n.expression.getStart(sf), n.expression.end, 'undefined', 'return nothing', true);
    if (ts.isArrowFunction(n) && !ts.isBlock(n.body)) add(n.body, n.body.getStart(sf), n.body.end, 'undefined', 'return nothing', true);
    ts.forEachChild(n, walk);
  };
  ts.forEachChild(sf, walk);
  return out;
}

// ---- tie each bug to the statement the coverage counted ---------------------------------------
const stmts = JSON.parse(fs.readFileSync(STMTS, 'utf8'));
const bugsAt = new Map(); // "file#stmt id" -> bugs
let bugs = 0;
let tied = 0;
for (const [file, { map, sm }] of Object.entries(stmts)) {
  if (!file.startsWith('src/') || /__tests__|\/test\//.test(file)) continue;
  const tm = sm ? new TraceMap(sm) : null;
  const where = new Map();
  for (const [id, loc] of Object.entries(map)) {
    const o = tm ? originalPositionFor(tm, loc.start) : loc.start;
    if (o && o.line != null) { const w = `${o.line}:${o.column}`; if (!where.has(w)) where.set(w, []); where.get(w).push(id); }
  }
  for (const b of bugsIn(file)) {
    bugs += 1;
    const hit = b.starts.map((s) => where.get(s)).find(Boolean);
    if (!hit) continue;
    tied += 1;
    const k = `${file}#${hit[hit.length - 1]}`;
    if (!bugsAt.has(k)) bugsAt.set(k, []);
    bugsAt.get(k).push(b);
  }
}
console.log('possible bugs', bugs, 'tied to a counted statement', tied);

async function planApi() {
  // The proxies in api/ were not part of the coverage run: try every bug in every file against all proxy tests.
  const gone = [];
  for (const d of fs.readdirSync(COV).filter((x) => /^all-fe-\d-cov$/.test(x))) {
    for (const f of fs.readdirSync(`${COV}/${d}`).filter((x) => x.endsWith('.jsonl') && x.includes('api__serverless'))) {
      for await (const line of readline.createInterface({ input: fs.createReadStream(`${COV}/${d}/${f}`) })) {
        const r = line && JSON.parse(line);
        const name = r && [r.cls, r.name].filter(Boolean).join(' > ');
        if (r && stateOf(r.file, name)) gone.push([r.file, name]);
      }
    }
  }
  const tests = fs.readdirSync(`${NEW}/src/frontend/src/__tests__/api/serverless`).filter((x) => /\.test\.ts$/.test(x)).map((x) => `src/__tests__/api/serverless/${x}`);
  const files = ['api', 'api/_utils'].flatMap((d) => fs.readdirSync(`${NEW}/${d}`).filter((x) => /\.ts$/.test(x) && !/\.(test|d)\.ts$/.test(x)).map((x) => `${d}/${x}`));
  const plan = [];
  for (const f of files) {
    const stem = path.basename(f, '.ts');
    const keep = [...tests].sort((a, b) => Number(b.includes(stem)) - Number(a.includes(stem)));
    for (const b of bugsIn(f, '.')) plan.push({ f, n: b.line, a: b.a, z: b.z, new: b.new, k: b.k, was: b.was, keep, nkeep: keep.length, gone, for: 'deleted' });
  }
  for (let i = plan.length - 1; i > 0; i -= 1) { const j = Math.floor(rnd() * (i + 1)); [plan[i], plan[j]] = [plan[j], plan[i]]; }
  fs.mkdirSync(path.dirname(OUT), { recursive: true });
  fs.writeFileSync(OUT, JSON.stringify(plan));
  console.log('planned', plan.length, 'in', files.length, 'proxy files; deleted or trimmed proxy tests', gone.length, '; surviving test files', tests.length);
}

(async () => {
  if (process.env.API) return planApi();
  const rows = [];
  const who = new Map(); // "file#stmt id" -> row numbers
  for (const d of fs.readdirSync(COV).filter((x) => /^all-fe-\d-cov$/.test(x))) {
    for (const f of fs.readdirSync(`${COV}/${d}`).filter((x) => x.endsWith('.jsonl'))) {
      for await (const line of readline.createInterface({ input: fs.createReadStream(`${COV}/${d}/${f}`) })) {
        if (!line) continue;
        const r = JSON.parse(line);
        const name = [r.cls, r.name].filter(Boolean).join(' > ');
        const row = { file: r.file, name, state: stateOf(r.file, name), size: 0, on: [] };
        const i = rows.push(row) - 1;
        for (const [g, [s]] of Object.entries(r.cov)) {
          row.size += s.length;
          for (const id of s) {
            const k = `${g}#${id}`;
            if (!bugsAt.has(k)) continue;
            if (!who.has(k)) who.set(k, []);
            who.get(k).push(i);
            if (row.state) row.on.push(k);
          }
        }
      }
    }
  }
  const count = (s) => rows.filter((r) => r.state === s).length;
  console.log('test runs', rows.length, 'deleted', count('deleted'), 'trimmed', count('trimmed'), 'without any source line', rows.filter((r) => r.state && !r.on.length).length);
  const survivors = new Map();
  for (const [k, w] of who) survivors.set(k, w.filter((i) => rows[i].state !== 'deleted'));
  const used = new Set();
  const plan = [];
  for (const row of rows.filter((r) => r.state)) {
    const cand = row.on.map((k) => [survivors.get(k).length, rnd(), k]).sort((a, b) => a[0] - b[0] || a[1] - b[1]);
    let got = 0;
    for (const [, , k] of cand) {
      if (got >= WANT[row.state]) break;
      got += 1;
      const free = bugsAt.get(k).filter((b) => !used.has(b));
      if (!free.length) continue;
      const strong = free.filter((b) => !b.weak);
      const b = strong.length ? pick(strong) : pick(free);
      used.add(b);
      const bySize = (a, c) => a.size - c.size;
      const keep = [...new Set(survivors.get(k).map((i) => rows[i]).sort(bySize).map((r) => r.file))].filter((f) => fs.existsSync(`${NEW}/src/frontend/${f}`));
      const gone = who.get(k).map((i) => rows[i]).filter((r) => r.state).sort(bySize);
      plan.push({ f: `src/frontend/${b.file}`, n: b.line, a: b.a, z: b.z, new: b.new, k: b.k, was: b.was, keep: keep.slice(0, 40), nkeep: survivors.get(k).length, gone: gone.map((r) => [r.file, r.name]).slice(0, 60), for: row.state });
    }
  }
  for (let i = plan.length - 1; i > 0; i -= 1) { const j = Math.floor(rnd() * (i + 1)); [plan[i], plan[j]] = [plan[j], plan[i]]; }
  fs.mkdirSync(path.dirname(OUT), { recursive: true });
  fs.writeFileSync(OUT, JSON.stringify(plan));
  const tally = {};
  for (const p of plan) tally[p.k] = (tally[p.k] ?? 0) + 1;
  console.log('planned', plan.length, JSON.stringify(tally));
})();
