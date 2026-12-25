"""Resume state is personal; file protection and physical deletion are shared."""
import sys,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'addons/script.sofatv'))
import test_library_v15 as fixture
from resources.lib.experience import Experience
from resources.lib.profiles import Profiles


class LibraryProfileTests(unittest.TestCase):
    setUp=fixture.LibraryV15Tests.setUp
    tearDown=fixture.LibraryV15Tests.tearDown
    add=fixture.LibraryV15Tests.add
    def test_resume_watched_and_continue_are_isolated_when_active_profile_changes(self):
        ident=self.add(1);profiles=Profiles(self.store);other=profiles.create('Gaelen')
        self.library.set_progress(ident,30,100,part=2)
        profiles.activate(other['id'])
        self.assertEqual(self.library.progress(ident)['position'],0)
        self.assertFalse(self.library.progress(ident)['watched']);self.assertEqual(self.library.items('continue'),[])
        self.library.set_progress(ident,98,100,part=4)
        self.assertTrue(self.library.progress(ident)['watched'])
        self.library.set_keep(ident,True)
        profiles.activate('default')
        value=self.library.progress(ident)
        self.assertEqual((value['position'],value['part'],value['watched']),(30,2,False));self.assertTrue(value['keep'])
        self.assertEqual(self.library.items('continue')[0]['position'],30)
    def test_canonical_experience_progress_is_visible_in_library_inventory(self):
        ident=self.add(1);profiles=Profiles(self.store);other=profiles.create('Personal');profiles.activate(other['id'])
        Experience(self.store).set_media_progress('recording',ident,19,100)
        self.assertEqual(self.library.progress(ident)['position'],19)
        self.assertEqual(self.library.items('continue')[0]['position'],19)
    def test_default_falls_back_to_legacy_resume_without_copying_to_new_profiles(self):
        ident=self.add(1)
        with self.store.connect() as db:db.execute('INSERT INTO recording_library(id,position,total,watched) VALUES(?,42,100,1)',(ident,))
        self.assertEqual(self.library.progress(ident)['position'],42)
        profiles=Profiles(self.store);other=profiles.create('New viewer');profiles.activate(other['id'])
        value=self.library.progress(ident);self.assertEqual(value['position'],0);self.assertFalse(value['watched'])
    def test_restricted_metadata_is_filtered_before_grouping_and_paging(self):
        self.add(1,'Allowed show')
        self.store.replace_catalog([('1','News'),('2','Adults')],[('1','Channel','1','epg',1),('2','Adult channel','2','adult',2)])
        hidden=self.add(2,'Private title')
        with self.store.connect() as db:db.execute('UPDATE recordings SET channel_id=? WHERE id=?',('2',hidden))
        profiles=Profiles(self.store);Experience(self.store).set_pin('1234');child=profiles.create('Child',{'blocked_categories':['2'],'max_rating':12},pin='1234');profiles.activate(child['id'])
        self.assertEqual([r['title'] for r in self.library.items('recorded',limit=1)],['Allowed show'])
        self.assertEqual([r['title'] for r in self.library.groups()],['Allowed show'])


if __name__=='__main__':unittest.main()
