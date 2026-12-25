"""2.0 native view contracts, cancellation and window-reference regressions."""
import ast,gc,json,sqlite3,sys,types,unittest,weakref
from pathlib import Path
from unittest.mock import Mock
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'addons/script.sofatv'))
from resources.lib.ui_models import home_layout,discovery_rows,browse_state,playback_view
from resources.lib.ui_window import MODALS,HomeReturn


def load(names,namespace):
    source=ROOT/'addons/script.sofatv/resources/lib/ui_hub.py'
    nodes=[node for node in ast.parse(source.read_text()).body if getattr(node,'name',None) in names]
    exec(compile(ast.fix_missing_locations(ast.Module(body=nodes,type_ignores=[])),str(source),'exec'),namespace)
    return namespace


class HomeModelTests(unittest.TestCase):
    def test_imported_layout_has_exactly_four_unique_rows_and_five_known_shortcuts(self):
        result=home_layout({'home_rows':['watchlist','watchlist','invalid',None], 'home_shortcuts':[{},'profiles','profiles','invalid']})
        self.assertEqual(len(result['rows']),4);self.assertEqual(len(set(result['rows'])),4)
        self.assertEqual(result['rows'][0],'watchlist');self.assertEqual(len(result['shortcuts']),5)
        self.assertEqual(result['shortcuts'][0],'profiles')
    def test_legacy_provider_watchlist_tile_does_not_require_channel_fields(self):
        from test_ui_action_safety import method
        labels=[]
        class Item:
            def __init__(self,**kwargs):labels.append(kwargs)
            def setProperty(self,*args):pass
            def setArt(self,*args):pass
        scope={'xbmcgui':types.SimpleNamespace(ListItem=Item),'local_art':lambda value:''}
        method('dashboard_item',scope)(types.SimpleNamespace(),{'id':'vod:123','kind':'provider','title':'Saved movie'})
        self.assertEqual(labels,[{'label':'Saved movie','label2':'Provider title'}])
    def test_empty_cloud_focus_is_account_recovery_and_empty_search_focus_is_search(self):
        source=ast.parse((ROOT/'addons/script.sofatv/resources/lib/ui_screens.py').read_text())
        cls=next(n for n in source.body if getattr(n,'name',None)=='RecordingLibrary')
        node=next(n for n in cls.body if getattr(n,'name',None)=='empty_focus');scope={}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[node],type_ignores=[])),'<empty-focus>','exec'),scope)
        self.assertEqual(scope['empty_focus'](types.SimpleNamespace(view='cloud',query='')),603)
        self.assertEqual(scope['empty_focus'](types.SimpleNamespace(view='recorded',query='missing')),604)
        self.assertEqual(scope['empty_focus'](types.SimpleNamespace(view='upcoming',query='')),606)
    def test_cross_library_identity_never_merges_same_id_from_another_source(self):
        rows=discovery_rows({'channels':[{'id':'1'}], 'vod':[{'id':'1'}], 'programmes':[{'channel_id':'1','start':1},{'channel_id':'1','start':2}]})
        self.assertEqual(len(rows),4);self.assertEqual(len({r['result_key'] for r in rows}),4)
    def test_loading_only_appears_after_actual_queued_work_and_ready_cache_stays_visible(self):
        self.assertEqual(browse_state([])['state'],'empty')
        self.assertEqual(browse_state([],refreshing=True)['state'],'loading')
        self.assertEqual(browse_state([object()],refreshing=True)['state'],'ready')
    def test_full_replay_buffer_explanation_is_service_owned_and_not_lost(self):
        view=playback_view({'mode':'replay','updated':100,'pressure':True,'message':'Your place is saved. Choose Go Live.','position':20,'total':100},now=101)
        self.assertEqual(view['detail'],'Your place is saved. Choose Go Live.')


