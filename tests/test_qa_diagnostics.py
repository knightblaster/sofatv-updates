"""Privacy and independence of the test-only blocked-player diagnostics."""
from pathlib import Path
import ast,json,os,tempfile,types,unittest
ROOT=Path(__file__).resolve().parents[1]
SOURCE=ROOT/'tools/qa/bridge_service.py'


def function(name,namespace):
 tree=ast.parse(SOURCE.read_text());node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name==name)
 exec(compile(ast.fix_missing_locations(ast.Module(body=[node],type_ignores=[])),'<test-only diagnostic>','exec'),namespace)
 return namespace[name]


class DiagnosticTests(unittest.TestCase):
 def test_stacks_exclude_locals_arguments_and_full_paths_and_bound_depth(self):
  cursor=None
  for i in range(100):
   cursor=types.SimpleNamespace(f_code=types.SimpleNamespace(co_filename='/private/account-folder/player.py',co_name='seek'),
       f_lineno=i+1,f_back=cursor,f_locals={'token':'do-not-copy-this-value'})
  fake=types.SimpleNamespace(_current_frames=lambda:{1:cursor})
  result=function('thread_stacks',{'Path':Path,'sys':fake})()
  self.assertEqual(len(result['threads'][0]['stack']),64)
  raw=json.dumps(result);self.assertNotIn('account-folder',raw);self.assertNotIn('do-not-copy',raw)
  self.assertNotIn('f_locals',raw);self.assertFalse(result['locals_included'])
  fake._current_frames=lambda:{i:types.SimpleNamespace(f_code=types.SimpleNamespace(co_filename='service.py',co_name='run'),f_lineno=1,f_back=None) for i in range(130)}
  self.assertEqual(len(function('thread_stacks',{'Path':Path,'sys':fake})()['threads']),128)
 def test_stack_dispatch_does_not_need_kodi_or_a_free_gui_worker_slot(self):
  with tempfile.TemporaryDirectory() as d:
   destination=Path(d);namespace={'json':json,'os':os,'responses':destination,'thread_stacks':lambda:{'threads':[],'locals_included':False}}
   # No xbmc objects or semaphore are supplied: this op must stay independent.
   execute=function('execute',namespace)
   execute({'id':'qa-'+32*'a','command':{'op':'stacks'}},release_slot=False)
   response=json.loads((destination/('qa-'+32*'a'+'.json')).read_text())
   self.assertIsNone(response['error']);self.assertEqual(response['result']['threads'],[])


if __name__=='__main__':unittest.main()
