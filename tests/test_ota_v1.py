import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace
import zipfile

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'addons/script.sofatv'))
from resources.lib.core import Store
from resources.lib.ota import Updates,UpdateError,repository_asset
from resources.lib.update_policy import UpdatePolicy
import test_ota as fixtures

class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.store=Store(self.temp.name)
        self.policy=UpdatePolicy(self.store,'0.3.0');self.stage={'version':'1.0.0'}
    def tearDown(self):self.temp.cleanup()
    def test_default_remains_manual_with_anytime_window(self):
        self.assertIsNone(self.policy.maintenance());self.assertTrue(self.policy.within_maintenance())
        self.assertFalse(self.policy.should_auto_install(self.stage,True))
    def test_daytime_window_boundary_and_safety_gates(self):
        self.policy.set_auto_install(True);self.policy.set_maintenance(2,5)
        for hour,wanted in ((1,False),(2,True),(4,True),(5,False)):
            with patch('resources.lib.update_policy.time.localtime',return_value=SimpleNamespace(tm_hour=hour)):
                self.assertEqual(self.policy.should_auto_install(self.stage,True),wanted)
                self.assertFalse(self.policy.should_auto_install(self.stage,False))
                self.assertFalse(self.policy.should_auto_install(self.stage,True,{'phase':'rolled-back','version':'1.0.0'}))
    def test_cross_midnight_window_and_preferences_survive_restart_toggles(self):
        self.policy.set_maintenance(23,3);self.policy.set_auto_install(True)
        for hour,wanted in ((22,False),(23,True),(0,True),(2,True),(3,False)):
            self.assertEqual(self.policy.within_maintenance(hour),wanted)
        self.policy.set_auto_install(False)
        restarted=UpdatePolicy(Store(self.temp.name),'0.3.0')
        self.assertEqual(restarted.maintenance(),{'start':23,'end':3});self.assertFalse(restarted.auto_install_enabled())
        restarted.set_auto_install(True);restarted.set_maintenance()
        self.assertTrue(restarted.auto_install_enabled());self.assertIsNone(restarted.maintenance())
    def test_invalid_windows_are_rejected_and_corrupt_window_fails_closed(self):
        for start,end in ((0,0),(-1,3),(23,24),(None,5),(True,5),('2',4)):
            with self.assertRaises(ValueError):self.policy.set_maintenance(start,end)
        self.policy.settings.write_text('{"auto_install":true,"maintenance":{"start":2}}')
        self.assertFalse(self.policy.within_maintenance(2));self.assertFalse(self.policy.should_auto_install(self.stage,True))

