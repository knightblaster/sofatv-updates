"""Bound search work by SQLite VM steps, independent of workstation speed."""
import contextlib
from pathlib import Path
import sys,tempfile,time,unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'addons/script.sofatv'))
from resources.lib.core import Store
from resources.lib.experience import Experience

class SearchScaleTests(unittest.TestCase):
 def test_mapped_channel_join_does_not_scan_whole_guide_for_every_channel(self):
  with tempfile.TemporaryDirectory() as folder:
   store=Store(folder);store.save_config({'server':'https://example.test','username':'qa','password':'qa','format':'ts'})
   store.replace_catalog([('1','News')],[(str(n),'Channel '+str(n),'1','epg'+str(n),n) for n in range(300)])
   experience=Experience(store);now=int(time.time())
   with store.connect() as db:
    db.executemany('INSERT INTO programmes VALUES(?,?,?,?,?)',(('epg'+str(n),now+j*600,now+(j+1)*600,'Coastal Stories' if j%2 else 'News','A synthetic guide event') for n in range(300) for j in range(10)))
   original=store.connect;steps=[0]
   @contextlib.contextmanager
   def guarded():
    with original() as db:
     def progress():
      steps[0]+=1000
      return int(steps[0]>2_000_000)
     db.set_progress_handler(progress,1000)
     yield db
   store.connect=guarded
   result=experience.search('Coastal',limit=120)
   self.assertEqual(len(result['programmes']),120)
   self.assertLess(steps[0],2_000_000)
 def test_search_preserves_explicit_epg_mapping_and_hidden_channel_rules(self):
  with tempfile.TemporaryDirectory() as folder:
   store=Store(folder);store.save_config({'server':'https://example.test','username':'qa','password':'qa','format':'ts'})
   store.replace_catalog([('1','News')],[('1','Mapped','1','wrong',1),('2','Hidden','1','right',2)])
   experience=Experience(store);experience.set_channel('1',epg_id='right');experience.set_channel('2',hidden=True)
   now=int(time.time())
   with store.connect() as db:db.execute('INSERT INTO programmes VALUES(?,?,?,?,?)',('right',now,now+300,'Coastal Stories',''))
   rows=experience.search('Coastal')['programmes']
   self.assertEqual([r['channel_id'] for r in rows],['1'])
if __name__=='__main__':unittest.main()
