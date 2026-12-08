"""Home aborts the whole owned workflow; ordinary picker Back stays ordinary."""
import ast
import calendar
import datetime as dt
from pathlib import Path
import sys
import time
import types
import unittest

ROOT=Path(__file__).resolve().parents[1]
APP=ROOT/'addons/script.sofatv'
sys.path.insert(0,str(APP))
from resources.lib.ui_window import ModalRegistry,HomeReturn,home_action


def functions(path,names,namespace):
    nodes=[node for node in ast.parse(path.read_text()).body if isinstance(node,ast.FunctionDef) and node.name in names]
    exec(compile(ast.fix_missing_locations(ast.Module(body=nodes,type_ignores=[])),str(path),'exec'),namespace)


class HomeWorkflowCancellationTests(unittest.TestCase):
    def run_picker(self,kind,home=True,parent=False):
        registry=ModalRegistry();opened=[];events=[];outer_choice={'day':0,'time':1,'days':7}[kind]
        choice_tree=ast.parse((APP/'resources/lib/ui_dialogs.py').read_text())
        choice_cls=next(node for node in choice_tree.body if isinstance(node,ast.ClassDef) and node.name=='Choices')
        cancel=next(node for node in choice_cls.body if isinstance(node,ast.FunctionDef) and node.name=='cancel_for_home')
        cancel_namespace={};exec(compile(ast.fix_missing_locations(ast.Module(body=[cancel],type_ignores=[])),'<production Home cancellation>','exec'),cancel_namespace)
        class Choice:
            cancel_for_home=cancel_namespace['cancel_for_home']
            def __init__(self,*args,**kwargs):self.result=-1;self.ready=True;opened.append(kwargs['title']);self.number=len(opened)
            def close(self):self.ready=False
            def doModal(self):
                if self.number==1:self.result=outer_choice
                elif self.number==2 and home:registry.return_home('owner',lambda:events.append('home'),lambda:True)
        namespace={'ROOT':ROOT,'Choices':Choice,'MODALS':registry,'HomeReturn':HomeReturn}
        functions(APP/'resources/lib/ui_dialogs.py',{'choose'},namespace)
        namespace.update({'select':namespace['choose'],'calendar':calendar,'dt':dt,'time':time,'local_timestamp':lambda *args:0})
        functions(APP/'resources/lib/tv_inputs.py',{'pick_date','pick_time','pick_datetime','pick_days'},namespace)
        owner_tree=ast.parse((APP/'resources/lib/television.py').read_text())
        owner=next(n for n in owner_tree.body if isinstance(n,ast.ClassDef) and n.name=='Television')
        click=next(n for n in owner.body if isinstance(n,ast.FunctionDef) and n.name=='onClick')
        click_namespace={'home_action':home_action};exec(compile(ast.fix_missing_locations(ast.Module(body=[click],type_ignores=[])),'<production Home click>','exec'),click_namespace)
        token=registry.enter(types.SimpleNamespace(window_id=13001,close=lambda:events.append('close-library'))) if parent else None
        def action(*args):
            result=namespace['pick_days']([]) if kind=='days' else namespace['pick_datetime']('Recording time',int(time.time()))
            events.append(('ordinary-back',result))
        context=types.SimpleNamespace(ready=True,activate_click=action)
        click_namespace['onClick'](context,405)
        if token is not None:registry.leave(token)
        self.assertFalse(registry.stack);self.assertIsNone(registry.pending)
        return opened,events

    def test_home_in_nested_day_time_and_empty_days_unwinds_without_new_dialog(self):
        for kind in ('day','time','days'):
            for parent in (False,True):
                with self.subTest(picker=kind,library_parent=parent):
                    opened,events=self.run_picker(kind,home=True,parent=parent)
                    self.assertEqual(len(opened),2,'A Home cancellation must not open the outer picker again')
                    self.assertEqual(events,['close-library','home'] if parent else ['home'])

    def test_ordinary_day_or_time_back_returns_to_outer_picker(self):
        for kind in ('day','time'):
            with self.subTest(picker=kind):
                opened,events=self.run_picker(kind,home=False)
                self.assertEqual(len(opened),3)
                self.assertEqual(events,[('ordinary-back',None)])

    def test_pending_home_refuses_new_child_and_cancellation_boundary_is_specific(self):
        registry=ModalRegistry();registry.pending=('owner',lambda:None,lambda:False)
        with self.assertRaises(HomeReturn):registry.enter(object())
        @home_action
        def bad():raise ValueError('A real failure must not be swallowed')
        with self.assertRaisesRegex(ValueError,'real failure'):bad()


if __name__=='__main__':unittest.main()
