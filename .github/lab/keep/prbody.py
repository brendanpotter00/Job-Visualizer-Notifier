"""prbody.py <pr number> <head file>: put prbody/top.txt and the head file above the body no-mistakes wrote (safe to run again)."""
import subprocess,sys,json,os
R='brendanpotter00/Job-Visualizer-Notifier'; n,f=sys.argv[1:3]; D=os.path.dirname(os.path.abspath(__file__))
body=json.loads(subprocess.run(['gh','pr','view',n,'-R',R,'--json','body'],check=True,capture_output=True,text=True).stdout)['body']
END='<!-- /ci-win -->'
assert '<!-- no-mistakes-pipeline-attestation:v1 ' in body,'no attestation in the body'
if END in body: body=body.split(END,1)[1].lstrip('\n')
new=open(D+'/prbody/top.txt').read().rstrip('\n')+'\n\n'+open(f).read().rstrip('\n')+'\n\n'+END+'\n\n'+body
assert new.count('no-mistakes-pipeline-attestation:v1')==body.count('no-mistakes-pipeline-attestation:v1')
open(f+'.full','w').write(new)
if '--dry' in sys.argv: print(new[:3000]); sys.exit()
subprocess.run(['gh','pr','edit',n,'-R',R,'--body-file',f+'.full'],check=True)
