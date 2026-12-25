"""Coordinator maintenance gate is local, bounded and serialized with claims."""
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'addons/script.sofatv'))
from resources.lib.core import Store
from resources.lib.household import Household


class HouseholdMaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.store=Store(self.temp.name);self.now=[1000]
        self.household=Household(self.store,clock=lambda:self.now[0])
        with self.store.connect() as db:
            db.execute("UPDATE household_identity SET device=? WHERE id=1",('1'*32,))
        self.household.device_id='1'*32;self.remote='f'*32
        self.household.add_peer(self.remote,'http://127.0.0.1:8765','x'*40)
    def tearDown(self):self.temp.cleanup()
    def add_timer(self,start,stop,state='scheduled',device=None):
        with self.store.connect() as db:
            db.execute('INSERT OR REPLACE INTO household_schedule VALUES(?,?,?,?,?,?,?,?,?)',(device or self.remote,'timer','Programme','1',start,stop,state,'',self.now[0]))

    def test_unexpired_remote_provider_and_recording_claims_defer_coordinator_update(self):
        for kind in ('provider','recording'):
            self.assertTrue(self.household.claim(kind,'watch',owner=self.remote,seconds=30)['ok'])
            with patch.object(self.household,'_request',side_effect=AssertionError('The gate must not make network requests')):
                self.assertTrue(self.household.system_update_busy())
            self.household.release(kind,'watch',self.remote)
            self.assertFalse(self.household.system_update_busy())

    def test_local_and_expired_claims_are_ignored_without_cleanup_writes(self):
        self.household.claim('provider','local',owner=self.household.device_id)
        self.household.claim('recording','expired',owner=self.remote,seconds=5)
        self.now[0]+=6
        writer=sqlite3.connect(str(self.store.database));writer.execute('BEGIN IMMEDIATE')
        try:self.assertFalse(self.household.system_update_busy())
        finally:writer.rollback();writer.close()
        with self.store.connect() as db:self.assertEqual(db.execute('SELECT COUNT(*) FROM household_claims').fetchone()[0],2)

    def test_near_and_active_cached_remote_timers_defer_but_finished_far_and_local_do_not(self):
        self.add_timer(1600,1800);self.assertTrue(self.household.system_update_busy(600))
        self.add_timer(1601,1800);self.assertFalse(self.household.system_update_busy(600))
        for state in ('recording','interrupted','cancelling'):
            self.add_timer(900,1200,state);self.assertTrue(self.household.system_update_busy())
        self.add_timer(800,1000,'recording');self.assertFalse(self.household.system_update_busy())
        self.add_timer(900,1200,'complete');self.assertFalse(self.household.system_update_busy())
        with self.store.connect() as db:db.execute('DELETE FROM household_schedule')
        self.add_timer(900,1200,'recording',self.household.device_id);self.assertFalse(self.household.system_update_busy())

    def test_follower_does_not_claim_remote_coordinator_obligations(self):
        with self.store.connect() as db:db.execute('UPDATE household_peers SET device=?',('0'*32,))
        self.household.claim('recording','remote',owner='0'*32)
        self.add_timer(900,1200,'recording','0'*32)
        self.assertFalse(self.household.system_update_busy())

    def test_maintenance_denies_new_remote_claims_and_preserves_existing_renewals(self):
        self.assertTrue(self.household.claim('provider','existing',owner=self.remote,seconds=30)['ok'])
        self.store.set_meta('system_maintenance','preparing');self.now[0]+=1
        renewed=self.household.claim('provider','existing',owner=self.remote,seconds=60)
        self.assertTrue(renewed['ok']);self.assertEqual(renewed['expires'],1061)
        denied=self.household.claim('recording','new',owner=self.remote)
        self.assertFalse(denied['ok']);self.assertIn('maintenance',denied['reason'].lower())
        self.assertTrue(self.household.claim('recording','local',owner=self.household.device_id)['ok'])
        self.store.set_meta('system_maintenance','')
        self.assertTrue(self.household.claim('recording','new',owner=self.remote)['ok'])

    def test_expired_remote_claim_is_new_and_cannot_renew_during_maintenance(self):
        self.household.claim('recording','expired',owner=self.remote,seconds=5)
        self.now[0]+=6;self.store.set_meta('system_maintenance','installing')
        self.assertFalse(self.household.claim('recording','expired',owner=self.remote)['ok'])

    def test_claim_reads_maintenance_after_waiting_for_the_same_sqlite_write_lock(self):
        writer=sqlite3.connect(str(self.store.database));writer.execute('BEGIN IMMEDIATE')
        writer.execute("INSERT OR REPLACE INTO meta VALUES('system_maintenance','preparing')")
        started=threading.Event();result=[]
        def claim():
            started.set();result.append(self.household.claim('recording','racing',owner=self.remote))
        thread=threading.Thread(target=claim);thread.start();self.assertTrue(started.wait(1));time.sleep(.02)
        writer.commit();writer.close();thread.join(2)
        self.assertFalse(thread.is_alive());self.assertEqual(len(result),1);self.assertFalse(result[0]['ok'])
        with self.store.connect() as db:self.assertIsNone(db.execute("SELECT 1 FROM household_claims WHERE key='recording:racing'").fetchone())

if __name__=='__main__':unittest.main()
