"""A remote OK on a Home rail acts once whether Kodi sends action, click or both."""
import ast
from pathlib import Path
import threading
import types
import unittest
import sys
from unittest.mock import Mock

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'addons/script.sofatv'))
from resources.lib.ui_window import home_action
TREE=ast.parse((ROOT/'addons/script.sofatv/resources/lib/television.py').read_text())
HOME=next(n for n in TREE.body if isinstance(n,ast.ClassDef) and n.name=='Television')


def controller(clock,modal):
    methods={'onClick','activate_click','dispatch_click','activate','onAction','onFocus','home_focus','_show_guide'}
    cls=ast.ClassDef(name='HomeController',bases=[],keywords=[],decorator_list=[],body=[n for n in HOME.body if isinstance(n,ast.FunctionDef) and n.name in methods])
    namespace={'time':types.SimpleNamespace(monotonic=lambda:clock[0]),'RecordingError':RuntimeError,'home_action':home_action,
        'error':Mock(),'show_library':modal,'show_guide':modal,'show_programme':modal,
        'MODALS':types.SimpleNamespace(home_epoch=0),
        'xbmcgui':types.SimpleNamespace(getCurrentWindowId=lambda:13000,getCurrentWindowDialogId=lambda:9999)}
    exec(compile(ast.fix_missing_locations(ast.Module(body=[cls],type_ignores=[])),'<production Home activation>','exec'),namespace)
    window=namespace['HomeController']();window.ready=True;window.populating=False;window.view='home'
    window._lifecycle=threading.RLock();window.last_click=None;window.select_pair=None
    window.generation='123';window.window_id=13000;window.getProperty=lambda key:''
    window.focus=1101;window.dashboard_focus=1101;window.row={'id':'one','kind':'channel'}
    window.selected_row=lambda:window.row;window.getFocusId=lambda:window.focus
    window.setFocusId=lambda ident:setattr(window,'focus',ident);window.update_details=Mock()
    window.populate_groups=Mock();window.populate_channels=Mock()
    window.store=types.SimpleNamespace(command=Mock(),config=lambda:True,count=lambda:12)
    return window


def event(window,kind):
    if kind=='action':window.onAction(types.SimpleNamespace(getId=lambda:7))
    else:window.onClick(window.focus)


