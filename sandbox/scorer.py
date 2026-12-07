"""Fixed isolated code: receives structured facts, never executes submitted code."""
import json
import sys

def score(data):
    evidence=data['evidence']
    ids=set()
    items=[]
    for r in data['requirements']:
        if r['id'] in ids:
            return {'repair':'duplicate_ids'}
        ids.add(r['id'])
        if len(set(r['skills'])) != len(r['skills']):
            return {'repair':'duplicate_skills'}
        found=sorted(set(r['skills']) & set(evidence))
        missing=sorted(set(r['skills']) - set(evidence))
        state='manual_review' if r['manual'] or not r['skills'] else ('evidence_missing' if missing else 'evidence_found')
        items.append({'id':r['id'],'kind':r['kind'],'state':state,'found':found,'missing':missing})
    required=[r for r in items if r['kind']=='required']
    found=sum(r['state']=='evidence_found' for r in required)
    return {'required_total':len(required),'required_found':found,
            'score_pct':round(100*found/len(required),1) if required else None,'items':items}

if __name__=='__main__':
    raw=sys.stdin.buffer.read(65537)
    if len(raw)>65536: raise SystemExit(2)
    print(json.dumps(score(json.loads(raw)),ensure_ascii=False))
