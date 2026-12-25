"""Host-only actual Source AST regression for background refresh focus retention.

The native-control boundary deliberately reproduces the observed reset-induced
focus loss. This is not a native scheduling or C++ implementation simulation.
"""
import ast
import json
from pathlib import Path
import sys
import threading
from types import ModuleType,SimpleNamespace
import unittest
from unittest.mock import patch

SOURCE=Path(__file__).resolve().parents[1]/'addons/script.sofatv/resources/lib/television.py'
TARGET='recording-abc'


def methods(path):
    tree=ast.parse(path.read_bytes(),filename=str(path));result={}
    for cls in tree.body:
        if isinstance(cls,ast.ClassDef) and cls.name in ('Television','HomeRefresh'):
            for node in cls.body:
                if isinstance(node,ast.FunctionDef) and node.name in ('onNotification','populate_dashboard','selected_row','activate','dispatch_click'):
                    result[node.name]=node
    assert set(result)=={'onNotification','populate_dashboard','selected_row','activate','dispatch_click'}
    return result


class Control:
    def __init__(self,owner,ident):self.owner=owner;self.ident=ident;self.position=0;self.items=[]
    def getSelectedPosition(self):return self.position
    def reset(self):
        self.items=[]
        if self.owner.focus==self.ident:self.owner.focus=1101
    def addItems(self,items):self.items=list(items)
    def selectItem(self,position):self.position=position
    def setLabel(self,label):pass


def fixture(path):
    native=SimpleNamespace(current=13000,dialog=9999,visible=True,enabled=True)
    modals=SimpleNamespace(home_epoch=1)
    recording={'id':TARGET,'title':'Synthetic recording','channel_name':'Fixture'}
    channel={'id':'1','name':'Synthetic live','num':1}
    class Library:
        def __init__(self,*args):pass
        def items(self,view,**kwargs):return window.continue_rows if view=='continue' else []
    namespace={'json':json,'MODALS':modals,'Library':Library,'Timers':lambda store:None,
        'home_layout':lambda prefs:{'rows':['continue','favourites','live','upcoming'],
                                   'shortcuts':['home','live','guide','library','search']},
        'HOME_ROW_TITLES':{key:key for key in ('continue','favourites','live','upcoming')},
        'HOME_SHORTCUTS':{key:key for key in ('home','live','guide','library','search')},
        'xbmcgui':SimpleNamespace(getCurrentWindowId=lambda:native.current,
                                  getCurrentWindowDialogId=lambda:native.dialog),
        'xbmc':SimpleNamespace(getCondVisibility=lambda condition:native.visible if '.IsVisible(' in condition else native.enabled)}
    for name,node in methods(path).items():
        exec(compile(ast.Module(body=[node],type_ignores=[]),str(path),'exec'),namespace)
    class Window:
        def __init__(self):
            self.ready=True;self._initializing=False;self._closing=False;self.returning_home=False;self._home_action_depth=0
            self.generation='123';self.window_id=13000;self.view='home';self.focus=1100
            self._lifecycle=threading.RLock();self.dashboard_focus=1100;self.dashboard={1100:[dict(recording,kind='recording')]}
            self.controls={};self.restore_calls=[];self.builtin_calls=[];self.pending_focus=None;self.continue_rows=[recording];self.commands=[];self.post_rebuild=lambda:None
            self.store=SimpleNamespace(command=lambda kind,payload='':self.commands.append((kind,payload)))
            self.experience=SimpleNamespace(prefs=lambda:{},allow_play=lambda *args:True,
                channels=lambda **kwargs:[channel],recent=lambda **kwargs:[])
        def getFocusId(self):return self.focus
        def setFocusId(self,ident):self.restore_calls.append(ident);self.pending_focus=ident  # Native API queues this change.
        def getControl(self,ident):return self.controls.setdefault(ident,Control(self,ident))
        # This AST fixture models native list position/reset/focus effects only.
        # Real RPC ownership/model validation is exercised by test_selection_rpc.
        def selectedPositions(self,idents,focus=None):
            if focus is not None and self.focus not in ((focus,) if type(focus) is int else focus):
                return {ident:-1 for ident in idents}
            return {ident:self.getControl(ident).getSelectedPosition() for ident in idents}
        def selectedPosition(self,ident,focus=None):
            return self.selectedPositions((ident,),focus).get(ident,-1)
        def paintPositions(self,old_counts):
            positions=self.selectedPositions(tuple(old_counts))
            return {ident:position if 0<=position<old_counts[ident] else -1
                    for ident,position in positions.items()}
        def setListItems(self,ident,items):
            control=self.getControl(ident);control.reset();control.addItems(items)
        def selectListItem(self,ident,position):
            self.getControl(ident).selectItem(position)
        def dashboard_item(self,row):return row
        def populate_groups(self):pass
        def populate_channels(self):self.populate_dashboard();self.post_rebuild()
        def update_details(self):pass
    for name in ('populate_dashboard','selected_row','activate','dispatch_click'):
        setattr(Window,name,namespace[name])
    window=Window();monitor=SimpleNamespace(window=window)
    def builtin(command,wait=False):
        window.builtin_calls.append((command,wait))
        assert wait is True,'Focus restoration must finish in the native GUI before return.'
        assert command.startswith('Control.SetFocus(') and command.endswith(')')
        ident=int(command[len('Control.SetFocus('):-1])  # A subitem would fail: selection must stay unchanged.
        window.restore_calls.append(ident);window.focus=ident
    namespace['xbmc'].executebuiltin=builtin
    # These temporary host modules satisfy only the existing lazy Profiles import.
    resources=ModuleType('resources');resources.__path__=[]
    lib=ModuleType('resources.lib');lib.__path__=[]
    profiles=ModuleType('resources.lib.profiles')
    profiles.Profiles=lambda store:SimpleNamespace(active=lambda:{'id':'default','name':'Default'})
    modules={'resources':resources,'resources.lib':lib,'resources.lib.profiles':profiles}
    def refresh():
        with patch.dict(sys.modules,modules):return namespace['onNotification'](monitor,'SofaTV','Other.SofaTV.Refresh','')
    def ok():window.dispatch_click(window.getFocusId())
    return window,native,modals,refresh,ok


