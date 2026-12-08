"""Persistent service delivery commits real commands without opening UI windows."""
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock,patch
import weakref

ROOT=Path(__file__).resolve().parents[1]
APP=ROOT/'addons/script.sofatv'
sys.path.insert(0,str(APP))
from resources.lib.core import Store
from resources.lib.experience import Experience
from resources.lib import shortcuts


def remote_type(notifications):
    native=types.ModuleType('xbmc');native.Monitor=type('Monitor',(),{})
    gui=types.ModuleType('xbmcgui')
    # No Window/XML/modal interfaces are exposed to this service module.
    gui.Dialog=lambda:types.SimpleNamespace(notification=lambda *args,**kwargs:notifications.append((args,kwargs)))
    spec=importlib.util.spec_from_file_location('resources.lib.remote',APP/'resources/lib/remote.py')
    module=importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules,{'xbmc':native,'xbmcgui':gui}):spec.loader.exec_module(module)
    return module.RemoteCommands


class Home:
    def __init__(self,channel=''):self.channel=channel
    def getProperty(self,key):
        if key!='sofatv.current-channel':raise AssertionError('Unexpected Home property')
        return self.channel


class RemoteCommandTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.store=Store(self.temp.name)
        self.notifications=[];self.Remote=remote_type(self.notifications)

    def tearDown(self):self.temp.cleanup()

    def persisted(self):
        # Another Store opens fresh SQLite connections after notification returns.
        return [(row['kind'],row['payload']) for row in Store(self.temp.name).take_commands()]

    def test_transport_commands_reuse_supplied_store_and_commit_before_return(self):
        monitor=self.Remote(self.store,Home())
        with patch.object(shortcuts,'open_store',side_effect=AssertionError('Created another Store')):
            for command,wanted in (('stop',('stop','')),('pause',('timeshift-pause','')),('live',('go-live','')),
                                   ('rewind',('timeshift-seek','-10')),('forward',('timeshift-seek','10'))):
                with self.subTest(command=command):
                    self.assertTrue(monitor.onNotification('SofaTV','Other.SofaTV.Remote',json.dumps({'command':command})))
                    self.assertTrue((self.store.directory/'command.wake').exists())
                    self.assertEqual(self.persisted(),[wanted])
        self.assertEqual(self.notifications,[])

    def test_actual_publisher_wire_reaches_persistent_consumer_for_all_commands(self):
        self.store.replace_catalog([('g','Group')],[('1','One','g','one',1),('2','Two','g','two',2)])
        self.store.set_meta('last_channel','1');monitor=self.Remote(self.store,Home('1'))
        native=types.ModuleType('xbmc');native.getInfoLabel=lambda key:'ready' if key=='Window(10000).Property(sofatv.service)' else ''
        wire=[];native.executebuiltin=wire.append
        expected={'stop':('stop',''),'pause':('timeshift-pause',''),'live':('go-live',''),
            'rewind':('timeshift-seek','-10'),'forward':('timeshift-seek','10'),'next':('play','2'),
            'previous':('play','2'),'record':('record-now','1')}
        with patch.dict(sys.modules,{'xbmc':native}):
            for command,wanted in expected.items():
                with self.subTest(command=command):
                    self.assertTrue(shortcuts.publish(command))
                    builtin=wire.pop()
                    self.assertTrue(builtin.startswith('NotifyAll(SofaTV,SofaTV.Remote,'));self.assertTrue(builtin.endswith(')'))
                    raw=builtin.split(',',2)[2][:-1]
                    # Kodi parses this third parameter as JSON before delivery.
                    self.assertEqual(json.loads(raw),{'command':command})
                    self.assertNotIn(',',raw,'The single-member JSON payload must survive builtin parameter splitting')
                    self.assertTrue(monitor.onNotification('SofaTV','Other.SofaTV.Remote',raw))
                    self.assertEqual(self.persisted(),[wanted])

    def test_contextual_zap_uses_the_service_catalogue_and_order(self):
        self.store.save_config({'server':'https://example.test','username':'synthetic','password':'synthetic'})
        self.store.replace_catalog([('sport','Sport'),('other','Other')],[
            ('1','Game One','sport','one',1),('2','Game Two','sport','two',2),('3','Game Other','other','three',3)])
        for ident in ('1','2','3'):self.store.toggle_favourite(ident)
        Experience(self.store).set_channel('2',position=0)
        self.store.set_meta('zap_context','{"category":"sport","favourite":true,"search":"Game"}')
        self.store.take_commands();monitor=self.Remote(self.store,Home())
        with patch.object(shortcuts,'open_store',side_effect=AssertionError('Created another Store')):
            for command,current,wanted in (('next','1','2'),('previous','2','1')):
                self.store.set_meta('last_channel',current)
                self.assertTrue(monitor.onNotification('SofaTV','Other.SofaTV.Remote',json.dumps({'command':command})))
                self.assertEqual(self.persisted(),[('play',wanted)])

    def test_invalid_events_do_not_touch_store_or_home(self):
        store=Mock();home=Mock();monitor=self.Remote(store,home)
        for method,data in (('SofaTV.Remote','stop'),('Other.SofaTV.Refresh','stop'),('Other.SofaTV.RemoteX','stop'),
                            ('Other.SofaTV.Remote','Stop'),('Other.SofaTV.Remote',' stop'),('Other.SofaTV.Remote','go-live'),
                            ('Other.SofaTV.Remote','controls'),('Other.SofaTV.Remote','stop),System.Exec(injected)'),
                            ('Other.SofaTV.Remote','[]'),('Other.SofaTV.Remote','{"command":[]}'),('Other.SofaTV.Remote','{"command":"unknown"}'),('Other.SofaTV.Remote','{"command":"stop","extra":1}'),('Other.SofaTV.Remote',None),('Other.SofaTV.Remote',['stop']),('Other.SofaTV.Remote',{'command':'stop'})):
            with self.subTest(method=method,data=data):self.assertFalse(monitor.onNotification('SofaTV',method,data))
        self.assertEqual(store.mock_calls,[]);self.assertEqual(home.mock_calls,[]);self.assertEqual(self.notifications,[])

    def test_record_now_uses_supplied_home_without_new_window_or_ui_import(self):
        monitor=self.Remote(self.store,Home('synthetic-channel'))
        with patch.dict(monitor.onNotification.__globals__,{'dispatch':Mock(side_effect=AssertionError('Do not invoke modal record fallback'))}):
            self.assertTrue(monitor.onNotification('SofaTV','Other.SofaTV.Remote',json.dumps({'command':'record'})))
        self.assertEqual(self.persisted(),[('record-now','synthetic-channel')]);self.assertEqual(self.notifications,[])

    def test_record_without_live_channel_notifies_and_next_command_still_executes(self):
        monitor=self.Remote(self.store,Home())
        self.assertTrue(monitor.onNotification('SofaTV','Other.SofaTV.Remote',json.dumps({'command':'record'})))
        self.assertEqual(self.persisted(),[]);self.assertEqual(len(self.notifications),1)
        args,kwargs=self.notifications[0]
        self.assertEqual(args[0],'SofaTV');self.assertIn('live channel',args[1]);self.assertEqual(kwargs,{'time':5000})
        self.assertTrue(monitor.onNotification('SofaTV','Other.SofaTV.Remote',json.dumps({'command':'pause'})))
        self.assertEqual(self.persisted(),[('timeshift-pause','')])

    def test_detach_releases_dependencies_and_late_callbacks_are_ignored(self):
        class Dependency:pass
        store=Dependency();home=Dependency();references=(weakref.ref(store),weakref.ref(home))
        monitor=self.Remote(store,home);monitor.detach();monitor.detach();del store;del home
        self.assertTrue(all(ref() is None for ref in references))
        for command in shortcuts.COMMANDS:
            self.assertFalse(monitor.onNotification('SofaTV','Other.SofaTV.Remote',json.dumps({'command':command})))
        self.assertIsNone(monitor.store);self.assertIsNone(monitor.home);self.assertEqual(self.notifications,[])


if __name__=='__main__':unittest.main()
