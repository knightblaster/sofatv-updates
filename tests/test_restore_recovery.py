import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'addons/script.sofatv'))
from resources.lib.core import Store,atomic_json
from resources.lib.experience import Experience
from resources.lib.maintenance import Maintenance,MaintenanceError

PASSWORD='synthetic-provider-password-never-in-journal'
TOKEN='synthetic-pcloud-token-never-in-journal'

class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.store=Store(self.root/'profile')
        self.store.save_config({'server':'https://provider.example','username':'demo','password':PASSWORD})
        self.store.replace_catalog([('1','TV')],[('1','Channel','1','channel',1)])
        self.ex=Experience(self.store);self.ex.set_channel('1',name='Backup channel')
        atomic_json(self.store.directory/'experience.json',{'large_text':True})
        atomic_json(self.store.directory/'update-options.json',{'auto_install':False,'maintenance':{'start':2,'end':5}})
        self.maintenance=Maintenance(self.store);self.backup=self.maintenance.backup(self.root/'settings.zip')
        self.ex.set_channel('1',name='Original channel')
        self.before={
            'experience.json':b'{ "large_text": false, "high_contrast": true }\n',
            'update-options.json':b'{ "auto_install": true, "maintenance": {"start":23,"end":3} }\n'}
        for name,raw in self.before.items():(self.store.directory/name).write_bytes(raw)
        atomic_json(self.store.directory/'pcloud.json',{'token':TOKEN,'host':'api.pcloud.com'})
        self.video=self.root/'video.ts';self.video.write_bytes(b'untouched-recording')
        self.provider_before=self.store.config_file.read_bytes();self.pcloud_before=(self.store.directory/'pcloud.json').read_bytes()
    def tearDown(self):self.temp.cleanup()
    def assert_original(self):
        self.assertEqual(self.ex.channel('1')['name'],'Original channel')
        for name,raw in self.before.items():self.assertEqual((self.store.directory/name).read_bytes(),raw)
        self.assertEqual(self.store.config_file.read_bytes(),self.provider_before)
        self.assertEqual((self.store.directory/'pcloud.json').read_bytes(),self.pcloud_before)
        self.assertEqual(self.video.read_bytes(),b'untouched-recording')
    def test_second_preference_write_failure_rolls_back_database_and_exact_old_bytes(self):
        original=self.maintenance._write_preference;calls=[]
        def fail_once(name,raw):
            calls.append(name)
            if len(calls)==2:raise OSError('Synthetic write failure '+TOKEN)
            return original(name,raw)
        with patch.object(self.maintenance,'_write_preference',side_effect=fail_once):
            with self.assertRaises(MaintenanceError) as error:self.maintenance.restore(self.backup)
        self.assertNotIn(TOKEN,str(error.exception));self.assertNotIn(PASSWORD,str(error.exception))
        self.assert_original();self.assertFalse(self.maintenance.journal.exists())
    def test_power_cut_after_database_commit_recovers_before_consumers_start(self):
        def power_cut(name,raw):raise SystemExit('Simulated process loss after committed database')
        with patch.object(self.maintenance,'_write_preference',side_effect=power_cut):
            with self.assertRaises(SystemExit):self.maintenance.restore(self.backup)
        self.assertEqual(self.ex.channel('1')['name'],'Backup channel')
        self.assertTrue(self.maintenance.journal.is_file());self.assertEqual(self.maintenance.journal.stat().st_mode&0o777,0o600)
        raw=self.maintenance.journal.read_bytes();self.assertNotIn(PASSWORD.encode(),raw);self.assertNotIn(TOKEN.encode(),raw)
        recovered=Maintenance(Store(self.store.directory));self.assertEqual(recovered.recover(),{'recovered':True})
        self.assert_original();self.assertEqual(recovered.recover(),{'recovered':False})
    def test_missing_original_preference_is_restored_as_missing(self):
        old=self.store.directory/'update-options.json';old.unlink();self.before.pop('update-options.json')
        original=self.maintenance._write_preference;calls=[]
        def lose_after_first(name,raw):
            calls.append(name);original(name,raw)
            if len(calls)==2:raise SystemExit('Power cut after both preference writes')
        with patch.object(self.maintenance,'_write_preference',side_effect=lose_after_first):
            with self.assertRaises(SystemExit):self.maintenance.restore(self.backup)
        self.assertTrue(old.exists());self.maintenance.recover();self.assertFalse(old.exists());self.assert_original()
    def test_success_removes_journal_and_keeps_logins_and_video(self):
        result=self.maintenance.restore(self.backup)
        self.assertEqual(self.ex.channel('1')['name'],'Backup channel')
        self.assertTrue(json.loads((self.store.directory/'experience.json').read_text())['large_text'])
        self.assertFalse(result['logins_restored']);self.assertFalse(result['recording_files_changed'])
        self.assertFalse(self.maintenance.journal.exists())
        self.assertEqual(self.store.config_file.read_bytes(),self.provider_before)
        self.assertEqual((self.store.directory/'pcloud.json').read_bytes(),self.pcloud_before)
        self.assertEqual(self.video.read_bytes(),b'untouched-recording')
    def test_wrong_account_backup_and_recovery_journal_fail_closed(self):
        with patch.object(self.maintenance,'_write_preference',side_effect=SystemExit('Power cut')):
            with self.assertRaises(SystemExit):self.maintenance.restore(self.backup)
        journal_before=self.maintenance.journal.read_bytes()
        self.store.save_config({'server':'https://provider.example','username':'other','password':'other'})
        pref_before={name:(self.store.directory/name).read_bytes() for name in self.before}
        with self.assertRaises(MaintenanceError):self.maintenance.recover()
        self.assertEqual(self.maintenance.journal.read_bytes(),journal_before)
        for name,raw in pref_before.items():self.assertEqual((self.store.directory/name).read_bytes(),raw)
        with self.assertRaises(MaintenanceError):self.maintenance.restore(self.backup)
        self.assertEqual(self.store.config()['username'],'other')
    def test_malformed_journal_is_kept_and_cannot_touch_arbitrary_preferences(self):
        for value in ([],{'format':1,'kind':'sofatv-settings-restore','account':'wrong','tables':{},'preferences':{}},
                      {'format':1,'kind':'sofatv-settings-restore','account':json.loads(zipfile.ZipFile(self.backup).read('settings.json'))['account'],
                       'tables':{},'preferences':{'provider.json':None}}):
            self.maintenance._atomic_bytes(self.maintenance.journal,json.dumps(value).encode())
            before=self.maintenance.journal.read_bytes()
            with self.assertRaises(MaintenanceError):self.maintenance.recover()
            self.assertEqual(self.maintenance.journal.read_bytes(),before);self.assert_original()
            self.maintenance.journal.unlink()
    def test_non_dict_or_invalid_rows_in_backup_have_safe_errors_and_no_journal(self):
        for value in (None,[],42,{'format':1,'account':'wrong','tables':{},'preferences':{}}):
            with zipfile.ZipFile(self.backup,'w') as archive:archive.writestr('settings.json',json.dumps(value))
            with self.assertRaises(MaintenanceError):self.maintenance.restore(self.backup)
            self.assertFalse(self.maintenance.journal.exists());self.assert_original()
    def test_recovery_failure_preserves_journal_for_retry(self):
        original=self.maintenance._write_preference
        with patch.object(self.maintenance,'_write_preference',side_effect=OSError('Persistent filesystem failure '+TOKEN)):
            with self.assertRaises(MaintenanceError) as error:self.maintenance.restore(self.backup)
        self.assertNotIn(TOKEN,str(error.exception));self.assertTrue(self.maintenance.journal.exists())
        self.maintenance.recover();self.assert_original();self.assertFalse(self.maintenance.journal.exists())
    def test_account_scoped_table_cannot_omit_account_column(self):
        with zipfile.ZipFile(self.backup) as archive:value=json.loads(archive.read('settings.json'))
        data=value['tables']['channel_options'];data['columns'].remove('account')
        for row in data['rows']:row.pop('account')
        with self.store.connect() as db:
            db.execute('INSERT INTO channel_options(account,id,name) VALUES(?,?,?)',('other-account','1','Other subscription'))
        with zipfile.ZipFile(self.backup,'w') as archive:archive.writestr('settings.json',json.dumps(value))
        with self.assertRaises(MaintenanceError):self.maintenance.restore(self.backup)
        self.assert_original();self.assertFalse(self.maintenance.journal.exists())
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT name FROM channel_options WHERE account=?',('other-account',)).fetchone()[0],'Other subscription')
    def test_primary_key_collision_cannot_replace_another_accounts_rule(self):
        with zipfile.ZipFile(self.backup) as archive:value=json.loads(archive.read('settings.json'))
        with self.store.connect() as db:
            db.execute('CREATE TABLE recording_rules(id TEXT PRIMARY KEY,account TEXT,title TEXT)')
            db.execute('INSERT INTO recording_rules VALUES(?,?,?)',('collision','other-account','Keep other rule'))
        value['tables']['recording_rules']={'columns':['id','account','title'],
            'rows':[{'id':'collision','account':value['account'],'title':'Incoming rule'}]}
        with zipfile.ZipFile(self.backup,'w') as archive:archive.writestr('settings.json',json.dumps(value))
        with self.assertRaises(MaintenanceError):self.maintenance.restore(self.backup)
        self.assert_original();self.assertFalse(self.maintenance.journal.exists())
        with self.store.connect() as db:
            self.assertEqual(tuple(db.execute('SELECT account,title FROM recording_rules').fetchone()),('other-account','Keep other rule'))

if __name__=='__main__':unittest.main()