class FocusRetention(unittest.TestCase):

    def test_refresh_restores_only_native_focus_and_dispatches_exact_recording(self):
        window,_,_,refresh,ok=fixture(SOURCE);refresh()
        self.assertEqual(window.focus,1100);self.assertEqual(window.dashboard[1100][0]['id'],TARGET)
        self.assertEqual(window.getControl(1100).position,0);self.assertEqual(window.restore_calls,[1100])
        ok();self.assertEqual(window.commands[0][0],'play-recording')
        self.assertEqual(json.loads(window.commands[0][1]),{'id':TARGET,'resume':True})

    def test_foreign_modal_or_fullscreen_before_refresh_is_not_refocused(self):
        for current,dialog in ((12005,9999),(13000,10103)):
            with self.subTest(current=current,dialog=dialog):
                window,native,_,refresh,_=fixture(SOURCE);native.current=current;native.dialog=dialog
                refresh();self.assertEqual(window.restore_calls,[])

    def test_foreign_modal_or_fullscreen_after_rebuild_is_not_refocused(self):
        for field,value in (('current',12005),('dialog',10103)):
            with self.subTest(field=field):
                window,native,_,refresh,_=fixture(SOURCE)
                window.post_rebuild=lambda:setattr(native,field,value)
                refresh();self.assertEqual(window.restore_calls,[])

    def test_retired_or_changed_view_generation_epoch_is_not_refocused(self):
        for field,value in (('ready',False),('_closing',True),('_initializing',True),('returning_home',True),('view','live'),('generation','124')):
            with self.subTest(field=field):
                window,_,_,refresh,_=fixture(SOURCE)
                window.post_rebuild=lambda:setattr(window,field,value)
                refresh();self.assertEqual(window.restore_calls,[])
        window,_,modals,refresh,_=fixture(SOURCE)
        window.post_rebuild=lambda:setattr(modals,'home_epoch',2)
        refresh();self.assertEqual(window.restore_calls,[])

    def test_missing_empty_hidden_disabled_rail_is_not_refocused(self):
        for kind in ('missing','empty','hidden','disabled'):
            with self.subTest(kind=kind):
                window,native,_,refresh,_=fixture(SOURCE)
                def after():
                    if kind=='missing':window.dashboard.pop(1100)
                    elif kind=='empty':window.dashboard[1100]=[]
                    elif kind=='hidden':native.visible=False
                    else:native.enabled=False
                window.post_rebuild=after;refresh();self.assertEqual(window.restore_calls,[])

    def test_navigation_focus_or_direct_dashboard_population_is_not_intercepted(self):
        window,_,_,refresh,_=fixture(SOURCE);window.focus=412;refresh()
        self.assertEqual(window.restore_calls,[]);self.assertEqual(window.focus,412)
        # A direct population outside the background handler retains its own
        # existing behavior; the candidate adds no broad population hook.
        window,_,_,_,_=fixture(SOURCE)
        resources=ModuleType('resources');resources.__path__=[]
        lib=ModuleType('resources.lib');lib.__path__=[]
        profiles=ModuleType('resources.lib.profiles');profiles.Profiles=lambda store:SimpleNamespace(active=lambda:{'id':'default','name':'Default'})
        with patch.dict(sys.modules,{'resources':resources,'resources.lib':lib,'resources.lib.profiles':profiles}):window.populate_dashboard()
        self.assertEqual(window.restore_calls,[]);self.assertEqual(window.focus,1101)


    def test_intervening_cached_focus_navigation_is_not_overridden(self):
        window,_,_,refresh,_=fixture(SOURCE)
        def navigate():window.dashboard_focus=1102;window.focus=1102
        window.post_rebuild=navigate;refresh()
        self.assertEqual(window.restore_calls,[]);self.assertEqual(window.focus,1102)

    def test_explicit_home_action_before_or_during_rebuild_is_not_refocused(self):
        for when in ('before','during'):
            with self.subTest(when=when):
                window,_,_,refresh,_=fixture(SOURCE)
                if when=='before':window._home_action_depth=1
                else:window.post_rebuild=lambda:setattr(window,'_home_action_depth',1)
                refresh();self.assertEqual(window.restore_calls,[])


    def test_sync_restore_waits_without_subitem_and_preserves_nonzero_selected_recording(self):
        window,_,_,refresh,ok=fixture(SOURCE)
        other={'id':'another-recording','title':'Another recording','channel_name':'Fixture'}
        target=window.continue_rows[0]
        window.continue_rows.insert(0,other)
        window.dashboard[1100]=[dict(other,kind='recording'),dict(target,kind='recording')]
        window.getControl(1100).position=1
        refresh()
        self.assertEqual(window.builtin_calls,[('Control.SetFocus(1100)',True)])
        self.assertIsNone(window.pending_focus,'Do not fall back to the asynchronous Window focus setter.')
        self.assertEqual(window.getFocusId(),1100)
        self.assertEqual(window.getControl(1100).getSelectedPosition(),1)
        self.assertEqual(window.dashboard[1100][1]['id'],TARGET)
        ok();self.assertEqual(json.loads(window.commands[-1][1]),{'id':TARGET,'resume':True})


if __name__=='__main__':unittest.main()