class BetaTests(unittest.TestCase):
    setUp=fixtures.UpdateTests.setUp
    tearDown=fixtures.UpdateTests.tearDown
    signed=fixtures.UpdateTests.signed
    def package(self, release='1.0.0'):
        value=io.BytesIO()
        with zipfile.ZipFile(value,'w',zipfile.ZIP_DEFLATED) as archive:
            for addon in ('script.sofatv','skin.sofatv'):
                archive.writestr(addon+'/addon.xml','<addon id="%s" version="%s"/>'%(addon,release))
                archive.writestr(addon+'/new.txt','candidate')
        return value.getvalue()
    def release(self,tag,version='1.0.0',draft=False,prerelease=True,**signed_changes):
        base='https://github.com/example/sofatv/releases/download/'+tag+'/'
        raw,sig,blob=self.signed(self.package(version),version=version,url=base+'SofaTV-app.zip',**signed_changes)
        assets=[{'name':name,'state':'uploaded','browser_download_url':base+name} for name in ('sofatv-update.json','sofatv-update.sig')]
        return {'tag_name':tag,'draft':draft,'prerelease':prerelease,'assets':assets},{base+'sofatv-update.json':raw,base+'sofatv-update.sig':sig,base+'SofaTV-app.zip':blob}
    def feed(self,releases,files):
        self.updates.set_repo('example/sofatv');self.updates.set_channel('beta');self.calls=[]
        def fetch(address,limit):
            self.calls.append(address)
            value=json.dumps(releases).encode() if address.startswith('https://api.github.com/') else files[address]
            if len(value)>limit:raise UpdateError('Bounded test feed')
            return value
        self.updates.fetch=fetch
    def test_channel_defaults_to_stable_and_survives_repository_change(self):
        self.assertEqual(self.updates.channel(),'stable')
        self.updates.set_channel('beta');self.updates.set_repo('example/sofatv')
        self.assertEqual(self.updates.channel(),'beta')
        restarted=Updates(self.helper,self.storage);self.assertEqual(restarted.channel(),'beta')
        self.assertEqual(restarted.repo(),'example/sofatv')
        with self.assertRaises(UpdateError):restarted.set_channel('nightly')
    def test_beta_selects_highest_verified_numeric_manifest_not_tag_order(self):
        old,oldfiles=self.release('v0.8.0',version='0.8.0',prerelease=False)
        candidate,files=self.release('v1.0.0-rc.1')
        self.feed([old,candidate],dict(oldfiles,**files))
        result=self.updates.check_and_stage('0.3.0')
        self.assertEqual(result['version'],'1.0.0')
        self.assertTrue(result['url'].endswith('/v1.0.0-rc.1/SofaTV-app.zip'))
        self.assertFalse(any('/v0.8.0/SofaTV-app.zip' in call for call in self.calls))
        self.assertIsNone(self.updates.check_and_stage('1.0.0'))
    def test_leaving_beta_cancels_its_staged_install_until_stable_rechecks(self):
        release,files=self.release('v1.0.0-rc.1');self.feed([release],files)
        self.updates.check_and_stage('0.3.0');self.updates.request_install('0.3.0',True)
        self.updates.set_channel('stable')
        self.assertIsNone(self.updates.staged())
        self.assertFalse((self.updates.data/'install-request.json').exists())
        self.assertTrue((self.updates.data/'bundle-1.0.0.zip').exists())
        with self.assertRaises(UpdateError):self.updates.request_install('0.3.0',True)

    def test_drafts_are_excluded_even_when_manifest_would_be_signed(self):
        release,files=self.release('v1.0.0-rc.1',draft=True)
        self.feed([release],files)
        self.assertIsNone(self.updates.check_and_stage('0.3.0'))
        self.assertEqual(len(self.calls),1)
    def test_unsigned_or_tampered_beta_is_never_staged(self):
        release,files=self.release('v1.0.0-rc.1');address=release['assets'][0]['browser_download_url']
        files[address]+=b' '
        self.feed([release],files)
        with self.assertRaises(UpdateError):self.updates.check_and_stage('0.3.0')
        self.assertIsNone(self.updates.staged());self.assertFalse(any(call.endswith('SofaTV-app.zip') for call in self.calls))
    def test_wrong_repository_assets_and_signed_package_are_refused(self):
        release,files=self.release('v1.0.0-rc.1')
        release['assets'][0]['browser_download_url']='https://github.com/attacker/repo/releases/download/v1/sofatv-update.json'
        self.feed([release],files)
        with self.assertRaises(UpdateError):self.updates.check_and_stage('0.3.0')
        self.assertEqual(len(self.calls),1)
        release,files=self.release('v1.0.0-rc.1')
        raw,sig,blob=self.signed(self.package(),version='1.0.0',url='https://github.com/attacker/repo/releases/download/v1/SofaTV-app.zip')
        files[release['assets'][0]['browser_download_url']]=raw;files[release['assets'][1]['browser_download_url']]=sig
        self.feed([release],files)
        with self.assertRaises(UpdateError):self.updates.check_and_stage('0.3.0')
        self.assertIsNone(self.updates.staged())
    def test_signed_package_tamper_is_refused_and_valid_cache_does_not_skip_new_signature(self):
        release,files=self.release('v1.0.0-rc.1');package=next(name for name in files if name.endswith('.zip'))
        original=files[package];files[package]+=b'bad'
        self.feed([release],files)
        with self.assertRaises(UpdateError):self.updates.check_and_stage('0.3.0')
        files[package]=original;self.updates.check_and_stage('0.3.0')
        raw_address=release['assets'][0]['browser_download_url'];files[raw_address]+=b' '
        with self.assertRaises(UpdateError):self.updates.check_and_stage('0.3.0')
    def test_stable_channel_never_uses_prerelease_listing(self):
        release,files=self.release('v1.0.0-rc.1');self.feed([release],files)
        self.updates.set_channel('stable')
        def fetch(address,limit):
            self.calls.append(address)
            if '/latest/download/' not in address:raise AssertionError('Stable must use the existing Latest endpoint')
            if address.endswith('.json'):return files[release['assets'][0]['browser_download_url']]
            if address.endswith('.sig'):return files[release['assets'][1]['browser_download_url']]
            return self.package()
        self.updates.fetch=fetch
        self.updates.check_and_stage('1.0.0')
        self.assertEqual(len(self.calls),2)
    def test_release_asset_pinning_rejects_encoded_traversal_and_other_hosts(self):
        for address in ('https://github.com/example/sofatv/releases/download/v1/../../attacker/file.zip',
                        'https://github.com/example/sofatv/releases/download/v1/%2e%2e/file.zip',
                        'https://github.com.evil.example/example/sofatv/releases/download/v1/file.zip',
                        'https://github.com/example/sofatv/releases/download/v1/file.zip?secret=1'):
            self.assertFalse(repository_asset('example/sofatv',address))
        self.assertTrue(repository_asset('example/sofatv','https://github.com/example/sofatv/releases/download/v1.0.0-rc.1/file.zip'))

if __name__=='__main__':unittest.main()
