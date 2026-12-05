from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'addons/script.sofatv'))
from resources.lib.network import open_network_settings


class NetworkSettingsTests(unittest.TestCase):
    def test_recording_guard_prevents_network_configuration(self):
        dialog=Mock();execute=Mock()
        self.assertFalse(open_network_settings(dialog,execute,recording_busy=True))
        execute.assert_not_called()
        self.assertIn('recording',dialog.ok.call_args.args[1].lower())

    def test_native_network_configuration_opens_without_handling_passwords(self):
        dialog=Mock();dialog.ok.return_value=True;execute=Mock()
        self.assertTrue(open_network_settings(dialog,execute))
        execute.assert_called_once_with('RunScript(service.libreelec.settings)')
        instructions=dialog.ok.call_args.args[1]
        self.assertIn('Connections',instructions)
        self.assertIn('Philippines',instructions)

    def test_dismissing_instructions_does_not_change_the_network(self):
        dialog=Mock();dialog.ok.return_value=False;execute=Mock()
        self.assertFalse(open_network_settings(dialog,execute))
        execute.assert_not_called()


if __name__=='__main__':
    unittest.main()
