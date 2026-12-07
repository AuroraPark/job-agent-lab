import unittest
from evals.run import inspect_brief, latency, load_cases, summarize
from jobagent.researcher.parser import JobInput, parse

class EvalTests(unittest.TestCase):
    def test_recall_preserves_unlabeled_failure_and_scope(self):
        case=next(c for c in load_cases() if c['id']=='08-unlabeled')
        out=parse(JobInput(text=case['body']))
        stats=inspect_brief(case,out.brief.model_dump())
        self.assertEqual((stats['gold_found'],stats['gold_total']),(0,2))
        self.assertEqual(stats['warning_count'],2)

    def test_nearest_rank_p95(self):
        self.assertEqual(latency([{'ms':1},{'ms':2},{'ms':30}],'ms'),{'n':3,'avg':11.0,'p95':30})

    def test_schema_failure_does_not_inflate_recall(self):
        cases=load_cases()[:2]
        stats=summarize(cases,[{'status':'PASS','schema_ok':True,'gold_found':5},{'status':'FAIL_SCHEMA','schema_ok':False}],[])
        self.assertEqual((stats['schema_valid'],stats['gold_found'],stats['gold_total']),(1,5,11))
