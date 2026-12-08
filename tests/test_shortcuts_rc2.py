"""Execute the delivered entrypoint in fresh interpreters with real SQLite state.

Kodi boundary stubs supply only permanent-Home properties and modal targets.
An import guard rejects the native WindowXML graph on lightweight routes, so
these checks cannot pass merely because a preceding test cached UI modules.
"""
import ast
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest

ROOT=Path(__file__).resolve().parents[1]
APP=ROOT/'addons/script.sofatv'
sys.path.insert(0,str(APP))
from resources.lib.core import Store
from resources.lib.experience import Experience


HARNESS=r'''
import importlib.abc,importlib.util,json,sys,types
from pathlib import Path
p=json.loads(sys.argv[1]);app=Path(p['app']);profile=Path(p['profile']);events=[];imports=[]
forbidden=('resources.lib.television','resources.lib.ui_screens','resources.lib.ui_dialogs','resources.lib.recording_ui')+tuple(p.get('extra_forbidden',[]))
class Guard(importlib.abc.MetaPathFinder):
 def find_spec(self,fullname,path=None,target=None):
  imports.append(fullname)
  if fullname in forbidden or (fullname=='xbmcgui' and not p.get('allow_gui')):
   raise AssertionError('Lightweight entrypoint imported '+fullname)
sys.meta_path.insert(0,Guard())
xbmc=types.ModuleType('xbmc');xbmc.executebuiltin=lambda value:events.append(['builtin',value]);xbmc.Monitor=type('Monitor',(),{})
def info_label(value):
 if value=='Window(10000).Property(sofatv.service)':return p.get('service_state','')
 prefix='Window(10000).Property('
 return p.get('properties',{}).get(value[len(prefix):-1],'') if value.startswith(prefix) and value.endswith(')') else ''
xbmc.getInfoLabel=info_label;sys.modules['xbmc']=xbmc
addon=types.ModuleType('xbmcaddon');addon.Addon=lambda:types.SimpleNamespace(getAddonInfo=lambda key:str(app));sys.modules['xbmcaddon']=addon
vfs=types.ModuleType('xbmcvfs');vfs.translatePath=lambda value:str(profile) if value=='special://profile/addon_data/script.sofatv' else str(value);sys.modules['xbmcvfs']=vfs
if p.get('allow_gui'):
 gui=types.ModuleType('xbmcgui')
 def window(ident):
  assert ident==10000,'Only the permanent Home window may be wrapped'
  events.append(['home-window',ident])
  return types.SimpleNamespace(getProperty=lambda key:p.get('properties',{}).get(key,''))
 gui.Window=window;sys.modules['xbmcgui']=gui
if p.get('modal_stub'):
 screens=types.ModuleType('resources.lib.ui_screens')
 for name in ('show_controls','show_guide','show_library'):
  setattr(screens,name,lambda store,n=name:events.append([n,str(store.directory)]))
 screens.error=lambda value:events.append(['error',value]);sys.modules[screens.__name__]=screens
if p.get('home_stub'):
 home=types.ModuleType('resources.lib.television');home.main=lambda argv:events.append(['show-home',argv]);sys.modules[home.__name__]=home
sys.argv=p.get('native_argv',['native-entry.py']);published=None
if p.get('remote_ui_only'):
 sys.path.insert(0,str(app))
 from resources.lib.remote import RemoteCommands
 monitor=RemoteCommands(object(),types.SimpleNamespace(getProperty=lambda key:p.get('properties',{}).get(key,'')))
 for wire in p.get('remote_ui_wires',[p.get('wire','')]):published=monitor.onNotification('SofaTV','Other.SofaTV.RemoteUI',wire)
elif p.get('publish_only'):
 sys.path.insert(0,str(app))
 from resources.lib.shortcuts import publish
 published=publish(p['publish_command'])
elif p.get('run_as_main'):
 import runpy
 runpy.run_path(str(app/'default.py'),run_name='__main__')
else:
 spec=importlib.util.spec_from_file_location('sofatv_entry_test',app/'default.py')
 entry=importlib.util.module_from_spec(spec);spec.loader.exec_module(entry)
 if 'explicit_argv' in p:entry.main(p['explicit_argv'])
 else:entry.main()
commands=[]
if (profile/'catalog.sqlite').exists():
 from resources.lib.core import Store
 with Store(profile).connect() as db:commands=[dict(row) for row in db.execute('SELECT kind,payload FROM commands ORDER BY id')]
print(json.dumps({'events':events,'commands':commands,'imports':imports,'published':published,
 'wake':(profile/'command.wake').exists(),'created_profile':profile.exists()}))
'''


class LazyShortcutTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.profile=Path(self.temp.name)/'profile'

    def tearDown(self):self.temp.cleanup()

    def run_entry(self,command='',**options):
        payload={'app':str(APP),'profile':str(self.profile),'native_argv':['default.py',command]}
        payload.update(options)
        env=dict(os.environ);env.pop('PYTHONPATH',None)
        result=subprocess.run([sys.executable,'-c',HARNESS,json.dumps(payload)],capture_output=True,text=True,timeout=15,env=env)
        self.assertEqual(result.returncode,0,result.stdout+'\n'+result.stderr)
        return json.loads(result.stdout)

    def assert_lightweight(self,result,gui=False):
        denied={'resources.lib.television','resources.lib.ui_screens','resources.lib.ui_dialogs','resources.lib.recording_ui'}
        if not gui:denied.add('xbmcgui')
        self.assertFalse(set(result['imports'])&denied)

    def seed_catalogue(self):
        store=Store(self.profile)
        store.save_config({'server':'https://example.test','username':'synthetic','password':'synthetic'})
        store.replace_catalog([('sport','Sport'),('other','Other')],[
            ('1','Game One','sport','one',1),('2','Game Two','sport','two',2),('3','Game Three','sport','three',3),
            ('4','Game Other Group','other','four',4),('5','Game Hidden','sport','five',5),('6','Game Unfavourite','sport','six',6)])
        experience=Experience(store)
        for ident in ('1','2','3','4','5'):store.toggle_favourite(ident)
        experience.set_channel('3',position=0);experience.set_channel('1',position=10);experience.set_channel('2',position=20)
        experience.set_channel('5',hidden=True)
        store.set_meta('zap_context',json.dumps({'category':'sport','favourite':True,'search':'Game'}))
        store.take_commands()
        return store

    def test_simple_remote_commands_persist_without_any_gui_import(self):
        for command,kind,payload in (('stop','stop',''),('pause','timeshift-pause',''),('live','go-live',''),
                                     ('rewind','timeshift-seek','-10'),('forward','timeshift-seek','10')):
            with self.subTest(command=command):
                if self.profile.exists():Store(self.profile).take_commands()
                result=self.run_entry(command,run_as_main=True)
                self.assertEqual(result['commands'],[{'kind':kind,'payload':payload}])
                self.assertTrue(result['wake']);self.assertEqual(result['events'],[]);self.assert_lightweight(result)
                # Reopen after the child exits: a stubbed in-memory queue cannot satisfy this.
                queued=Store(self.profile).take_commands()
                self.assertEqual([(row['kind'],row['payload']) for row in queued],[(kind,payload)])

    def test_stop_coalesces_pending_tunes_in_the_durable_queue(self):
        store=Store(self.profile);store.command('play','old-channel')
        result=self.run_entry('stop')
        self.assertEqual(result['commands'],[{'kind':'stop','payload':''}]);self.assert_lightweight(result)

    def test_ready_service_routes_all_remote_keys_without_core_or_ui_imports(self):
        graph=['resources.lib.core','resources.lib.experience','resources.lib.artwork','resources.lib.recording','resources.lib.cloud']
        for command in ('stop','pause','live','rewind','forward','next','previous','record'):
            with self.subTest(command=command):
                result=self.run_entry(command,service_state='ready',extra_forbidden=graph)
                self.assertEqual(result['events'],[['builtin','NotifyAll(SofaTV,SofaTV.Remote,{"command":"'+command+'"})']])
                self.assertEqual(result['commands'],[]);self.assertFalse(result['created_profile'])
                self.assertFalse(result['wake']);self.assert_lightweight(result)
                self.assertFalse(set(result['imports'])&set(graph))

    def test_persistent_ui_service_routes_without_storage_or_window_graph(self):
        graph=['resources.lib.core','resources.lib.experience','resources.lib.artwork','resources.lib.recording','resources.lib.cloud']
        props={'sofatv.running':'true','sofatv.ui.ready':'true','sofatv.ui.generation':'123456789','sofatv.window':'13000'}
        for command in ('controls','guide','recordings','home'):
            with self.subTest(command=command):
                result=self.run_entry(remote_ui_only=True,wire=json.dumps({'command':command}),allow_gui=True,properties=props,extra_forbidden=graph)
                self.assertTrue(result['published']);self.assertEqual(len(result['events']),1)
                kind,builtin=result['events'][0];self.assertEqual(kind,'builtin')
                self.assertTrue(builtin.startswith('NotifyAll(SofaTV,SofaTV.OpenUI,'))
                payload=json.loads(builtin.split(',',2)[2][:-1]);self.assertTrue(payload['request'].startswith(command+'|123456789|'))
                self.assertFalse(result['created_profile']);self.assertEqual(result['commands'],[])
                self.assert_lightweight(result,gui=True);self.assertFalse(set(result['imports'])&set(graph))

    def test_service_startup_recovery_is_one_emission_for_a_held_ui_key(self):
        result=self.run_entry(remote_ui_only=True,remote_ui_wires=[json.dumps({'command':c}) for c in ('home','guide','controls','home')],allow_gui=True,extra_forbidden=['resources.lib.core'])
        self.assertTrue(result['published']);self.assertEqual(result['events'],[['builtin','RunScript(script.sofatv)']])
        self.assertFalse(result['created_profile']);self.assert_lightweight(result,gui=True)

    def test_publish_accepts_only_exact_whitelist_and_ready_state(self):
        graph=['resources.lib.core','resources.lib.experience','resources.lib.artwork']
        for command,state,wanted in (('stop','ready',True),('next','ready',True),('stop','',False),('stop','READY',False),
                                     ('controls','ready',False),('STOP','ready',False),('stop),System.Exec(injected)','ready',False)):
            with self.subTest(command=command,state=state):
                result=self.run_entry(publish_only=True,publish_command=command,service_state=state,extra_forbidden=graph)
                self.assertEqual(result['published'],wanted)
                expected=[['builtin','NotifyAll(SofaTV,SofaTV.Remote,{"command":"'+command+'"})']] if wanted else []
                self.assertEqual(result['events'],expected);self.assertFalse(result['created_profile']);self.assert_lightweight(result)

    def test_next_previous_keep_category_favourites_search_and_custom_order(self):
        store=self.seed_catalogue()
        for command,current,wanted in (('next','2','3'),('previous','3','2'),('next','1','2'),('previous','1','3')):
            with self.subTest(command=command,current=current):
                store.take_commands();store.set_meta('last_channel',current)
                result=self.run_entry(command)
                self.assertEqual(result['commands'],[{'kind':'play','payload':wanted}]);self.assert_lightweight(result)

    def test_invalid_zap_context_falls_back_to_visible_catalogue(self):
        store=self.seed_catalogue();store.set_meta('last_channel','missing')
        for context in ('{broken','[]','null','42','"not a context"'):
            with self.subTest(context=context):
                store.take_commands();store.set_meta('zap_context',context)
                result=self.run_entry('next')
                self.assertEqual(result['commands'],[{'kind':'play','payload':'3'}]);self.assert_lightweight(result)

    def test_empty_zap_catalogue_does_not_open_home_or_queue_an_invalid_channel(self):
        for command in ('next','previous'):
            with self.subTest(command=command):
                result=self.run_entry(command)
                self.assertEqual(result['commands'],[]);self.assertFalse(result['wake']);self.assertEqual(result['events'],[])
                self.assert_lightweight(result)

    def test_record_active_channel_is_durable_without_importing_window_subclasses(self):
        result=self.run_entry('record',allow_gui=True,properties={'sofatv.current-channel':'synthetic-channel'})
        self.assertEqual(result['commands'],[{'kind':'record-now','payload':'synthetic-channel'}])
        self.assertTrue(result['wake']);self.assert_lightweight(result,gui=True)

    def test_record_without_a_channel_opens_explanation_and_never_queues_capture(self):
        result=self.run_entry('record',allow_gui=True,modal_stub=True)
        self.assertEqual(result['commands'],[])
        errors=[event[1] for event in result['events'] if event[0]=='error']
        self.assertEqual(len(errors),1);self.assertIn('Choose a channel in Guide',errors[0])

    def test_running_legacy_home_forwards_to_owner_without_window_graph_or_store(self):
        for command in ('','unknown-legacy-argument'):
            for ident in ('13000','invalid','13000)PlayMedia(injected)'):
                with self.subTest(command=command,window=ident):
                    props={'sofatv.running':'true','sofatv.ui.ready':'true','sofatv.ui.generation':'12345','sofatv.window':ident}
                    result=self.run_entry(command,properties=props,extra_forbidden=['resources.lib.core'])
                    if ident=='13000':
                        self.assertEqual(len(result['events']),1)
                        raw=result['events'][0][1].split(',',2)[2][:-1]
                        self.assertTrue(json.loads(raw)['request'].startswith('home|12345|'))
                    else:self.assertEqual(result['events'],[])
                    self.assertFalse(result['created_profile']);self.assertEqual(result['commands'],[]);self.assert_lightweight(result)

    def test_explicit_arguments_override_native_argv_for_lightweight_commands(self):
        result=self.run_entry('guide',explicit_argv=['explicit.py','forward','ignored-extra'])
        self.assertEqual(result['commands'],[{'kind':'timeshift-seek','payload':'10'}]);self.assert_lightweight(result)

    def test_home_receives_exact_explicit_or_native_arguments(self):
        for native,explicit,wanted in ((['native.py'],None,['native.py']),
                                      (['native.py','stop'],['explicit.py','unrecognised','payload'],['explicit.py','unrecognised','payload']),
                                      (['native.py','stop'],[],[])):
            with self.subTest(native=native,explicit=explicit):
                options={'native_argv':native,'allow_gui':True,'home_stub':True}
                if explicit is not None:options['explicit_argv']=explicit
                result=self.run_entry(**options)
                self.assertEqual([event for event in result['events'] if event[0]=='show-home'],[['show-home',wanted]])
                self.assertEqual(result['commands'],[])

    def test_modal_shortcuts_open_the_requested_target_when_home_is_absent(self):
        for command,target in (('controls','show_controls'),('guide','show_guide'),('recordings','show_library')):
            with self.subTest(command=command):
                result=self.run_entry(command,modal_stub=True)
                self.assertEqual(result['events'],[[target,str(self.profile)]])
                self.assertEqual(result['commands'],[])
                self.assertNotIn('resources.lib.television',result['imports'])

    def test_modal_shortcuts_forward_to_ready_home_without_storage_or_ui_import(self):
        graph=['resources.lib.core','resources.lib.experience','resources.lib.artwork']
        props={'sofatv.running':'true','sofatv.ui.ready':'true','sofatv.ui.generation':'123456789','sofatv.window':'13000'}
        for command in ('controls','guide','recordings'):
            with self.subTest(command=command):
                result=self.run_entry(command,properties=props,extra_forbidden=graph)
                self.assertEqual(len(result['events']),1)
                kind,builtin=result['events'][0]
                self.assertEqual(kind,'builtin');self.assertTrue(builtin.startswith('NotifyAll(SofaTV,SofaTV.OpenUI,'))
                self.assertTrue(builtin.endswith(')'));payload=json.loads(builtin.split(',',2)[2][:-1]);self.assertEqual(set(payload),{'request'});parts=payload['request'].split('|');self.assertEqual(parts[:2],[command,'123456789']);self.assertTrue(parts[2].isdecimal());self.assertTrue(builtin.isascii())
                self.assertFalse(result['created_profile']);self.assert_lightweight(result)
                self.assertFalse(set(result['imports'])&set(graph))

    def test_running_home_retirement_and_missing_generation_consume_modal_requests(self):
        for props in ({'sofatv.running':'true'},
                      {'sofatv.running':'true','sofatv.ui.ready':'true','sofatv.window':'13000'},
                      {'sofatv.running':'true','sofatv.ui.ready':'true','sofatv.window':'13000','sofatv.ui.generation':'123|injected'},
                      {'sofatv.running':'true','sofatv.ui.ready':'true','sofatv.window':'invalid','sofatv.ui.generation':'123'}):
            with self.subTest(properties=props):
                result=self.run_entry('controls',properties=props,extra_forbidden=['resources.lib.core'])
                self.assertEqual(result['events'],[]);self.assertFalse(result['created_profile']);self.assert_lightweight(result)

    def test_television_main_itself_respects_forwarded_argv(self):
        tree=ast.parse((APP/'resources/lib/television.py').read_text())
        node=next(node for node in tree.body if isinstance(node,ast.FunctionDef) and node.name=='main')
        events=[];properties={}
        home=types.SimpleNamespace(getProperty=lambda key:properties.get(key,''),setProperty=lambda k,v:properties.__setitem__(k,v),clearProperty=lambda k:properties.pop(k,None))
        namespace={'sys':types.SimpleNamespace(argv=['native.py','guide']),
            'xbmcgui':types.SimpleNamespace(Window=lambda ident:home),'open_store':lambda:object(),
            'show_guide':lambda store:events.append('guide'),'show_controls':lambda store:events.append('controls'),
            'show_library':lambda store:events.append('library'),'show_television':lambda home:events.append('home')}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[node],type_ignores=[])),'<production television main>','exec'),namespace)
        namespace['main'](['explicit.py'])
        self.assertEqual(events,['home']);self.assertEqual(properties,{})
        namespace['main'](['explicit.py','recordings'])
        self.assertEqual(events,['home','library'])


if __name__=='__main__':unittest.main()
