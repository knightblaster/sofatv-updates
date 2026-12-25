"""Actual candidate helpers and action methods; native transport is simulated."""
from pathlib import Path
import ast
import importlib.util
import json
import sys
import types
import unittest
from unittest.mock import patch

HERE=Path(__file__).resolve().parent
LIB=HERE.parent/'addons/script.sofatv/resources/lib'
spec=importlib.util.spec_from_file_location('selection_rpc_candidate_window',LIB/'ui_window.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)


class Item:
    def __init__(self,name):self.name=name;self.props={}
    def setProperty(self,key,value):self.props[key]=value


class Control:
    def __init__(self):self.items=[];self.position=0;self.deferred=False;self.pending=None
    def reset(self):
        if not self.deferred:self.items=[];self.position=0
    def addItems(self,items):
        if self.deferred:self.pending=items
        else:self.items=list(items)
    def apply(self):self.items=list(self.pending);self.pending=None;self.position=0
    def selectItem(self,index):self.position=index
    def setEnabled(self,value):self.enabled=bool(value)
    def setLabel(self,value):self.label=value
    def setText(self,value):self.text=value
    def setVisible(self,value):self.visible=bool(value)
    def setHeight(self,value):self.height=value
    def setPercent(self,value):self.percent=value


class Native:
    def getControl(self,ident):return self.controls.setdefault(ident,Control())


class Window(m.ControlCache,Native):
    def __init__(self):
        self.controls={};self.props={};self.ready=True;self.window_id=13000;self.generation='123';self.view='home'
        self.dashboard_focus=1102;self.focus=415;self.calls=[];self.before_rpc=None;self.response_edit=None
        self.clearControlCache()
    def setProperty(self,key,value):self.props[key]=value
    def bind(self,ident,count):self.setListItems(ident,[Item(str(i)) for i in range(count)])
    def rpc(self,raw):
        request=json.loads(raw);self.calls.append(request)
        if self.before_rpc:self.before_rpc()
        labels=request['params']['labels'];result={}
        for label in labels:
            if label=='Window.Property(sofatv.selection_owner)':value=self.props.get('sofatv.selection_owner','')
            elif label=='System.CurrentControlId':value=str(self.focus)
            else:
                ident=int(label.split('(')[1].split(')')[0]);control=self.controls[ident]
                if label.endswith('.CurrentItem'):value=str(control.position+1)
                elif label.endswith('.NumAllItems'):value=str(len(control.items))
                else:value=control.items[control.position].props.get('sofatv.selection_model','') if 0<=control.position<len(control.items) else ''
            result[label]=value
        response={'jsonrpc':'2.0','id':1,'result':result}
        if self.response_edit:self.response_edit(response)
        return json.dumps(response)


def actual_method(filename,classname,name):
    tree=ast.parse((LIB/filename).read_text())
    node=next(n for cls in tree.body if isinstance(cls,ast.ClassDef) and cls.name==classname for n in cls.body if isinstance(n,ast.FunctionDef) and n.name==name)
    env={'local_art':lambda value:'','clean_text':lambda value,*args:str(value)}
    exec(compile(ast.Module(body=[node],type_ignores=[]),'<actual candidate '+classname+'.'+name+'>','exec'),env)
    return env[name]


class SelectionRPC(unittest.TestCase):
    def setUp(self):
        m.MODALS=m.ModalRegistry();self.window=Window();self.native=types.SimpleNamespace(executeJSONRPC=self.window.rpc)
        self.mock=patch.dict(sys.modules,{'xbmc':self.native});self.mock.start()
    def tearDown(self):self.mock.stop()
    def test_module_still_imports_without_Kodi(self):
        with patch.dict(sys.modules,{'xbmc':None}):
            spec=importlib.util.spec_from_file_location('selection_rpc_no_Kodi',LIB/'ui_window.py')
            module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
            self.assertIsNotNone(module.ModalRegistry())
    def test_absolute_nonzero_position_not_viewport_and_action_button_focus_allowed(self):
        w=self.window;w.bind(1102,24);w.controls[1102].position=17
        self.assertEqual(w.selectedPosition(1102),17);self.assertEqual(w.focus,415)
        self.assertFalse(any(label.endswith('.Position') for label in w.calls[0]['params']['labels']))
    def test_four_home_rails_one_module_RPC_before_rebind(self):
        w=self.window
        for ident in range(1100,1104):w.bind(ident,24);w.controls[ident].position=ident-1100+4
        self.assertEqual(w.selectedPositions((1100,1101,1102,1103)),{1100:4,1101:5,1102:6,1103:7})
        self.assertEqual(len(w.calls),1);self.assertEqual(w.calls[0]['method'],'XBMC.GetInfoLabels')
    def test_unbound_empty_and_initializing_do_not_call_native(self):
        w=self.window;self.assertEqual(w.selectedPosition(900),-1)
        w.bind(900,0);self.assertEqual(w.selectedPosition(900),-1)
        w.bind(900,3);w._initializing=True;self.assertEqual(w.selectedPosition(900),-1)
        self.assertEqual(w.calls,[])
    def test_foreign_same_13001_owner_nonce_rejected(self):
        w=self.window;w.window_id=13001;w.bind(900,3);w.controls[900].position=1
        self.assertEqual(w.selectedPosition(900),1)
        w.props['sofatv.selection_owner']='foreign-same-native-window-id'
        self.assertEqual(w.selectedPosition(900),-1)
    def test_new_cache_epoch_and_new_model_reject_old_equal_count_native_bind(self):
        w=self.window;w.bind(900,3);w.controls[900].position=2
        self.assertEqual(w.selectedPosition(900),2)
        w.controls[900].deferred=True;w.bind(900,3)
        # The old getter would still yield2 and activate a different new row.
        self.assertEqual(w.controls[900].position,2);self.assertEqual(w.selectedPosition(900),-1)
        w.controls[900].apply();self.assertEqual(w.selectedPosition(900),0)
        old_tag=w.controls[900].items[0].props['sofatv.selection_model'];w.clearControlCache()
        self.assertEqual(w.selectedPosition(900),-1);self.assertNotEqual(old_tag.split(':')[0],w._sofatv_selection_owner)
    def test_reentrant_Home_retirement_generation_focus_and_model_changes_reject(self):
        mutations=[lambda w:setattr(m.MODALS,'home_epoch',1),lambda w:setattr(w,'ready',False),
            lambda w:setattr(w,'_closing',True),lambda w:setattr(w,'returning_home',True),
            lambda w:setattr(w,'generation','124'),lambda w:setattr(w,'dashboard_focus',1101),lambda w:w.bind(900,3)]
        for mutate in mutations:
            m.MODALS=m.ModalRegistry();w=Window();w.bind(900,3);w.before_rpc=lambda:mutate(w)
            with patch.dict(sys.modules,{'xbmc':types.SimpleNamespace(executeJSONRPC=w.rpc)}):self.assertEqual(w.selectedPosition(900),-1)
    def test_top_owned_opening_child_allowed_but_parent_hidden_by_child_rejected(self):
        w=self.window;w.bind(900,3);m.MODALS.enter(w)
        self.assertEqual(w.selectedPosition(900),0)  # Before initialized() identity publication.
        m.MODALS.enter(types.SimpleNamespace());self.assertEqual(w.selectedPosition(900),-1)
    def test_hidden_fullscreen_missing_marker_invalid_bounds_and_malformed_RPC_reject(self):
        w=self.window;w.bind(900,3)
        for edit in [lambda r:r['result'].__setitem__('Window.Property(sofatv.selection_owner)',''),
            lambda r:r['result'].__setitem__('Container(900).NumAllItems','2'),
            lambda r:r['result'].__setitem__('Container(900).CurrentItem','0'),
            lambda r:r['result'].__setitem__('Container(900).CurrentItem','4'),
            lambda r:r['result'].__setitem__('Container(900).CurrentItem','١'),
            lambda r:r['result'].__setitem__('Container(900).ListItem.Property(sofatv.selection_model)',''),
            lambda r:r['result'].__setitem__('System.CurrentControlId','0'),
            lambda r:r.__setitem__('id',True),lambda r:r.__setitem__('error',{})]:
            w.response_edit=edit;self.assertEqual(w.selectedPosition(900),-1)
        for raw in ('invalid','null','[]','[1]','true','1','\"scalar\"'):
            self.native.executeJSONRPC=lambda request:raw;self.assertEqual(w.selectedPosition(900),-1)
    def test_explicit_focus_guard_does_not_break_unfocused_rail_or_play_button_queries(self):
        w=self.window;w.bind(900,3);w.focus=607
        self.assertEqual(w.selectedPosition(900),0);self.assertEqual(w.selectedPosition(900,focus=900),-1)
        self.assertEqual(w.selectedPosition(900,focus=(900,607)),0)
    def test_actual_Live_activate_invalid_selection_never_pages_and_real_tails_work(self):
        tree=ast.parse((LIB/'television.py').read_text());method=next(n for c in tree.body if isinstance(c,ast.ClassDef) and c.name=='Television' for n in c.body if isinstance(n,ast.FunctionDef) and n.name=='activate')
        env={};exec(compile(ast.fix_missing_locations(ast.Module(body=[ast.ClassDef(name='Actual',bases=[],keywords=[],body=[method],decorator_list=[])],type_ignores=[])),'<actual candidate activate>','exec'),env)
        for offset,more,length,selected,expected in [(0,True,250,-1,None),(0,True,250,250,250),(250,True,50,50,0),(250,True,50,51,500),(250,False,50,51,None)]:
            w=env['Actual']();w.view='live';w.rows=[{}]*length;w.offset=offset;w.has_more=more;w.selected_row=lambda:None;w.selectedPosition=lambda ident:selected;called=[];w.populate_channels=lambda:called.append(w.offset)
            w.activate();self.assertEqual(called,[] if expected is None else [expected])
    def test_nonzero_paint_survives_Guide_closing_native_init_but_actions_stay_fresh(self):
        w=self.window;w.bind(1102,24);w.selectListItem(1102,7)
        self.assertEqual(w.selectedPosition(1102),7)
        m.MODALS.enter(types.SimpleNamespace(window_id=13001,_closing=True,ready=False))
        w.clearControlCache();w._initializing=True
        self.assertEqual(w.selectedPosition(1102),-1)
        self.assertEqual(w.paintPositions({1102:24}),{1102:7})
        self.assertEqual(w.selectedPosition(1102),-1)
        w.setListItems(1102,[Item(str(i)) for i in range(24)]);w.selectListItem(1102,7)
        self.assertEqual(w.paintPositions({1102:24}),{1102:7})
        self.assertTrue(all(type(v) in (str,int,type(None)) for row in w._sofatv_selection_paint.values() for v in row))
    def test_paint_cache_cannot_cross_Home_generation_retirement_view_or_model_count(self):
        for change in ('Home','generation','closing','ready','returning','view','count'):
            m.MODALS=m.ModalRegistry();w=Window();w.bind(1102,24);w.selectListItem(1102,7);w.clearControlCache();w._initializing=True
            count=24
            if change=='Home':m.MODALS.home_epoch+=1
            elif change=='generation':w.generation='999'
            elif change=='closing':w._closing=True
            elif change=='ready':w.ready=False
            elif change=='returning':w.returning_home=True
            elif change=='view':w.view='live'
            else:count=23
            with patch.dict(sys.modules,{'xbmc':types.SimpleNamespace(executeJSONRPC=w.rpc)}):
                self.assertEqual(w.paintPositions({1102:count}),{1102:-1},change)
    def test_actual_initial_Home_paint_keeps_title_and_buttons_while_actions_reject(self):
        w=self.window;w.dashboard={1102:[{'kind':'channel','id':'c','name':'Known channel'}]};w.bind(1102,1);w._initializing=True
        w.selected_row=types.MethodType(actual_method('television.py','Television','selected_row'),w)
        self.assertIsNone(w.selected_row())
        actual_method('television.py','Television','update_details')(w)
        self.assertEqual(w.controls[1204].label,'Known channel');self.assertTrue(w.controls[416].enabled)
        self.assertIsNone(w.selected_row())
    def test_actual_Library_hidden_parent_paints_More_without_action_fallback(self):
        w=self.window;w.view='recorded';w.rows=[{'_kind':'group','title':'Known programme','count':2,'series':False}];w.bind(900,1)
        w.selected=types.MethodType(actual_method('ui_screens.py','RecordingLibrary','selected'),w)
        m.MODALS.enter(w);m.MODALS.enter(types.SimpleNamespace(_closing=True,ready=False))
        self.assertIsNone(w.selected())
        actual_method('ui_screens.py','RecordingLibrary','details')(w)
        self.assertEqual(w.controls[303].label,'Known programme');self.assertTrue(w.controls[600].enabled)
        self.assertIsNone(w.selected())
    def test_actual_Hub_paint_keeps_Open_while_unready_native_model_rejects_actions(self):
        w=self.window;w.rows=[{'title':'Saved channel','id':'c'}];w.options=None;w.bind(900,1);w._initializing=True
        w.selected=types.MethodType(actual_method('ui_hub.py','CachedBrowser','selected'),w)
        self.assertIsNone(w.selected());actual_method('ui_hub.py','CachedBrowser','details')(w)
        self.assertTrue(w.controls[600].enabled);self.assertEqual(w.controls[303].label,'Saved channel');self.assertIsNone(w.selected())
    def test_actual_Library_rebuild_retains_old_row_identity_not_just_index(self):
        tree=ast.parse((LIB/'ui_screens.py').read_text())
        method=next(n for cls in tree.body if isinstance(cls,ast.ClassDef) and cls.name=='RecordingLibrary' for n in cls.body if isinstance(n,ast.FunctionDef) and n.name=='_populate')
        prefix=method.body[:4];env={'self':types.SimpleNamespace(rows=[{'id':'a'},{'id':'b'}],getControl=lambda ident:None,paintPositions=lambda counts:{900:1},row_key=lambda row:row['id']),'wanted':None}
        exec(compile(ast.Module(body=prefix,type_ignores=[]),'<actual Library old-key prefix>','exec'),env)
        self.assertEqual(env['old_key'],'b')
        node=next(n for n in ast.walk(method) if isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute) and n.func.attr=='selectListItem')
        chosen=[];env.update(self=types.SimpleNamespace(rows=[{'id':'b'},{'id':'a'}],row_key=lambda row:row['id'],selectListItem=lambda ident,index:chosen.append(index)),items=[1,2])
        exec(compile(ast.fix_missing_locations(ast.Module(body=[ast.Expr(value=node)],type_ignores=[])),'<actual Library matching selection>','exec'),env)
        self.assertEqual(chosen,[0])
    def test_static_list_callers_use_RPC_reader_and_central_bindings(self):
        bindings=0
        for name in ('television.py','ui_screens.py','ui_dialogs.py','ui_hub.py'):
            body=(LIB/name).read_text();self.assertNotIn('.getSelectedPosition()',body);self.assertNotIn('.reset()',body)
            bindings+=body.count('self.setListItems(')
        self.assertEqual(bindings,7)
        body=(LIB/'television.py').read_text();self.assertLess(body.index('positions=self.paintPositions'),body.index('for slot,key in enumerate(layout'))
        tree=ast.parse((LIB/'ui_window.py').read_text());method=next(node for cls in tree.body if isinstance(cls,ast.ClassDef) and cls.name=='ControlCache' for node in cls.body if isinstance(node,ast.FunctionDef) and node.name=='selectedPositions')
        calls=[node for node in ast.walk(method) if isinstance(node,ast.Call) and isinstance(node.func,ast.Attribute) and isinstance(node.func.value,ast.Name) and node.func.value.id=='xbmc' and node.func.attr=='executeJSONRPC']
        self.assertEqual(len(calls),1)



if __name__=='__main__':unittest.main()
