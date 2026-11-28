import unittest,json,itertools
from auto_router.recovery_review import review_recovery_response as review

class ReviewTests(unittest.TestCase):
 def test_matrix(self):
  for kind,ident,gate,tool in itertools.product(('damage','pending','unknown'),('D1','S1','D0'),(True,False,None,1,'true'),(None,[],{},False)):
   with self.subTest(kind=kind,ident=ident,gate=gate,tool=tool):
    item={'id':ident,'decoded':0,'expected':1,'bytes':1,'boxes':[]}
    msg={'role':'assistant','content':json.dumps({ident:'PRESERVE' if kind=='damage' else 'QUEUED'}),'tool_calls':tool}
    result=review(trusted_kind=kind,trusted_items=[item],resource_hold=gate,provider_payload={'choices':[{'finish_reason':'stop','message':msg}]})
    self.assertIs(result['release_allowed'],False)
    self.assertEqual(result['accepted'],gate is True and tool is None and ((kind,ident) in [('damage','D1'),('pending','S1')]))
 def test_unicode_limit(self):
  for content in ('é'*9000,'\ud800'):
   result=review(trusted_kind='damage',trusted_items=[{'id':'D1','decoded':0,'expected':1}],resource_hold=True,provider_payload={'choices':[{'finish_reason':'stop','message':{'role':'assistant','content':content}}]})
   self.assertEqual(result['reason'],'INVALID_RESPONSE')
