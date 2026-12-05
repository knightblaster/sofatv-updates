import copy
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'addons/script.sofatv'))
from resources.lib.core import Store
from resources.lib.recording import Timers
from resources.lib.cloud import Cloud,PCloudClient,CloudError,UploadPaused,file_digests,ROOT_FOLDER,valid_content_host
from resources.lib.cloud_library import CloudLibrary,validate_manifest,MANIFEST

CONFIG={'host':'api.pcloud.com','token':'synthetic-test-secret','token_type':'auth','enabled':True}
PROVIDER={'server':'https://provider.example','username':'demo','password':'demo'}
CHANNEL={'id':'1','name':'Sports','epg_id':'sport','num':1}

class Response(io.BytesIO):
    def __init__(self,value,status=200):
        super().__init__(value if isinstance(value,bytes) else json.dumps(value).encode());self.status=status

class Connection:
    def __init__(self,response):self.response=response;self.requests=[];self.closed=False
    def request(self,*args,**kwargs):self.requests.append((args,kwargs))
    def getresponse(self):return self.response
    def close(self):self.closed=True

class ChecksumTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.path=Path(self.temp.name)/'part-0001.ts';self.path.write_bytes(b'G'*188*50)
    def tearDown(self):self.temp.cleanup()
    def client(self,value,config=CONFIG):
        conn=Connection(Response(value));self.conn=conn
        return PCloudClient(config,lambda host,timeout:conn)
    def metadata(self):return {'fileid':5,'name':self.path.name,'size':self.path.stat().st_size}
    def test_both_regions_require_their_documented_checksum(self):
        digests=file_digests(self.path)
        for host,key in (('api.pcloud.com','sha1'),('eapi.pcloud.com','sha256')):
            result={'result':0,'metadata':self.metadata(),key:digests[key]}
            actual=self.client(result,dict(CONFIG,host=host)).verify_file(5,self.path)
            self.assertEqual(actual,digests)
            args,_=self.conn.requests[0];self.assertEqual(args[1],'/checksumfile');self.assertNotIn(CONFIG['token'],args[1])
    def test_missing_mismatching_or_wrong_identity_is_not_verified(self):
        for change in ({'sha1':'0'*40},{'metadata':dict(self.metadata(),size=1)},{'metadata':dict(self.metadata(),fileid=9)},{'sha1':''}):
            result=dict(result=0,metadata=self.metadata(),sha1=file_digests(self.path)['sha1']);result.update(change)
            with self.assertRaises(CloudError):self.client(result).verify_file(5,self.path)
    def test_paused_checksum_stops_before_network(self):
        client=self.client({'result':0})
        with self.assertRaises(UploadPaused):client.verify_file(5,self.path,lambda:False)
        self.assertEqual(self.conn.requests,[])
    def test_ephemeral_links_reject_expired_or_untrusted_content_hosts(self):
        from email.utils import formatdate
        valid={'result':0,'hosts':['c63.pcloud.com'],'path':'/temporary/hash/file.ts','expires':formatdate(time.time()+3600,usegmt=True)}
        self.assertTrue(self.client(valid).file_link(5)['url'].startswith('https://c63.pcloud.com/'))
        for change in ({'hosts':['pcloud.com.attacker.example']},{'hosts':['127.0.0.1']},{'path':'//attacker.example/file'},{'path':'/hash/secret\r\nX:1'},{'expires':formatdate(time.time()-1,usegmt=True)}):
            with self.assertRaises(CloudError):self.client(dict(valid,**change)).file_link(5)
        self.assertFalse(valid_content_host('attacker.pcloud.com@127.0.0.1'))
    def test_download_is_bounded_verified_atomic_and_preserves_existing_on_tamper(self):
        data=self.path.read_bytes();digests=file_digests(self.path);target=self.path.parent/'download.ts';target.write_bytes(b'previous')
        client=PCloudClient(CONFIG,lambda host,timeout:Connection(Response(data)))
        client.file_link=lambda ident:{'url':'https://c1.pcloud.com/hash/video','expires':time.time()+600}
        result=client.download_file(5,target,digests);self.assertEqual(result.read_bytes(),data)
        target.write_bytes(b'previous')
        wrong=dict(digests,sha1='0'*40)
        with self.assertRaises(CloudError):client.download_file(5,target,wrong)
        self.assertEqual(target.read_bytes(),b'previous');self.assertEqual(list(target.parent.glob('.download-*')),[])

