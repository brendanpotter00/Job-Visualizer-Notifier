import json,glob,re,os,datetime as d,statistics as st
p=lambda s:d.datetime.fromisoformat(s.replace('Z','+00:00')); O=os.path.dirname(os.path.abspath(__file__))+'/set/'
T={}
for f in sorted(glob.glob(O+'*-[0-9].json')):
    n,a=re.match(r'(.*)-(\d)\.json',os.path.basename(f)).groups()
    for j in json.load(open(f))['jobs']:
        s=(p(j['completed_at'])-p(j['started_at'])).total_seconds()
        steps=[(x['name'][:34],(p(x['completed_at'])-p(x['started_at'])).total_seconds()) for x in j['steps'] if x['completed_at'] and x['started_at']]
        T.setdefault(n,{}).setdefault(j['name'],[]).append((s,j['conclusion'],[x for x in steps if x[1]>=3]))
for n,js in T.items():
    print('==',n)
    for k,v in js.items(): print(f'  {k}: {[int(x[0]) for x in v]} median {st.median(x[0] for x in v):.0f}', '' if all(x[1]=='success' for x in v) else [x[1] for x in v], v[-1][2])
