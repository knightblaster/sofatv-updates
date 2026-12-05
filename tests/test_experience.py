import json,os,sys,tempfile,time,unittest,zipfile
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'addons/script.sofatv'))
from resources.lib.core import Store,import_epg
from resources.lib.experience import Experience
from resources.lib.maintenance import Maintenance,MaintenanceError

class ExperienceTests(unittest.TestCase):
 def setUp(self):
  self.temp=tempfile.TemporaryDirectory();self.store=Store(self.temp.name)
  self.store.save_config({'server':'https://example.test','username':'alice','password':'private-password'})
  self.store.replace_catalog([('1','News'),('2','Sport')],[('1','News','1','news',1),('2','Football','2','sports',2)])
  self.ex=Experience(self.store)
 def tearDown(self):self.temp.cleanup()
 def test_channel_settings_survive_catalogue_refresh_and_are_account_scoped(self):
  self.ex.set_channel('2',name='My match',number=10,position=0,epg_id='new-epg')
  self.assertEqual(self.ex.channels()[0]['name'],'My match')
  self.assertEqual(self.ex.channel('2')['epg_id'],'new-epg')
  self.ex.set_group('1',True);self.assertEqual(len(self.ex.channels()),1)
  self.store.save_config({'server':'https://example.test','username':'other','password':'other'})
  self.store.replace_catalog([('2','Sport')],[('2','Football','2','sports',2)])
  self.assertEqual(self.ex.channels()[0]['name'],'Football')
 def test_hidden_favourites_recent_and_search(self):
  self.store.toggle_favourite('2');self.ex.remember('2')
  self.assertEqual(self.ex.recent()[0]['id'],'2')
  self.assertEqual(self.ex.channels(favourite=True)[0]['id'],'2')
  self.ex.set_channel('2',hidden=True);self.assertEqual(self.ex.recent(),[])
  self.assertEqual(self.ex.search('News')['channels'][0]['id'],'1')
  self.assertEqual(self.ex.search('%')['channels'],[])
 def test_pin_is_hashed_and_rate_limited(self):
  self.ex.set_pin('1234');self.assertTrue(self.ex.check_pin('1234'))
  raw=(self.store.directory/'parental-pin.json').read_text();self.assertNotIn('1234',raw)
  for _ in range(5):self.assertFalse(self.ex.check_pin('0000'))
  self.assertFalse(self.ex.check_pin('1234'))
 def test_backup_restore_excludes_credentials_and_rejects_foreign_or_injected_tables(self):
  self.ex.set_channel('2',name='Saved');self.store.toggle_favourite('2')
  backup=Maintenance(self.store).backup(Path(self.temp.name)/'settings.zip')
  with zipfile.ZipFile(backup) as z:
   raw=z.read('settings.json');value=json.loads(raw)
  self.assertNotIn(b'private-password',raw)
  self.ex.set_channel('2',name='Changed');Maintenance(self.store).restore(backup)
  self.assertEqual(self.ex.channel('2')['name'],'Saved')
  value['tables']['provider.json']={'columns':['password'],'rows':[]}
  with zipfile.ZipFile(backup,'w') as z:z.writestr('settings.json',json.dumps(value))
  with self.assertRaises(MaintenanceError):Maintenance(self.store).restore(backup)
  self.assertEqual(self.store.config()['password'],'private-password')
 def test_diagnostics_are_credential_free(self):
  p=Maintenance(self.store).diagnostics(self.temp.name)
  raw=p.read_text();self.assertNotIn('private-password',raw);self.assertNotIn('example.test',raw)
 def test_metadata_migration_does_not_change_legacy_programme_shape(self):
  now=int(time.time());from datetime import datetime,timezone
  stamp=lambda n:datetime.fromtimestamp(n,timezone.utc).strftime('%Y%m%d%H%M%S +0000')
  xml=('<tv><programme channel="news" start="'+stamp(now-60)+'" stop="'+stamp(now+3600)+'"><title>Show</title><episode-num system="xmltv_ns">1.2.</episode-num><new/><category>Sports</category></programme></tv>').encode()
  import_epg(self.store,xml);row=self.store.programmes('news')[0]
  self.assertEqual(row['is_new'],1);self.assertEqual(row['episode_id'],'xmltv_ns:1.2.')
  with self.store.connect() as db:self.assertEqual(len(db.execute('pragma table_info(programmes)').fetchall()),5)
