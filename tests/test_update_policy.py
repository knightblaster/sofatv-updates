from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'addons/script.sofatv'))
from resources.lib.core import Store
from resources.lib.ota import UpdateError
from resources.lib.update_policy import UpdatePolicy
import test_ota as ota_fixtures
from resources.lib.ota import read_json


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.store=Store(self.temp.name)
        self.now=1000
        self.policy=UpdatePolicy(self.store,'0.2.0',clock=lambda:self.now,uniform=lambda low,high:high)

    def tearDown(self):
        self.temp.cleanup()

    def test_startup_poll_jitter_and_manual_check(self):
        self.assertTrue(self.policy.due())
        self.policy.checked()
        self.assertEqual(self.policy.next_check,1960)
        self.assertFalse(self.policy.due())
        self.assertTrue(self.policy.due(requested=True))
        self.now=1960
        self.assertTrue(self.policy.due())

    def test_recording_deferral_does_not_advance_deadline(self):
        self.assertFalse(self.policy.due(requested=True,blocked=True))
        self.assertEqual(self.policy.next_check,0)
        self.assertTrue(self.policy.due())

    def test_offline_backoff_is_bounded_and_success_resets(self):
        for expected in (120,240,480,900,900):
            self.policy.checked(False)
            self.assertEqual(self.policy.next_check-self.now,expected)
            self.now=self.policy.next_check
        self.policy.checked(True)
        self.assertEqual(self.policy.failures,0)
        self.assertEqual(self.policy.next_check-self.now,960)

    def test_notice_persists_across_restart_and_changes_for_new_release(self):
        self.assertFalse(self.policy.notify_once('0.2.0'))
        self.assertTrue(self.policy.notify_once('0.3.0'))
        restarted=UpdatePolicy(Store(self.temp.name),'0.2.0')
        self.assertFalse(restarted.notify_once('0.3.0'))
        self.assertTrue(restarted.notify_once('0.3.1'))

    def test_auto_install_requires_opt_in_new_release_and_current_safety_gate(self):
        stage={'version':'0.3.0'}
        self.assertFalse(self.policy.should_auto_install(stage,True))
        self.policy.set_auto_install(True)
        self.assertTrue(self.policy.should_auto_install(stage,True))
        self.assertFalse(self.policy.should_auto_install(stage,False))
        self.assertFalse(self.policy.should_auto_install({'version':'0.2.0'},True))
        self.assertFalse(self.policy.should_auto_install({'version':'bad'},True))
        self.assertFalse(self.policy.should_auto_install(None,True))
        self.policy.set_auto_install(False)
        self.assertFalse(self.policy.should_auto_install(stage,True))

    def test_corrupt_or_non_boolean_auto_install_never_enables_it(self):
        for value in ('null','[]','{"auto_install":"false"}','broken'):
            self.policy.settings.write_text(value)
            self.assertFalse(self.policy.auto_install_enabled())
        with self.assertRaises(ValueError):self.policy.set_auto_install('false')

    def test_rolled_back_version_stays_blocked_after_policy_restart_but_newer_release_allowed(self):
        self.policy.set_auto_install(True)
        journal={'version':'0.3.0','phase':'rolled-back'}
        restarted=UpdatePolicy(Store(self.temp.name),'0.2.0')
        self.assertFalse(restarted.should_auto_install({'version':'0.3.0'},True,journal))
        self.assertTrue(restarted.should_auto_install({'version':'0.3.1'},True,journal))

    def test_unfinished_activation_blocks_any_automatic_release(self):
        self.policy.set_auto_install(True)
        for phase in ('activating','awaiting-health'):
            journal={'version':'0.3.0','phase':phase}
            self.assertFalse(self.policy.should_auto_install({'version':'0.3.0'},True,journal))
            self.assertFalse(self.policy.should_auto_install({'version':'0.3.1'},True,journal))
        self.assertFalse(self.policy.should_auto_install({'version':'0.3.0'},True,[]))


