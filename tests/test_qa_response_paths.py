"""Offline staged-observer regressions; no SDK, native process, GC or trim."""
from pathlib import Path,PurePath
import ast,json,os,re,stat,tempfile,threading,types,unittest
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
SOURCE=ROOT/'tools/qa/bridge_service.py';TREE=ast.parse(SOURCE.read_text())
EXECUTE=next(node for node in TREE.body if isinstance(node,ast.FunctionDef) and node.name=='execute')
DISPATCH=next(node for node in TREE.body if isinstance(node,ast.While))


def namespace(directory,sdk=None):
    root=Path(directory);responses=root/'responses';requests=root/'requests';responses.mkdir();requests.mkdir()
    env={'Path':Path,'os':os,'json':json,'re':re,'requests':requests,'responses':responses,'slots':threading.BoundedSemaphore(4),
      'xbmc':types.SimpleNamespace(executeJSONRPC=sdk or (lambda raw:json.dumps({'result':[]})))}
    exec(compile(ast.Module(body=[EXECUTE],type_ignores=[]),str(SOURCE),'exec'),env)
    return env


def assert_slots(test,slots):
    for _ in range(4):test.assertTrue(slots.acquire(blocking=False))
    test.assertFalse(slots.acquire(blocking=False))
    for _ in range(4):slots.release()


class NoInternObserverTests(unittest.TestCase):
    def test_success_is_atomic_private_json_without_dynamic_path_parsing(self):
        with tempfile.TemporaryDirectory() as directory:
            env=namespace(directory);ident='qa-'+'a'*32;request={'id':ident,'command':{'op':'rpc','method':'Player.GetActivePlayers'}}
            replace=os.replace;observed=[]
            parse=PurePath._parse_path.__func__ if hasattr(PurePath,'_parse_path') else None
            def guard(cls,value):
                if re.search(r'qa-[a-f0-9]{32}',value):raise AssertionError('Unique ID passed through pathlib parser')
                return parse(cls,value)
            def atomic_check(source,target):
                self.assertIsInstance(source,str);self.assertIsInstance(target,str)
                with open(source) as stream:observed.append(json.load(stream))
                self.assertFalse(os.path.exists(target));replace(source,target)
            env['slots'].acquire()
            if parse:guard_context=patch.object(PurePath,'_parse_path',classmethod(guard))
            else:
                divide=PurePath.__truediv__
                def guard_divide(path,key):
                    if re.search(r'qa-[a-f0-9]{32}',str(key)):raise AssertionError('Unique ID passed through pathlib join')
                    return divide(path,key)
                guard_context=patch.object(PurePath,'__truediv__',guard_divide)
            with guard_context,patch.object(os,'replace',side_effect=atomic_check):env['execute'](request)
            filename=os.path.join(directory,'responses',ident+'.json')
            with open(filename) as stream:value=json.load(stream)
            self.assertEqual(value,observed[0]);self.assertEqual(value,{'id':ident,'result':{'result':[]},'error':None})
            self.assertEqual(stat.S_IMODE(os.stat(filename).st_mode),0o600)
            self.assertEqual(os.listdir(os.path.dirname(filename)),[ident+'.json']);assert_slots(self,env['slots'])
    def test_sdk_error_is_serialized_without_message_and_releases_slot(self):
        def fail(raw):raise RuntimeError('sensitive argument must not be serialized')
        with tempfile.TemporaryDirectory() as directory:
            env=namespace(directory,fail);ident='qa-'+'b'*32;env['slots'].acquire()
            env['execute']({'id':ident,'command':{'op':'rpc','method':'Player.GetActivePlayers'}})
            with open(os.path.join(directory,'responses',ident+'.json')) as stream:value=json.load(stream)
            self.assertEqual(value['error'],'RuntimeError');self.assertIsNone(value['result'])
            self.assertNotIn('sensitive',json.dumps(value));assert_slots(self,env['slots'])
    def test_atomic_rename_failure_still_releases_dispatch_slot(self):
        with tempfile.TemporaryDirectory() as directory:
            env=namespace(directory);env['slots'].acquire()
            with patch.object(os,'replace',side_effect=OSError('synthetic full filesystem')),self.assertRaises(OSError):
                env['execute']({'id':'qa-'+'c'*32,'command':{'op':'rpc','method':'Player.GetActivePlayers'}})
            assert_slots(self,env['slots'])
    def test_dispatcher_preserves_id_size_and_symlink_guards(self):
        with tempfile.TemporaryDirectory() as directory:
            env=namespace(directory);requests=env['requests'];good='qa-'+'a'*32
            with open(os.path.join(str(requests),good+'.json'),'w') as stream:json.dump({'id':good,'command':{'op':'rpc','method':'Player.GetActivePlayers'}},stream)
            bad='qa-'+'b'*32
            with open(os.path.join(str(requests),bad+'.json'),'w') as stream:json.dump({'id':good,'command':{'op':'rpc'}},stream)
            large='qa-'+'c'*32
            with open(os.path.join(str(requests),large+'.json'),'w') as stream:stream.write(' '*65537)
            link='qa-'+'d'*32;outside=os.path.join(directory,'outside');open(outside,'w').close();os.symlink(outside,os.path.join(str(requests),link+'.json'))
            class Inline:
                def __init__(self,target,args,daemon):self.target=target;self.args=args
                def start(self):self.target(*self.args)
            turns=iter((False,True));env.update(threading=types.SimpleNamespace(Thread=Inline),monitor=types.SimpleNamespace(waitForAbort=lambda duration:next(turns)))
            exec(compile(ast.Module(body=[DISPATCH],type_ignores=[]),str(SOURCE),'exec'),env)
            self.assertEqual(os.listdir(str(requests)),[link+'.json']);self.assertTrue(os.path.isfile(outside))
            self.assertEqual(os.listdir(str(env['responses'])),[good+'.json']);assert_slots(self,env['slots'])


if __name__=='__main__':unittest.main()
