"""Profile-aware settings backups preserve account and recovery boundaries."""
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'addons/script.sofatv'))
from resources.lib.core import Store,atomic_json
from resources.lib.experience import Experience
from resources.lib.profiles import Profiles,account_key
from resources.lib.recording import Timers
from resources.lib.library import Library
from resources.lib.companion import Companion
from resources.lib.pairing import PairingGate
from resources.lib.maintenance import Maintenance,MaintenanceError,PROFILE_TABLES


class ProfileBackupTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.root=Path(self.temp.name)
        self.store=Store(self.root/'profile');self.config={'server':'https://provider.example','username':'viewer','password':'SYNTHETIC_PROVIDER_PRIVATE'}
        self.store.save_config(self.config);self.store.replace_catalog([('1','TV')],[('1','Channel','1','epg',1)])
        self.ex=Experience(self.store);self.profiles=Profiles(self.store);self.other=self.profiles.create('Other viewer')
        self.timers=Timers(self.store);drive=self.root/'drive';drive.mkdir();self.timers.set_folder(drive)
        self.library=Library(self.store,self.timers)
        now=int(time.time());self.recording=self.timers.schedule(self.store.channel('1'),'Saved programme',now+100,now+200,self.config,before=0,after=0)
        self.ex.toggle_favourite('1');self.ex.set_channel('1',name='Default name');self.ex.set_prefs(large_text=True)
        self.ex.set_collection('Default collection',['1']);self.ex.set_watchlist('channel','1','Default saved')
        self.library.set_progress(self.recording,20,100,part=1)
        self.profiles.activate(self.other['id']);self.ex.set_channel('1',name='Personal name');self.ex.set_prefs(high_contrast=True)
        self.ex.toggle_favourite('1');self.ex.set_collection('Personal collection',['1']);self.ex.set_watchlist('channel','1','Personal saved')
        self.library.set_progress(self.recording,60,100,part=3)
        self.profiles.activate('default')
        atomic_json(self.store.directory/'experience.json',{'large_text':True})
        atomic_json(self.store.directory/'pcloud.json',{'token':'SYNTHETIC_PCLOUD_PRIVATE'})
        companion=Companion(self.store,PairingGate());companion.sessions.issue('default')
        with self.store.connect() as db:
            db.execute('INSERT INTO household_peers VALUES(?,?,?,?)',('a'*32,'http://192.168.1.7:8765','SYNTHETIC_PEER_PRIVATE',now))
        self.maintenance=Maintenance(self.store);self.path=self.root/'settings.zip'

    def read(self):
        with zipfile.ZipFile(self.path) as archive:return json.loads(archive.read('settings.json'))

    def write(self,value):
        with zipfile.ZipFile(self.path,'w') as archive:archive.writestr('settings.json',json.dumps(value))

    def test_backup_from_any_viewer_uses_base_identity_and_includes_both_profile_namespaces(self):
        self.profiles.activate(self.other['id']);self.maintenance.backup(self.path);value=self.read();raw=json.dumps(value)
        who=account_key(self.store);self.assertEqual(value['account'],who);self.assertNotEqual(value['account'],self.ex.scope())
        tables=value['tables'];self.assertEqual(len(tables['household_profiles']['rows']),2)
        for table in ('profile_preferences','profile_watchlist','media_progress','recording_profile_state','channel_options'):
            self.assertEqual({row['account'] for row in tables[table]['rows']},{who,who+':'+self.other['id']})
        for forbidden in ('companion_sessions','household_peers','provider_items','cloud_library_summary'):
            self.assertNotIn(forbidden,tables)
        for secret in ('SYNTHETIC_PROVIDER_PRIVATE','SYNTHETIC_PCLOUD_PRIVATE','SYNTHETIC_PEER_PRIVATE','parental-pin'):
            self.assertNotIn(secret,raw)

    def test_roundtrip_restores_personal_layout_favourites_collections_saved_items_and_recording_progress(self):
        self.maintenance.backup(self.path)
        self.ex.set_channel('1',name='Changed default');self.ex.set_prefs(large_text=False)
        self.profiles.activate(self.other['id']);self.ex.set_channel('1',name='Changed personal');self.ex.set_prefs(high_contrast=False)
        self.ex.toggle_favourite('1');self.library.set_progress(self.recording,3,100,part=0)
        self.maintenance.restore(self.path)
        self.assertEqual(self.ex.channel('1')['name'],'Personal name');self.assertTrue(self.ex.prefs()['high_contrast'])
        self.assertEqual(self.ex.channels(favourite=True)[0]['id'],'1');self.assertEqual(self.ex.collections()[0]['name'],'Personal collection')
        self.assertEqual(self.ex.watchlist()[0]['title'],'Personal saved');self.assertEqual(self.library.progress(self.recording)['position'],60)
        self.assertEqual(self.library.progress(self.recording)['part'],3)
        self.profiles.activate('default');self.assertEqual(self.ex.channel('1')['name'],'Default name')
        self.assertTrue(self.ex.prefs()['large_text']);self.assertEqual(self.library.progress(self.recording)['position'],20)

    def test_other_provider_rows_are_excluded_and_preserved_during_restore(self):
        who='f'*64;scope=who+':'+self.other['id']
        foreign=dict(self.config,username='foreign')
        now=int(time.time());ident=self.timers.schedule(self.store.channel('1'),'Other provider recording',now+300,now+400,foreign,before=0,after=0)
        with self.store.connect() as db:
            db.execute('INSERT INTO profile_preferences VALUES(?,?)',(scope,json.dumps({'large_text':True})))
            db.execute('INSERT INTO recording_library(id,position,total) VALUES(?,?,?)',(ident,77,100))
        self.maintenance.backup(self.path);value=self.read()
        self.assertNotIn(scope,json.dumps(value));self.assertNotIn(ident,json.dumps(value))
        self.maintenance.restore(self.path)
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT position FROM recording_library WHERE id=?',(ident,)).fetchone()[0],77)
            self.assertTrue(db.execute('SELECT 1 FROM profile_preferences WHERE account=?',(scope,)).fetchone())

    def test_forged_account_prefix_or_unknown_profile_scope_is_rejected_before_journal(self):
        self.maintenance.backup(self.path);original=self.read();who=original['account']
        for namespace in ('f'*64,who+'-prefix:'+self.other['id'],who+':unknown-profile',who+':default',who+':../unsafe'):
            with self.subTest(namespace=namespace):
                value=json.loads(json.dumps(original));value['tables']['media_progress']['rows'][0]['account']=namespace;self.write(value)
                with self.assertRaises(MaintenanceError):self.maintenance.restore(self.path)
                self.assertFalse(self.maintenance.journal.exists());self.assertEqual(self.ex.channel('1')['name'],'Default name')

    def test_restricted_profiles_require_local_pin_and_restricted_viewer_cannot_restore_to_escape(self):
        self.ex.set_pin('1234');child=self.profiles.create('Child',{'blocked_channels':['1']},pin='1234')
        self.maintenance.backup(self.path);pin_before=(self.store.directory/'parental-pin.json').read_bytes()
        self.profiles.activate(child['id'],pin='1234')
        with self.assertRaisesRegex(MaintenanceError,'administrator'):self.maintenance.restore(self.path)
        self.assertFalse(self.maintenance.journal.exists());self.assertIsNone(self.ex.channel('1'))
        self.profiles.activate('default',pin='1234');(self.store.directory/'parental-pin.json').unlink()
        with self.assertRaisesRegex(MaintenanceError,'Set a household PIN'):self.maintenance.restore(self.path)
        self.assertFalse(self.maintenance.journal.exists());self.assertFalse((self.store.directory/'parental-pin.json').exists())
        self.ex.set_pin('4321');new_pin=(self.store.directory/'parental-pin.json').read_bytes();self.maintenance.restore(self.path)
        self.assertEqual((self.store.directory/'parental-pin.json').read_bytes(),new_pin);self.assertNotEqual(new_pin,pin_before)

    def test_power_cut_restores_all_old_profiles_and_scopes_after_incoming_profile_set_was_applied(self):
        self.maintenance.backup(self.path)
        current_only=self.profiles.create('Current only');self.profiles.activate(current_only['id'])
        self.ex.set_prefs(large_text=True,high_contrast=True);self.ex.set_watchlist('channel','1','Current only saved')
        self.profiles.activate('default');self.ex.set_channel('1',name='Before interrupted restore')
        with patch.object(self.maintenance,'_write_preference',side_effect=SystemExit('Synthetic power cut')):
            with self.assertRaises(SystemExit):self.maintenance.restore(self.path)
        self.assertNotIn(current_only['id'],{row['id'] for row in self.profiles.list()})
        self.assertTrue(self.maintenance.journal.exists());self.maintenance.recover()
        self.assertIn(current_only['id'],{row['id'] for row in self.profiles.list()})
        self.assertEqual(self.ex.channel('1')['name'],'Before interrupted restore')
        self.profiles.activate(current_only['id']);self.assertTrue(self.ex.prefs()['high_contrast'])
        self.assertEqual(self.ex.watchlist()[0]['title'],'Current only saved');self.assertFalse(self.maintenance.journal.exists())

    def test_legacy_default_only_backup_does_not_erase_new_profile_settings(self):
        self.maintenance.backup(self.path);value=self.read();who=value['account']
        original_tables={'favourites','channel_options','media_progress','group_options','recent_channels','recording_library'}
        value['tables']={key:table for key,table in value['tables'].items() if key in original_tables}
        for table in value['tables'].values():
            if 'account' in table['columns']:table['rows']=[row for row in table['rows'] if row['account']==who]
        self.write(value);self.profiles.activate(self.other['id']);self.ex.set_channel('1',name='Keep personal setting')
        self.maintenance.restore(self.path)
        self.assertEqual(self.ex.channel('1')['name'],'Keep personal setting');self.assertTrue(self.ex.prefs()['high_contrast'])

    def test_missing_active_profile_uses_restricted_default_for_restore_authorization(self):
        self.maintenance.backup(self.path);self.ex.set_pin('1234')
        self.profiles.update('default',restrictions={'blocked_channels':['1']},pin='1234')
        self.store.set_meta('active_profile','missing-profile')
        with self.assertRaisesRegex(MaintenanceError,'administrator'):self.maintenance.restore(self.path)
        self.assertFalse(self.maintenance.journal.exists())

    def test_injected_secret_table_or_preference_field_never_reaches_database(self):
        self.maintenance.backup(self.path);original=self.read()
        for table in ('companion_sessions','household_peers','provider_items'):
            value=json.loads(json.dumps(original));value['tables'][table]={'columns':['token'],'rows':[]};self.write(value)
            with self.assertRaises(MaintenanceError):self.maintenance.restore(self.path)
            self.assertFalse(self.maintenance.journal.exists())
        value=json.loads(json.dumps(original));row=value['tables']['profile_preferences']['rows'][0]
        row['data']=json.dumps({'provider_password':'Injected secret field'});self.write(value)
        with self.assertRaises(MaintenanceError):self.maintenance.restore(self.path)
        self.assertFalse(self.maintenance.journal.exists())

    def test_oversize_settings_fail_before_replacing_a_previous_valid_backup(self):
        self.maintenance.backup(self.path);previous=self.path.read_bytes()
        with patch('resources.lib.maintenance.LIMIT',128):
            with self.assertRaisesRegex(MaintenanceError,'too large'):self.maintenance.backup(self.path)
        self.assertEqual(self.path.read_bytes(),previous);self.assertEqual(list(self.root.glob('.backup-*')),[])


if __name__=='__main__':unittest.main()
