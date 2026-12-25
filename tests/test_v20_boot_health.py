"""Health-service failure recovery without rebooting or opening any device."""
import ast
import importlib.util
import json
from pathlib import Path
import struct
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tools'));sys.path.insert(0,str(ROOT/'addons/script.sofatv/resources/lib'))
spec=importlib.util.spec_from_file_location('sofatv_boot_health_checks',ROOT/'tools/system_ota.py')
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)


class BootHealthTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name);self.data=self.root/'data';self.data.mkdir()
        self.dt=self.root/'dt';self.dt.mkdir()
        self.engine=SimpleNamespace(data=self.data,dt=self.dt,runner=Mock(),health=Mock(side_effect=OSError('synthetic fault')))
    def tearDown(self):self.temp.cleanup()
    def boot(self,phase='trial',trial=True,slot=3):
        (self.data/'journal.json').write_text(json.dumps({'phase':phase,'slot':3}))
        (self.dt/'tryboot').write_bytes(struct.pack('>I',int(trial)));(self.dt/'partition').write_bytes(struct.pack('>I',slot))
    def test_unexpected_health_fault_reboots_only_current_pending_trial(self):
        self.boot();self.assertFalse(module.bootstrap_health(self.engine));self.engine.runner.assert_called_once_with(['reboot'],check=False)
    def test_normal_or_unrelated_boot_fault_never_reboots(self):
        for phase,trial,slot in (('committed',True,3),('trial',False,3),('trial',True,2)):
            self.engine.runner.reset_mock();self.boot(phase,trial,slot)
            self.assertFalse(module.bootstrap_health(self.engine));self.engine.runner.assert_not_called()
    def test_success_has_no_fallback_reboot(self):
        self.boot();self.engine.health=Mock(return_value=True)
        self.assertTrue(module.bootstrap_health(self.engine));self.engine.runner.assert_not_called()


def unit_fields(text):
    fields={}
    for line in text.splitlines():
        key,sep,value=line.partition('=')
        if sep:fields.setdefault(key,[]).extend(value.split())
    return fields


class BootOrderingTests(unittest.TestCase):
    def test_installed_health_service_does_not_create_graphical_boot_cycle(self):
        tree=ast.parse((ROOT/'tools/prepare_seed.py').read_text())
        health=next(node.value for node in ast.walk(tree) if isinstance(node,ast.Constant) and isinstance(node.value,str)
            and node.value.startswith('[Unit]') and 'Description=SofaTV system update health' in node.value)
        units={
            'multi-user.target':{'Requires':['basic.target'],'After':['basic.target']},
            'graphical.target':{'Requires':['multi-user.target'],'After':['multi-user.target']},
            'kodi.service':{'Requires':['graphical.target'],'After':['network-online.target','graphical.target']},
            'kodi.target':{'Requires':['multi-user.target','graphical.target','network-online.target'],'After':['network-online.target','graphical.target'],'Wants':['kodi.service']},
            'sofatv-system-health.service':unit_fields(health)}
        target=units['sofatv-system-health.service']['WantedBy'][0]
        units[target].setdefault('Wants',[]).append('sofatv-system-health.service')
        graph={name:set(fields.get('After',[])) for name,fields in units.items()}
        # systemd targets with normal default dependencies order themselves
        # after their Wants/Requires units. This exposed the original cycle.
        for name,fields in units.items():
            if name.endswith('.target'):graph[name].update(fields.get('Wants',[])+fields.get('Requires',[]))
        active=set();visited=set()
        def visit(name):
            if name in active:self.fail('System boot ordering cycle through '+name)
            if name in visited:return
            active.add(name)
            for previous in graph.get(name,()):visit(previous)
            active.remove(name);visited.add(name)
        for name in graph:visit(name)
        self.assertNotIn('kodi.service',units['sofatv-system-health.service'].get('Requires',[]),
            'A failed Kodi start must still permit the independent rollback health timeout.')


if __name__=='__main__':unittest.main()