class MemoryClient:
    """A minimal pCloud account model shared by separate box instances."""
    objects={};folders={0:[]};next_id=10;corrupt=False;manifest_fail=False;upload_names=[]
    @classmethod
    def reset(cls):cls.objects={};cls.folders={0:[]};cls.next_id=10;cls.corrupt=False;cls.manifest_fail=False;cls.upload_names=[]
    def __init__(self,config):self.config=config
    def verify(self):return {'userid':1}
    def folder(self,parent,name):
        for entry in self.folders[parent]:
            if entry['name']==name and entry['isfolder']:return entry['folderid']
        ident=self.next_id;type(self).next_id+=1
        self.folders[parent].append({'name':name,'isfolder':True,'folderid':ident});self.folders[ident]=[];return ident
    def upload_file(self,folder,path,allowed=lambda:True,progress=lambda sent,total:None):
        if not allowed():raise UploadPaused('Busy')
        if path.name==MANIFEST and self.manifest_fail:raise CloudError('Publication interrupted')
        type(self).upload_names.append(path.name)
        old=next((entry for entry in self.folders[folder] if entry['name']==path.name),None)
        ident=old['fileid'] if old else self.next_id
        if not old:type(self).next_id+=1
        data=path.read_bytes();self.objects[ident]=data
        meta={'fileid':ident,'name':path.name,'size':len(data),'parentfolderid':folder,'isfolder':False}
        if old:self.folders[folder].remove(old)
        self.folders[folder].append(meta);progress(len(data),len(data));return {'fileid':ident,'size':len(data)}
    def verify_file(self,fileid,path,allowed=lambda:True):
        if not allowed():raise UploadPaused('Busy')
        if self.corrupt or self.objects[fileid]!=path.read_bytes():raise CloudError('Checksum mismatch')
        return file_digests(path,allowed)
    def list_folder(self,folder):return copy.deepcopy(self.folders[folder])
    def fetch_bytes(self,fileid,limit):return self.objects[fileid][:limit+1]
    def file_link(self,fileid):return {'url':'https://c1.pcloud.com/temp/'+str(fileid),'expires':time.time()+600}
    def download_file(self,fileid,path,expected,allowed=lambda:True):
        data=self.objects[fileid]
        if hashlib.sha1(data).hexdigest()!=expected['sha1']:raise CloudError('Checksum mismatch')
        path.write_bytes(data);return path
    def call(self,method,**args):
        if method=='deletefile':
            ident=args['fileid'];self.objects.pop(ident,None)
            for values in self.folders.values():values[:]=[entry for entry in values if entry.get('fileid')!=ident]
        elif method=='deletefolder':
            ident=args['folderid']
            if self.folders[ident]:raise CloudError('Not empty')
            self.folders.pop(ident)
            for values in self.folders.values():values[:]=[entry for entry in values if entry.get('folderid')!=ident]
        return {'result':0}

