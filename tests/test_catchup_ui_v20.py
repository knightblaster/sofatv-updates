"""Archive UI uses cache-only eligibility and queues guide identity for service validation."""
import ast,json,sys,types,unittest,xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import Mock,patch
ROOT=Path(__file__).resolve().parents[1];APP=ROOT/'addons/script.sofatv'
sys.path.insert(0,str(APP))
from resources.lib.ui_window import ControlCache,home_action,HomeReturn


def production_class(filename,name,scope):
    path=APP/'resources/lib'/filename
    node=next(n for n in ast.parse(path.read_text()).body if getattr(n,'name',None)==name)
    scope.update(__package__='resources.lib',ControlCache=ControlCache,home_action=home_action)
    exec(compile(ast.fix_missing_locations(ast.Module(body=[node],type_ignores=[])),str(path),'exec'),scope)
    return scope[name]


class ArchiveProgrammeActions(unittest.TestCase):
    def window(self,selected=1,available=True,action='Restart from beginning',programme=True):
        status={'available':available,'action':action,'message':'Saved provider archive eligibility.'}
        media=Mock();media.catchup_status.return_value=status
        fake=types.ModuleType('resources.lib.provider_media');fake.ProviderMedia=Mock(return_value=media)
        experience=types.SimpleNamespace(assert_playable=Mock());events=[]
        scope={'xbmcgui':types.SimpleNamespace(WindowXMLDialog=object),'json':json,'select':Mock(return_value=selected),
               'error':Mock(),'notify':Mock(),'Experience':Mock(return_value=experience)}
        cls=production_class('ui_screens.py','ProgrammeDetails',scope);window=object.__new__(cls)
        window.store=types.SimpleNamespace(command=Mock(side_effect=lambda *args:events.append(('command',)+args)))
        window.channel={'id':'42','name':'Synthetic channel'}
        window.programme={'title':'Synthetic event','start':1000,'stop':4600} if programme else None
        window.close=Mock(side_effect=lambda:events.append(('close',)))
        return window,scope,media,fake,experience,events
    def invoke(self,window,fake):
        with patch.dict(sys.modules,{'resources.lib.provider_media':fake}):window.watch_options()
    def test_current_and_past_event_actions_queue_only_selected_guide_identity_after_close(self):
        for action in ('Restart from beginning','Watch catch-up'):
            with self.subTest(action=action):
                window,scope,media,fake,experience,events=self.window(action=action);self.invoke(window,fake)
                self.assertEqual(scope['select'].call_args.args[1],['Watch live',action,'Refresh archive availability'])
                media.catchup_status.assert_called_once_with('42',1000,4600)
                experience.assert_playable.assert_called_once_with('channel','42')
                kind,payload=window.store.command.call_args.args
                self.assertEqual(kind,'play-catchup');self.assertEqual(json.loads(payload),{'channel_id':'42','start':1000,'stop':4600})
                self.assertEqual(events[0],('close',));self.assertEqual(len(events),2)
                self.assertNotIn('url',payload)
    def test_unavailable_future_expired_stale_and_clock_states_cannot_queue_or_close(self):
        for reason in ('Future programme','Outside archive window','Refresh archive availability','Provider clock unavailable'):
            with self.subTest(reason=reason):
                window,scope,media,fake,experience,events=self.window(available=False)
                media.catchup_status.return_value['message']=reason;self.invoke(window,fake)
                self.assertEqual(scope['select'].call_args.args[1][1],'Restart / catch-up unavailable')
                scope['error'].assert_called_once_with(reason);window.store.command.assert_not_called();window.close.assert_not_called()
                experience.assert_playable.assert_not_called()
    def test_back_and_home_cancel_watch_options_without_starting_any_stream(self):
        window,scope,media,fake,experience,events=self.window(selected=-1);self.invoke(window,fake)
        window.close.assert_not_called();window.store.command.assert_not_called()
        scope['select'].side_effect=HomeReturn()
        with self.assertRaises(HomeReturn):self.invoke(window,fake)
        window.store.command.assert_not_called()
    def test_refresh_only_queues_background_archive_metadata_and_keeps_details_open(self):
        window,scope,media,fake,experience,events=self.window(selected=2);self.invoke(window,fake)
        kind,payload=window.store.command.call_args.args
        self.assertEqual((kind,json.loads(payload)),('refresh-provider-library',{'kind':'catchup'}))
        window.close.assert_not_called();scope['notify'].assert_called_once();experience.assert_playable.assert_not_called()
    def test_watch_live_is_first_and_still_queues_original_channel_play(self):
        window,scope,media,fake,experience,events=self.window(selected=0);self.invoke(window,fake)
        window.store.command.assert_called_once_with('play','42');self.assertEqual(events[0],('close',))
    def test_channel_without_guide_keeps_direct_watch_live_and_does_not_query_archive(self):
        window,scope,media,fake,experience,events=self.window(programme=False);self.invoke(window,fake)
        window.store.command.assert_called_once_with('play','42');scope['select'].assert_not_called();media.catchup_status.assert_not_called()
    def test_profile_change_while_picker_open_blocks_archive_start_with_visible_reason(self):
        window,scope,media,fake,experience,events=self.window();experience.assert_playable.side_effect=ValueError('Unavailable for this profile')
        self.invoke(window,fake);scope['error'].assert_called_once_with('Unavailable for this profile')
        window.close.assert_not_called();window.store.command.assert_not_called()


class ArchiveHubActions(unittest.TestCase):
    def test_hub_refresh_is_explicit_and_queue_only(self):
        media=Mock();media.catchup_summary.return_value={'message':'Saved archive support for 3 channels.'}
        fake=types.ModuleType('resources.lib.provider_media');fake.ProviderMedia=Mock(return_value=media)
        scope={'choose':Mock(return_value=0),'json':json,'notice':Mock(),'information':Mock()}
        cls=production_class('ui_hub.py','YourTV',scope);hub=object.__new__(cls);hub.store=types.SimpleNamespace(command=Mock())
        with patch.dict(sys.modules,{'resources.lib.provider_media':fake}):hub.archive()
        self.assertEqual(scope['choose'].call_args.args[0],'Archive availability')
        self.assertEqual(scope['choose'].call_args.kwargs['description'],'Saved archive support for 3 channels.')
        kind,payload=hub.store.command.call_args.args
        self.assertEqual((kind,json.loads(payload)),('refresh-provider-library',{'kind':'catchup'}))
        media.refresh_catchup.assert_not_called();media.catchup.assert_not_called()
        scope['choose'].return_value=-1;hub.store.command.reset_mock()
        with patch.dict(sys.modules,{'resources.lib.provider_media':fake}):hub.archive()
        hub.store.command.assert_not_called()
    def test_same_six_essential_detail_actions_fit_inside_panel(self):
        xml=ET.parse(APP/'resources/skins/Default/1080i/SofaTVDetails.xml')
        controls={int(c.get('id')):c for c in xml.iter('control') if c.get('id')}
        self.assertEqual({i for i in controls if 510<=i<=515},{510,511,512,513,514,515})
        last=0
        for ident in (510,511,512,513,515,514):
            control=controls[ident];left=int(control.findtext('left'));width=int(control.findtext('width'))
            self.assertGreaterEqual(left,last);self.assertLessEqual(left+width,1710)
            last=left+width
        self.assertGreaterEqual(int(controls[510].findtext('width')),250)


if __name__=='__main__':unittest.main()