class CacheTests(unittest.TestCase):
    # Reuse the real Ed25519 fixtures without inheriting/rerunning their tests.
    setUp=ota_fixtures.UpdateTests.setUp
    tearDown=ota_fixtures.UpdateTests.tearDown
    package=ota_fixtures.UpdateTests.package
    signed=ota_fixtures.UpdateTests.signed

    def feed(self, raw, sig, blob):
        self.updates.set_repo('example/sofatv')
        calls=[]
        def fetch(address,limit):
            calls.append(address)
            if address.endswith('sofatv-update.json'):return raw
            if address.endswith('sofatv-update.sig'):return sig
            return blob
        self.updates.fetch=fetch
        return calls

    def test_repeated_poll_verifies_feed_and_reuses_verified_local_package(self):
        raw,sig,blob=self.signed();calls=self.feed(raw,sig,blob)
        self.updates.check_and_stage('0.2.0')
        self.assertEqual(len(calls),3)
        calls.clear()
        self.assertEqual(self.updates.check_and_stage('0.2.0')['version'],'0.3.0')
        self.assertEqual(len(calls),2)
        self.assertTrue(all('/latest/download/' in call for call in calls))

    def test_tampered_local_package_is_downloaded_and_checked_again(self):
        raw,sig,blob=self.signed();calls=self.feed(raw,sig,blob)
        self.updates.check_and_stage('0.2.0')
        package=self.updates.data/'bundle-0.3.0.zip'
        package.write_bytes(b'x'*len(blob))
        calls.clear();self.updates.check_and_stage('0.2.0')
        self.assertEqual(len(calls),3)
        self.assertEqual(package.read_bytes(),blob)

    def test_bad_feed_signature_cannot_reuse_a_previously_staged_package(self):
        raw,sig,blob=self.signed();self.feed(raw,sig,blob)
        self.updates.check_and_stage('0.2.0')
        calls=self.feed(raw+b' ',sig,blob)
        with self.assertRaises(UpdateError):self.updates.check_and_stage('0.2.0')
        self.assertEqual(len(calls),2)

    def test_reuse_refreshes_signed_metadata_for_unchanged_package(self):
        raw,sig,blob=self.signed();self.feed(raw,sig,blob)
        self.updates.check_and_stage('0.2.0')
        raw2,sig2,_=self.signed(blob,url='https://github.com/example/sofatv/releases/download/v0.3.0/renamed.zip')
        calls=self.feed(raw2,sig2,blob)
        self.updates.check_and_stage('0.2.0')
        self.assertEqual(len(calls),2)
        self.assertEqual((self.updates.data/'manifest.json').read_bytes(),raw2)
        self.assertEqual((self.updates.data/'manifest.sig').read_bytes(),sig2)

    def test_failed_health_rollback_blocks_automatic_loop_but_keeps_manual_retry(self):
        self.updates.stage(*self.signed(),'0.2.0')
        self.updates.request_install('0.2.0',True)
        self.assertEqual(self.updates.preflight(),'activated')
        self.assertFalse(self.updates.health_check(0))
        self.assertEqual(self.updates.preflight(),'rolled-back')
        store=Store(self.storage/'.kodi/userdata/addon_data/script.sofatv')
        policy=UpdatePolicy(store,'0.2.0');policy.set_auto_install(True)
        journal=read_json(self.updates.data/'activation.json',{})
        self.assertFalse(policy.should_auto_install(self.updates.staged(),True,journal))
        self.updates.request_install('0.2.0',True)
        self.assertTrue((self.updates.data/'install-request.json').is_file())

    def test_manual_rollback_is_not_undone_by_automatic_install(self):
        self.updates.stage(*self.signed(),'0.2.0')
        self.updates.request_install('0.2.0',True)
        self.updates.preflight()
        self.updates.mark_healthy('0.3.0');self.assertTrue(self.updates.health_check(1))
        self.updates.request_rollback(True)
        self.assertEqual(self.updates.preflight(),'rolled-back')
        store=Store(self.storage/'.kodi/userdata/addon_data/script.sofatv')
        policy=UpdatePolicy(store,'0.2.0');policy.set_auto_install(True)
        journal=read_json(self.updates.data/'activation.json',{})
        self.assertFalse(policy.should_auto_install(self.updates.staged(),True,journal))
        self.assertTrue(policy.should_auto_install({'version':'0.3.1'},True,journal))


if __name__=='__main__':unittest.main()