class HomeActivationTests(unittest.TestCase):
    def test_action_only_activates_the_selected_channel_once(self):
        window=controller([1.],Mock());event(window,'action')
        window.store.command.assert_called_once_with('play','one')

    def test_normal_action_and_click_both_orders_queue_one_command(self):
        for order in (('action','click'),('click','action')):
            with self.subTest(order=order):
                clock=[1.];window=controller(clock,Mock())
                for kind in order:event(window,kind);clock[0]+=.8
                window.store.command.assert_called_once_with('play','one')

    def test_later_same_source_press_still_works_when_the_counterpart_is_missing(self):
        for kind in ('action','click'):
            with self.subTest(kind=kind):
                clock=[1.];window=controller(clock,Mock());event(window,kind)
                clock[0]+=.1;event(window,kind)
                self.assertEqual(window.store.command.call_count,1)
                clock[0]+=.3;event(window,kind)
                self.assertEqual(window.store.command.call_count,2)

    def test_cancelled_long_modal_does_not_reopen_from_the_complementary_callback(self):
        for row in ({'id':'timer-one','kind':'timer'},{'id':'empty-guide','kind':'empty','action':'guide'}):
            for order in (('action','click'),('click','action')):
                with self.subTest(row=row,order=order):
                    clock=[1.];opens=[]
                    def modal(*args,**kwargs):
                        opens.append('open');clock[0]+=2.5
                        # Native focus restoration to the invoking Home rail
                        # must retain the pending complementary-event token.
                        window.onFocus(window.focus)
                    window=controller(clock,modal);window.row=row
                    event(window,order[0]);clock[0]+=1.;event(window,order[1])
                    self.assertEqual(opens,['open'])
                    window.store.command.assert_not_called()
                    clock[0]+=.4;event(window,order[0])
                    self.assertEqual(opens,['open','open'],'A genuinely later OK must remain usable after Back')

    def test_user_navigation_to_another_id_is_not_dropped_as_a_counterpart(self):
        clock=[1.];window=controller(clock,Mock());event(window,'action')
        window.onAction(types.SimpleNamespace(getId=lambda:2))
        window.row={'id':'two','kind':'channel'};clock[0]+=.1;event(window,'click')
        self.assertEqual(window.store.command.call_args_list,[unittest.mock.call('play','one'),unittest.mock.call('play','two')])

    def test_background_replacement_is_not_activated_by_the_previous_rows_counterpart(self):
        for order in (('action','click'),('click','action')):
            with self.subTest(order=order):
                clock=[1.];window=controller(clock,Mock());event(window,order[0])
                window.row={'id':'replacement','kind':'channel'};clock[0]+=4.
                window.onFocus(1101);event(window,order[1])
                window.store.command.assert_called_once_with('play','one')
                clock[0]+=.4;event(window,order[0])
                self.assertEqual(window.store.command.call_args_list[-1],unittest.mock.call('play','replacement'))

    def test_empty_favourites_to_live_ignores_its_delayed_hidden_rail_click(self):
        clock=[1.];window=controller(clock,Mock())
        window.row={'id':'empty-favourites','kind':'empty','action':'live'}
        event(window,'action');self.assertEqual(window.view,'live');self.assertEqual(window.focus,200)
        window.row={'id':'live-channel','kind':'channel'};clock[0]+=4.
        window.onClick(1101)
        window.store.command.assert_not_called()
        window.populate_groups.assert_called_once();window.populate_channels.assert_called_once()

    def test_real_navigation_clears_pair_but_same_focus_restoration_does_not(self):
        clock=[1.];window=controller(clock,Mock());event(window,'action')
        pair=window.select_pair;window.onFocus(1101);self.assertEqual(window.select_pair,pair)
        window.onAction(types.SimpleNamespace(getId=lambda:2));self.assertIsNone(window.select_pair)
        clock[0]+=.4;event(window,'click');self.assertEqual(window.store.command.call_count,2)

    def test_non_rail_select_does_not_use_the_fallback(self):
        window=controller([1.],Mock());window.focus=405
        event(window,'action');window.store.command.assert_not_called()
        self.assertEqual(window.select_pair,(405,'action',False))

    def test_live_to_home_button_pair_does_not_select_the_newly_focused_rail(self):
        for order in (('action','click'),('click','action')):
            with self.subTest(order=order):
                clock=[1.];window=controller(clock,Mock());window.view='live';window.focus=412
                event(window,order[0]);clock[0]+=1.
                if order[0]=='click':
                    window.getFocusId=Mock(side_effect=AssertionError('Late paired action must not resolve the new rail focus'))
                event(window,order[1])
                self.assertEqual(window.view,'home');self.assertEqual(window.focus,1101)
                window.store.command.assert_not_called()
                window.populate_groups.assert_called_once();window.populate_channels.assert_called_once()

    def test_nonrail_modal_return_to_rail_cannot_synthesize_another_select(self):
        for order in (('action','click'),('click','action')):
            with self.subTest(order=order):
                clock=[1.];window=controller(clock,Mock());window.focus=405;opens=[]
                def modal():
                    opens.append('settings');clock[0]+=2.5;window.focus=1101;window.onFocus(1101)
                window.settings=modal
                event(window,order[0]);clock[0]+=1.;event(window,order[1])
                self.assertEqual(opens,['settings']);window.store.command.assert_not_called()
                clock[0]+=.4;event(window,'action')
                window.store.command.assert_called_once_with('play','one')

    def test_ordinary_nonrail_click_and_same_source_later_press_remain_usable(self):
        clock=[1.];window=controller(clock,Mock());window.focus=405;window.settings=Mock()
        window.onClick(405);clock[0]+=.1;window.onClick(405)
        self.assertEqual(window.settings.call_count,1)
        clock[0]+=.3;window.onClick(405)
        self.assertEqual(window.settings.call_count,2);window.store.command.assert_not_called()

    def test_refresh_busy_and_retired_windows_do_not_activate(self):
        for ready,populating in ((True,True),(False,False)):
            window=controller([1.],Mock());window.ready=ready;window.populating=populating
            event(window,'action');event(window,'click');window.store.command.assert_not_called()


if __name__=='__main__':unittest.main()
