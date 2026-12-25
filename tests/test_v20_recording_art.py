"""Optional thumbnail generation, cloud isolation and bounded offline cache."""
import copy
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'addons/script.sofatv'))
from resources.lib.core import Store
from resources.lib.recording import Timers
from resources.lib.recording_art import RecordingArtwork,MAX_PREVIEW,LIFETIME
from resources.lib.cloud import Cloud,CloudError
from resources.lib.cloud_library import CloudLibrary,validate_manifest,MANIFEST
from resources.lib.artwork import image_type
from test_cloud_v1 import MemoryClient

PROVIDER={'server':'https://fixture.invalid','username':'fixture','password':'SYNTHETIC_SECRET'}
CLOUD={'host':'api.pcloud.com','token':'SYNTHETIC_CLOUD_SECRET','token_type':'auth'}


@unittest.skipUnless(shutil.which('ffmpeg'),'FFmpeg is required for the actual media fixture')
class RecordingArtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture=tempfile.TemporaryDirectory();cls.fixture_path=Path(cls.fixture.name)/'sample.ts'
        subprocess.run(['nice','-n','10','ionice','-c','3',shutil.which('ffmpeg'),'-hide_banner','-nostdin','-loglevel','error','-f','lavfi','-i','testsrc=size=320x180:rate=10','-t','3','-an','-c:v','mpeg2video','-threads','1','-filter_threads','1','-f','mpegts','-y',str(cls.fixture_path)],check=True,timeout=15,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    @classmethod
    def tearDownClass(cls):cls.fixture.cleanup()
    def setUp(self):
        MemoryClient.reset();self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.store=Store(self.root/'profile');self.store.save_config(PROVIDER);self.timers=Timers(self.store)
        self.drive=self.root/'drive';self.drive.mkdir();self.timers.set_folder(self.drive)
        now=int(time.time());self.ident=self.timers.schedule({'id':'1','name':'Fixture'},'Fixture film',now+30,now+200,PROVIDER,before=0,after=0)
        self.folder=self.drive/('SofaTV-'+self.ident);self.folder.mkdir();shutil.copyfile(self.fixture_path,self.folder/'part-0001.ts')
        (self.folder/'programme.json').write_text('{"title":"Fixture film"}')
        self.timers.update(self.ident,state='complete',bytes=self.fixture_path.stat().st_size)
        self.art=RecordingArtwork(self.store,self.timers);self.cloud=Cloud(self.store,self.timers,MemoryClient);self.cloud.set_config(CLOUD)
        self.library=CloudLibrary(self.cloud)
    def tearDown(self):self.temp.cleanup()
    def generate(self):
        path=self.art.generate(self.ident);self.assertTrue(path);self.assertEqual(image_type(Path(path).read_bytes()),'jpg');return path
    def upload(self):
        self.cloud.enqueue_finished()
        for _ in range(5):
            if not self.cloud.process_one():break
        self.assertTrue(self.cloud.is_verified(self.ident))
        return self.library.get(self.ident)
    def other(self):
        store=Store(self.root/'other');timers=Timers(store);cloud=Cloud(store,timers,MemoryClient);cloud.set_config(CLOUD)
        library=CloudLibrary(cloud);self.assertEqual(library.refresh(),1);return store,cloud,library

    def test_actual_closed_ts_generates_bounded_jpeg_and_idle_gate_prevents_work(self):
        with patch('resources.lib.recording_art.subprocess.Popen') as process:
            self.assertEqual(self.art.generate(self.ident,lambda:False),'');process.assert_not_called()
        path=self.generate();self.assertLess(Path(path).stat().st_size,MAX_PREVIEW)
        self.assertEqual(self.art.generate(self.ident),path)
        self.assertEqual(self.art.batch_local([self.ident])[self.ident],path)
        self.assertTrue((self.folder/'part-0001.ts').is_file())

    def test_verified_optional_preview_roundtrip_offline_page_and_no_secret_metadata(self):
        self.generate();item=self.upload();self.assertIn('preview',item);self.assertEqual(item['preview']['filename'],'preview.jpg')
        raw=json.dumps(item);self.assertNotIn(PROVIDER['password'],raw);self.assertNotIn(CLOUD['token'],raw)
        store,cloud,library=self.other();self.assertEqual(library.page(local_state=False)[0]['thumbnail'],'')
        cached=library.warm_preview(self.ident);self.assertTrue(cached);self.assertEqual(image_type(Path(cached).read_bytes()),'jpg')
        with patch.object(MemoryClient,'fetch_bytes',side_effect=CloudError('offline')),patch.object(MemoryClient,'list_folder',side_effect=CloudError('offline')):
            self.assertEqual(library.page(local_state=False)[0]['thumbnail'],cached)
            self.assertEqual(library.warm_preview(self.ident),cached)
            self.assertEqual(library.get(self.ident)['title'],'Fixture film')

    def test_preview_upload_failure_does_not_change_video_verification_or_publication(self):
        self.generate();original=MemoryClient.upload_file
        def upload(client,folder,path,*args,**kwargs):
            if path.name=='preview.jpg':raise CloudError('preview failed')
            return original(client,folder,path,*args,**kwargs)
        with patch.object(MemoryClient,'upload_file',upload):item=self.upload()
        self.assertNotIn('preview',item);self.assertEqual(item['title'],'Fixture film');self.assertTrue(self.cloud.is_verified(self.ident));self.assertIn(MANIFEST,MemoryClient.upload_names)

    def test_preview_checksum_tamper_and_wrong_folder_never_hide_video(self):
        self.generate();item=self.upload();preview=item['preview'];store,cloud,library=self.other()
        MemoryClient.objects[preview['fileid']]=b'corrupt image'
        self.assertEqual(library.warm_preview(self.ident),'');self.assertEqual(library.get(self.ident)['title'],'Fixture film')
        contents=MemoryClient(self.cloud.config()).list_folder(item['folderid'])
        for entry in contents:
            if entry.get('fileid')==preview['fileid']:entry['parentfolderid']=999999
        manifest=dict(item,state=item['recording_state']);value=validate_manifest(manifest,item['folderid'],contents)
        self.assertNotIn('preview',value);self.assertEqual(len(value['parts']),1)
        for change in ({'filename':'../preview.jpg'},{'size':MAX_PREVIEW+1},{'sha256':'bad'}):
            altered=copy.deepcopy(manifest);altered['preview'].update(change)
            self.assertNotIn('preview',validate_manifest(altered,item['folderid'],contents))

    def test_cache_account_isolation_tamper_expiry_bounds_and_invalid_image(self):
        path=self.generate();data=Path(path).read_bytes();clock=[1000]
        cache=RecordingArtwork(self.store,self.timers,lambda:clock[0]);cache.put(self.ident,data,'cloud:one')
        self.assertTrue(cache.local(self.ident,'cloud:one'));self.assertEqual(cache.local(self.ident,'cloud:two'),'')
        target=Path(cache.local(self.ident,'cloud:one'));target.write_bytes(data+b'tamper')
        self.assertEqual(cache.local(self.ident,'cloud:one'),'')
        cache.put(self.ident,data,'cloud:one');clock[0]+=LIFETIME+1
        self.assertEqual(cache.local(self.ident,'cloud:one'),'');cache.cleanup();self.assertFalse(target.exists())
        for invalid in (b'<html>not an image</html>',b'x'*(MAX_PREVIEW+1)):
            with self.assertRaises(ValueError):cache.put(self.ident,invalid)
        with self.assertRaises(ValueError):cache.put('../escape',data)

if __name__=='__main__':unittest.main()
