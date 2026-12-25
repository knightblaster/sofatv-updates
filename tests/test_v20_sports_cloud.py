"""Sports guide changes and cloud libraries larger than the legacy cap."""
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'addons/script.sofatv'))
from resources.lib.core import Store
from resources.lib.recording import Timers
from resources.lib.dvr import Rules
from resources.lib.cloud import Cloud, identity
from resources.lib.cloud_library import CloudLibrary

CONFIG={'server':'https://provider.example','username':'synthetic','password':'synthetic','format':'ts'}


class SportsTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name);self.store=Store(self.root/'profile')
        self.store.save_config(CONFIG);self.store.replace_catalog([('1','Sport')],[('1','Sports','1','sport',1)])
        self.timers=Timers(self.store);drive=self.root/'drive';drive.mkdir();self.timers.set_folder(drive)
        self.rules=Rules(self.store,self.timers);self.now=int(time.time())

    def tearDown(self):self.temp.cleanup()

    def event(self,title,start=1000,stop=2000,episode=''):
        with self.store.connect() as db:
            db.execute('DELETE FROM programmes');db.execute('DELETE FROM programme_metadata')
            db.execute('INSERT INTO programmes VALUES(?,?,?,?,?)',('sport',self.now+start,self.now+stop,title,'Live sports'))
            db.execute('INSERT INTO programme_metadata VALUES(?,?,?,?,?)',('sport',self.now+start,episode,None,'Sport'))

    def test_team_uses_word_boundaries_and_schedules_real_timer(self):
        self.rules.add('team','Heat',CONFIG,before=0,after=0)
        self.event('Theatre preview')
        self.assertEqual(self.rules.expand(CONFIG,now=self.now)['scheduled'],0)
        self.event('Miami Heat vs Celtics')
        self.assertEqual(self.rules.expand(CONFIG,now=self.now)['scheduled'],1)
        self.assertEqual(self.timers.list()[0]['title'],'Miami Heat vs Celtics')

    def test_identified_sport_retimes_without_duplicate(self):
        self.rules.add('league','NBA',CONFIG,before=0,after=0);self.event('NBA Final',episode='event:123')
        self.rules.expand(CONFIG,now=self.now);ident=self.timers.list()[0]['id']
        self.event('NBA Final',start=1500,stop=2600,episode='event:123')
        self.assertEqual(self.rules.expand(CONFIG,now=self.now)['rescheduled'],1)
        self.assertEqual(len(self.timers.list()),1);self.assertEqual(self.timers.get(ident)['event_start'],self.now+1500)

    def test_active_extension_requires_identified_airing_and_respects_conflicts(self):
        self.rules.add('league','NBA',CONFIG,before=0,after=0);self.event('NBA Final',episode='event:123')
        self.rules.expand(CONFIG,now=self.now);ident=self.timers.list()[0]['id'];self.timers.update(ident,state='recording')
        self.event('NBA Final',stop=2600,episode='event:123')
        self.assertEqual(self.rules.expand(CONFIG,now=self.now)['rescheduled'],1)
        self.assertEqual(self.timers.get(ident)['stop'],self.now+2600)
        # Repeated EPG refresh must never keep adding the same overtime.
        self.rules.expand(CONFIG,now=self.now);self.assertEqual(self.timers.get(ident)['stop'],self.now+2600)
        self.timers.schedule(self.store.channel('1'),'Next event',self.now+2700,self.now+3500,CONFIG,before=0,after=0)
        self.event('NBA Final',stop=3000,episode='event:123')
        self.assertEqual(self.rules.expand(CONFIG,now=self.now)['conflicts'],1)
        self.assertEqual(self.timers.get(ident)['stop'],self.now+2600)

    def test_missing_event_identity_does_not_extend_active_capture(self):
        self.rules.add('team','Heat',CONFIG,before=0,after=0);self.event('Heat Final')
        self.rules.expand(CONFIG,now=self.now);ident=self.timers.list()[0]['id'];self.timers.update(ident,state='recording')
        self.event('Heat Final',stop=2600)
        self.rules.expand(CONFIG,now=self.now)
        self.assertEqual(self.timers.get(ident)['stop'],self.now+2000)


class CloudPagingTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.store=Store(Path(self.temp.name)/'profile');self.timers=Timers(self.store)
        self.cloud=Cloud(self.store,self.timers)
        self.config={'host':'api.pcloud.com','token':'synthetic-token','token_type':'auth','enabled':True,'userid':1}
        self.cloud.config=lambda:self.config
        self.library=CloudLibrary(self.cloud);self.account=identity(self.config)
        with self.store.connect() as db:
            for n in range(5001):
                ident='%032x'%n;item={'id':ident,'title':'Event %05d'%n,'channel_name':'Channel '+str(n%3),
                    'event_start':n,'event_stop':n+60,'state':'complete','size':188,'parts_count':1,'duration':60}
                db.execute('INSERT INTO cloud_library_summary VALUES(?,?,?,?)',(ident,self.account,json.dumps(item),n))

    def tearDown(self):self.temp.cleanup()

    def test_all_5001_items_reachable_offline_with_bounded_pages(self):
        self.assertEqual(self.library.count(),5001)
        page=self.library.page(offset=4990,limit=50,local_state=False)
        self.assertEqual(len(page),11);self.assertEqual(page[-1]['title'],'Event 00000')
        self.assertEqual(len(self.library.page(limit=99999,local_state=False)),100)

    def test_search_is_before_limit_and_collection_pages_include_oldest(self):
        self.assertEqual(self.library.count(search='Event 00000'),1)
        self.assertEqual(self.library.page(search='Event 00000',local_state=False)[0]['event_start'],0)
        values=self.library.collections();self.assertEqual(sum(x['count'] for x in values),5001)
        self.assertEqual(self.library.count(collection='Channel 0'),1667)

    def test_index_updates_and_deletes_follow_both_summary_writers(self):
        with self.store.connect() as db:
            item={'id':'0'*32,'title':'Renamed 100%_literal','channel_name':'New channel','event_start':99999,'state':'complete'}
            db.execute('INSERT OR REPLACE INTO cloud_library_summary VALUES(?,?,?,?)',('0'*32,self.account,json.dumps(item),99999))
        self.assertEqual(self.library.count(search='100%_literal'),1)
        self.assertEqual(self.library.page(search='100%_literal',local_state=False)[0]['title'],item['title'])
        with self.store.connect() as db:db.execute('DELETE FROM cloud_library_summary WHERE recording=? AND account=?',('0'*32,self.account))
        self.assertEqual(self.library.count(search='100%_literal'),0)

    def test_other_cloud_identity_is_never_included(self):
        self.config=dict(self.config,userid=2,token='different-synthetic-token')
        self.assertEqual(self.library.count(),0);self.assertEqual(self.library.page(),[])


if __name__=='__main__':unittest.main()