class PlaybackRoutingTests(unittest.TestCase):
    def controller(self):
        scope=load({'YourTV'},{'json':json,'notice':Mock()});obj=object.__new__(scope['YourTV'])
        obj.experience=types.SimpleNamespace(assert_playable=Mock(),set_watchlist=Mock())
        obj.store=types.SimpleNamespace(command=Mock());obj.episodes=Mock()
        return obj
    def test_provider_saved_composite_id_is_authorized_then_queued_as_raw_id(self):
        obj=self.controller();self.assertTrue(obj.play({'kind':'vod','id':'vod:123','title':'A film'}))
        obj.experience.assert_playable.assert_called_once_with('provider','vod:123')
        kind,raw=obj.store.command.call_args.args;self.assertEqual(kind,'play-provider')
        self.assertEqual(json.loads(raw),{'kind':'vod','id':'123','resume':True})
    def test_series_opens_episodes_without_trying_to_play_the_series_container(self):
        obj=self.controller();self.assertFalse(obj.play({'kind':'series','id':'56','title':'A show'}))
        obj.episodes.assert_called_once_with('56','A show');obj.store.command.assert_not_called()
    def test_denied_profile_item_never_queues_playback(self):
        obj=self.controller();obj.experience.assert_playable.side_effect=ValueError('Restricted')
        with self.assertRaises(ValueError):obj.play({'kind':'channel','id':'1'})
        obj.store.command.assert_not_called()
    def test_episode_save_uses_provider_composite_identity(self):
        obj=self.controller();obj.save({'kind':'episode','id':'22','title':'An episode'})
        obj.experience.set_watchlist.assert_called_once_with('episode','episode:22',title='An episode')


class BrowserLifetimeTests(unittest.TestCase):
    def test_owned_browser_detaches_observer_and_callbacks_without_cyclic_collection(self):
        for fails in (False,True):
            refs=[];observers=[]
            class Window:
                def __init__(self,*args,**kwargs):
                    self.ready=False;refs.append(weakref.ref(self));self.loader=kwargs['loader'];self.open_item=kwargs['open_item']
                def doModal(self):
                    self.ready=True
                    if fails:raise ValueError('Native modal failed')
            class Monitor:
                def __init__(self,window):self.window=window;observers.append(self)
            scope=load({'browse'},{'CachedBrowser':Window,'_BrowseRefresh':Monitor,'ROOT':ROOT,'MODALS':MODALS,'HomeReturn':HomeReturn})
            enabled=gc.isenabled();gc.disable()
            try:
                for _ in range(8):
                    try:scope['browse']('Collection',lambda *args:[],lambda row:None)
                    except ValueError:self.assertTrue(fails)
                self.assertTrue(all(ref() is None for ref in refs))
                self.assertTrue(all(observer.window is None for observer in observers))
                self.assertEqual(MODALS.stack,[])
            finally:
                if enabled:gc.enable()

    def test_home_epoch_retires_interaction_after_native_back_has_already_closed_child(self):
        scope=load({'YourTV'},{'MODALS':MODALS,'HomeReturn':HomeReturn})
        controller=object.__new__(scope['YourTV']);controller.home_epoch=MODALS.home_epoch
        controller.check_home()
        MODALS.return_home('synthetic',lambda:None,lambda:True)
        with self.assertRaises(HomeReturn):controller.check_home()

    def test_home_cancellation_unwinds_outer_collection_flow_instead_of_reopening_menu(self):
        calls=[]
        class Window:
            def __init__(self,*args,**kwargs):self.home_cancelled=True
            def doModal(self):pass
        class Monitor:
            def __init__(self,window):self.window=window
        scope=load({'browse'},{'CachedBrowser':Window,'_BrowseRefresh':Monitor,'ROOT':ROOT,'MODALS':MODALS,'HomeReturn':HomeReturn})
        with self.assertRaises(HomeReturn):
            scope['browse']('Collection',lambda *args:[],lambda row:None)
            calls.append('outer collection menu reopened')
        self.assertEqual(calls,[]);self.assertEqual(MODALS.stack,[])


if __name__=='__main__':unittest.main()
