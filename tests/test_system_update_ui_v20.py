"""Prepared system trials can be retried without promising a second image write."""
import ast,sys,types,unittest
from pathlib import Path
from unittest.mock import Mock,patch
ROOT=Path(__file__).resolve().parents[1];APP=ROOT/'addons/script.sofatv'
sys.path.insert(0,str(APP))


class PreparedSystemUI(unittest.TestCase):
    def run_menu(self,restart=False,confirmed=True,operation='install'):
        state={'version':'2.0.0','current_slot':2,'available':'2.0.1','can_install':True,
               'restart_ready':restart,'prepared_operation':operation,'rollback_available':False}
        fake=types.ModuleType('resources.lib.system_update');fake.SystemUpdates=lambda store:types.SimpleNamespace(status=lambda:state)
        notify=Mock();scope={'__package__':'resources.lib','select':Mock(return_value=1),
            'confirm':Mock(return_value=confirmed),'message':Mock(),'xbmcgui':types.SimpleNamespace(Dialog=lambda:types.SimpleNamespace(notification=notify))}
        source=APP/'resources/lib/recording_ui.py';node=next(n for n in ast.parse(source.read_text()).body if getattr(n,'name',None)=='show_system_updates')
        exec(compile(ast.fix_missing_locations(ast.Module(body=[node],type_ignores=[])),str(source),'exec'),scope)
        store=types.SimpleNamespace(meta=lambda key,default:default,command=Mock())
        with patch.dict(sys.modules,{'resources.lib.system_update':fake}):scope['show_system_updates'](types.SimpleNamespace(store=store))
        return scope,store,notify
    def test_prepared_install_and_rollback_share_verified_restart_action(self):
        for operation in ('install','rollback'):
            with self.subTest(operation=operation):
                scope,store,notify=self.run_menu(restart=True,operation=operation)
                labels=scope['select'].call_args.args[1];details=scope['select'].call_args.kwargs['details']
                self.assertEqual(labels[1],'Restart prepared system · 2.0.1');self.assertIn('already written',details[1])
                title,review=scope['confirm'].call_args.args
                self.assertEqual(title,'Restart prepared system?');self.assertIn('recheck',review);self.assertIn('Both TVs must be idle',review)
                self.assertEqual(scope['confirm'].call_args.kwargs['yes_label'],'Restart when idle')
                store.command.assert_called_once_with('install-system-update');notify.assert_called_once_with('SofaTV','Prepared system restart queued')
    def test_declining_prepared_restart_does_not_queue_or_notify(self):
        scope,store,notify=self.run_menu(restart=True,confirmed=False)
        store.command.assert_not_called();notify.assert_not_called()
    def test_normal_install_labels_and_command_remain_intact(self):
        scope,store,notify=self.run_menu()
        self.assertEqual(scope['select'].call_args.args[1][1],'Install verified system update · 2.0.1')
        self.assertEqual(scope['confirm'].call_args.args[0],'Install system update?')
        self.assertEqual(scope['confirm'].call_args.kwargs['yes_label'],'Install when idle')
        store.command.assert_called_once_with('install-system-update');notify.assert_called_once_with('SofaTV','System installation queued')


if __name__=='__main__':unittest.main()