class LibraryTests(unittest.TestCase):
    def setUp(self):
        MemoryClient.reset();self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.store=Store(self.root/'profile');self.timers=Timers(self.store);drive=self.root/'drive';drive.mkdir();self.timers.set_folder(drive)
        self.cloud=Cloud(self.store,self.timers,MemoryClient);self.cloud.set_config(CONFIG)
        now=int(time.time());self.ident=self.timers.schedule(CHANNEL,'Final',now+100,now+1000,PROVIDER,before=0,after=0)
        self.folder=drive/('SofaTV-'+self.ident);self.folder.mkdir()
        (self.folder/'part-0001.ts').write_bytes(b'G'*188*5);(self.folder/'part-0002.ts').write_bytes(b'G'*188*9)
        (self.folder/'programme.json').write_text(json.dumps({'title':'Final'}));self.timers.update(self.ident,state='complete',bytes=2632)
    def tearDown(self):self.temp.cleanup()
    def upload(self):
        self.cloud.enqueue_finished()
        for _ in range(3):self.assertTrue(self.cloud.process_one())
        self.assertTrue(self.cloud.is_verified(self.ident))
    def test_success_publishes_only_after_all_parts_verify_and_second_box_discovers_offline(self):
        self.cloud.enqueue_finished();self.cloud.process_one()
        self.assertFalse(self.cloud.is_verified(self.ident));self.assertNotIn(MANIFEST,MemoryClient.upload_names)
        self.cloud.process_one();self.cloud.process_one();self.assertEqual(MemoryClient.upload_names.count(MANIFEST),1)
        self.assertEqual(self.cloud.status(self.ident),'verified')
        store=Store(self.root/'other-box');timers=Timers(store);cloud=Cloud(store,timers,MemoryClient);cloud.set_config(CONFIG)
        library=CloudLibrary(cloud);self.assertEqual(library.refresh(),1)
        row=library.get(self.ident);self.assertEqual(row['state'],'cloud-only');self.assertEqual(len(row['parts']),2)
        original=MemoryClient.list_folder
        MemoryClient.list_folder=lambda *args:(_ for _ in ()).throw(CloudError('Offline'))
        try:self.assertEqual(library.get(self.ident)['title'],'Final')
        finally:MemoryClient.list_folder=original
    def test_idle_service_loop_without_account_does_not_die(self):
        self.cloud.disconnect()
        class Stop:
            ticks=0
            def wait(self,seconds):
                self.ticks+=1
                return self.ticks>5
            def is_set(self):return False
        stop=Stop();self.cloud.run(stop,idle=lambda:True)
        self.assertEqual(stop.ticks,6)
        self.assertFalse(self.cloud.uploading.is_set())

    def test_actual_media_durations_are_preserved_in_cloud_manifest(self):
        (self.folder/'parts.json').write_text(json.dumps({'version':1,'parts':[
            {'filename':'part-0001.ts','duration':14.5,'closed':True,'estimated':False},
            {'filename':'part-0002.ts','duration':13.3,'closed':True,'estimated':False}]}))
        self.upload();item=CloudLibrary(self.cloud).get(self.ident)
        self.assertEqual([part['duration'] for part in item['parts']],[14.5,13.3])
        self.assertEqual([part['estimated'] for part in item['parts']],[False,False])

    def test_checksum_failure_never_marks_copy_verified_or_publishes_manifest(self):
        self.cloud.enqueue_finished();MemoryClient.corrupt=True;self.cloud.process_one()
        self.assertFalse(self.cloud.is_verified(self.ident));self.assertNotIn(MANIFEST,MemoryClient.upload_names)
        self.assertEqual(self.cloud.jobs(self.ident)[0]['verified'],0)
        self.assertTrue((self.folder/'part-0001.ts').is_file())
    def test_interrupted_manifest_does_not_reupload_verified_part_checkpoints(self):
        MemoryClient.manifest_fail=True;self.upload()
        self.assertNotIn(MANIFEST,MemoryClient.upload_names)
        self.assertFalse(self.cloud.process_one())
        MemoryClient.manifest_fail=False
        row=self.timers.get(self.ident);jobs=self.cloud.jobs(self.ident)
        self.cloud.publish_manifest(row,MemoryClient(CONFIG),jobs[0]['folderid'])
        self.assertEqual(MemoryClient.upload_names.count('part-0001.ts'),1)
        self.assertEqual(MemoryClient.upload_names.count(MANIFEST),1)
    def test_migrating_v03_uploaded_rows_requires_reverification(self):
        self.cloud.enqueue_finished()
        with self.store.connect() as db:db.execute("UPDATE cloud_uploads SET state='uploaded',verified=0,fileid=1")
        reopened=Cloud(self.store,self.timers,MemoryClient)
        self.assertEqual({job['state'] for job in reopened.jobs(self.ident)},{'verify'})
        self.assertFalse(reopened.is_verified(self.ident))
    def test_download_checkpoints_parts_and_cloud_delete_is_explicit_local_safe(self):
        self.upload();library=CloudLibrary(self.cloud)
        paths=library.download(self.ident,self.root/'drive');self.assertEqual(len(paths),2)
        before=len(MemoryClient.upload_names)
        again=library.download(self.ident,self.root/'drive');self.assertEqual(paths,again)
        self.assertEqual(len(MemoryClient.upload_names),before)
        with self.assertRaises(CloudError):library.delete(self.ident)
        library.delete(self.ident,confirmed=True)
        self.assertIsNone(library.get(self.ident));self.assertTrue(all(path.exists() for path in paths))
        self.assertFalse(self.cloud.is_verified(self.ident));self.assertFalse(self.cloud.process_one())
        self.assertEqual(self.cloud.enqueue_finished(),0)
    def test_manifest_cannot_reference_an_unrelated_file_or_unsafe_part(self):
        self.upload();library=CloudLibrary(self.cloud);item=library.get(self.ident)
        client=MemoryClient(CONFIG);contents=client.list_folder(item['folderid']);manifest=dict(item,state=item['recording_state'])
        for mutate in (lambda v:v['parts'][0].update(fileid=999999),lambda v:v['parts'][0].update(filename='../private'),lambda v:v.update(folderid=0),lambda v:v.update(id='../../bad')):
            altered=copy.deepcopy(manifest);mutate(altered)
            with self.assertRaises(CloudError):validate_manifest(altered,item['folderid'],contents)
    def test_one_thousand_segment_manifest_stays_bounded_and_drops_unknown_nested_fields(self):
        parts=[];contents=[]
        for i in range(1000):
            name='part-%04d.ts'%(i+1)
            parts.append({'filename':name,'fileid':i+100,'size':100,'sha1':'a'*40,'sha256':'b'*64,'url':'must-not-persist'})
            contents.append({'name':name,'fileid':i+100,'size':100,'parentfolderid':50,'isfolder':False})
        manifest={'schema':1,'id':'a'*32,'title':'Sport','channel_name':'Channel','event_start':100,'event_stop':1000,'state':'complete','folderid':50,'size':100000,'parts':parts}
        result=validate_manifest(manifest,50,contents)
        self.assertLess(len(json.dumps(result).encode()),1024*1024)
        self.assertEqual(len(result['parts']),1000)
        self.assertNotIn('url',result['parts'][0])

    def test_refresh_does_not_discard_cache_during_offline_error(self):
        self.upload();library=CloudLibrary(self.cloud)
        original=MemoryClient.list_folder
        MemoryClient.list_folder=lambda *args:(_ for _ in ()).throw(CloudError('Offline'))
        try:
            with self.assertRaises(CloudError):library.refresh()
            self.assertEqual(len(library.items()),1)
        finally:MemoryClient.list_folder=original

if __name__=='__main__':unittest.main()
