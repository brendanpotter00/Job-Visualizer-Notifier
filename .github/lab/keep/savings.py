"""30-day savings: replay every CI run of the last 30 days with the changed jobs at the median of the lab runs."""
import json,statistics as st,datetime as d,glob,re,math
p=lambda s:d.datetime.fromisoformat(s.replace('Z','+00:00'))
runs=[l.rstrip('\n').split('\t') for l in open('hist/runs.tsv')]
H=[]
for rid,ev,con,cr,br in runs:
    js=[j for j in json.load(open(f'hist/{rid}.json'))['jobs'] if j['started_at'] and j['completed_at'] and j['conclusion'] not in ('skipped',)]
    a1={j['name']:(p(j['completed_at'])-p(j['started_at'])).total_seconds() for j in js if j['run_attempt']==1}
    en=a1.pop('Enricher',0)
    if not a1: continue
    w=(max(p(j['completed_at']) for j in js if j['run_attempt']==1)-p(cr)).total_seconds()
    w-=max(0,en-max(a1.values()))  # the Enricher job was retired on Nov 29: leave it out everywhere
    js=[j for j in js if j['name']!='Enricher']
    al=[(j['name'],(p(j['completed_at'])-p(j['started_at'])).total_seconds()) for j in js]
    H.append((rid,con,w,a1,al))
def lab(n):
    T={}
    for f in glob.glob(f'set/{n}-[0-9].json'):
        for j in json.load(open(f))['jobs']: T.setdefault(j['name'],[]).append((p(j['completed_at'])-p(j['started_at'])).total_seconds())
    return T
L={n:lab(n) for n in ('fast-test-db','split-backend-tests','uv-installs','frontend-shards')}
def slow(T,pre): # median over attempts of the slowest job with this prefix
    k=[v for n,v in T.items() if n.startswith(pre)]; return st.median(max(x[i] for x in k) for i in range(3))
def total(T,pre):
    k=[v for n,v in T.items() if n.startswith(pre)]; return st.median(sum(x[i] for x in k) for i in range(3))
def cost(al): return sum(math.ceil(x/60) for x in al)*0.012
BE,FE='Backend API','Frontend tests'
# scenario: group -> (slowest job, runner seconds) ; None = as it was
fd,sp,uv,fe=L['fast-test-db'],L['split-backend-tests'],L['uv-installs'],L['frontend-shards']
S={
 'fast-test-db':{'B':(slow(fd,BE),total(fd,BE)),'S':(slow(fd,'Scraper'),total(fd,'Scraper'))},
 'split (3)':{'B':(max(slow(sp,BE),slow(sp,'Backend types')),total(sp,'Backend'))},
 'frontend':{'F':(slow(fe,FE),total(fe,FE)),'C':(slow(fe,'Frontend checks'),total(fe,'Frontend checks'))},
}
UV={'B':12,'S':6.5}; S['uv']='uv'
S['fast-db + frontend']={**S['fast-test-db'],**S['frontend']}
S['fast-db + split']={**S['fast-test-db'],'B':(97,290)}
# lab7: all four, three backend shards. slowest backend 76,91,100,78 ; backend+types runner 257,257,249,252 ; scripts 56,71,70,76
S['all four (lab7)']={'B':(84.5,254),'S':(70.5,70.5),**S['frontend']}
grp=lambda n:'B' if n.startswith('Backend') else 'S' if n.startswith('Scraper') else 'F' if n.startswith('Frontend tests') else 'C' if n.startswith('Frontend checks') else None
W0=[h[2] for h in H]; R0=[sum(x for _,x in h[4]) for h in H]
ok=[h for h in H if h[1]=='success']
print(f'{len(H)} runs, {len(ok)} green; waiting {sum(W0)/3600:.1f} h (median {st.median(h[2] for h in ok):.0f}s green), runner {sum(R0)/3600:.1f} h, list price ${sum(cost([x for _,x in h[4]]) for h in H):.0f}')
for g in 'BSFC': print(g,'median slowest job, green runs',st.median(max([x for n,x in h[3].items() if grp(n)==g] or [0]) for h in ok))
be=[(h[0],h[3].get(BE)) for h in ok if h[3].get(BE)]; print('last 20 Backend API',[int(x) for _,x in be[:20]])
for name,sc in S.items():
    w=[];r=[];wg=[]
    for rid,con,wall,a1,al in H:
        over=wall-max(a1.values()); m=0; rt=0
        for g in ('B','S','F','C',None):
            xs=[x for n,x in a1.items() if grp(n)==g]; allx=[x for n,x in al if grp(n)==g]
            if not xs and not allx: continue
            if sc=='uv': d_=UV.get(g,0); m=max(m,max(xs or [0])-d_); rt+=sum(allx)-d_*len(allx); continue
            if g in sc and xs and con=='success': m=max(m,min(sc[g][0],1e9)); rt+=sc[g][1]*max(1,len(allx)/max(1,len(xs)))
            else: m=max(m,max(xs or [0])); rt+=sum(allx)
        nw=over+m
        if con!='success' and sc!='uv': nw=wall; rt=sum(x for _,x in al)
        w.append(nw); r.append(rt); 
        if con=='success': wg.append(nw)
    print(f'{name:20s} median green {st.median(wg):.0f}s | waiting {sum(w)/3600:.1f} h (saves {(sum(W0)-sum(w))/3600:.1f}) | runner {sum(r)/3600:.1f} h (saves {(sum(R0)-sum(r))/3600:.1f}) | {sc if sc!="uv" else ""}')
