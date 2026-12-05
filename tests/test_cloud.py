import io
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'addons/script.sofatv'))
from resources.lib.core import Store
from resources.lib.recording import Timers
from resources.lib.cloud import Cloud, CloudError, UploadPaused, PCloudClient, validate_config, ROOT_FOLDER, CHUNK, file_digests

SECRET='synthetic-private-test-token'
CONFIG={'host':'api.pcloud.com','token':SECRET,'token_type':'auth','enabled':True}
PROVIDER={'server':'https://provider.example','username':'demo','password':'demo'}
CHANNEL={'id':'5','name':'Sports','epg_id':'sports','num':1}


class Response:
    def __init__(self,value,status=200):
        self.raw=value if isinstance(value,bytes) else json.dumps(value).encode()
        self.status=status
    def read(self,n):return self.raw[:n]


class Connection:
    def __init__(self,value):
        self.value=value;self.requests=[];self.sent=[];self.headers={};self.closed=False;self.responses=0
        self.on_send=lambda block:None
    def request(self,*args):self.requests.append(args)
    def putrequest(self,*args):self.requests.append(args)
    def putheader(self,name,value):self.headers[name]=value
    def endheaders(self):pass
    def send(self,block):self.sent.append(block);self.on_send(block)
    def getresponse(self):self.responses+=1;return self.value
    def close(self):self.closed=True


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.path=Path(self.temp.name)/'part-0001.ts'
        self.path.write_bytes(b'G'+b'x'*(CHUNK*5+3))
    def tearDown(self):self.temp.cleanup()
    def client(self,response):
        self.conn=Connection(response)
        def factory(host,timeout):
            self.assertEqual(host,'api.pcloud.com');self.assertEqual(timeout,10);return self.conn
        return PCloudClient(CONFIG,factory)

    def test_reject_untrusted_host_and_control_characters(self):
        for host in ('https://api.pcloud.com','evil.example','api.pcloud.com.evil.example','api.pcloud.com:443'):
            with self.assertRaises(CloudError):validate_config(dict(CONFIG,host=host))
        with self.assertRaises(CloudError):validate_config(dict(CONFIG,token='bad\r\nsecret'))
        self.assertEqual(validate_config(dict(CONFIG,host='eapi.pcloud.com'))['host'],'eapi.pcloud.com')

    def test_authentication_stays_in_post_body_not_url(self):
        client=self.client(Response({'result':0,'userid':9,'quota':100,'usedquota':10}))
        self.assertEqual(client.verify()['userid'],9)
        method,path,body,headers=self.conn.requests[0]
        self.assertEqual((method,path),('POST','/userinfo'))
        self.assertNotIn(SECRET,path);self.assertIn(SECRET.encode(),body)
        self.assertTrue(self.conn.closed)

    def test_upload_streams_in_bounded_chunks_and_requires_exact_metadata(self):
        client=self.client(Response({'result':0,'metadata':[{'name':self.path.name,'size':self.path.stat().st_size,'fileid':51}]}))
        progress=[];result=client.upload_file(3,self.path,progress=lambda sent,total:progress.append((sent,total)))
        self.assertEqual(result['fileid'],51)
        self.assertGreater(len(self.conn.sent),5)
        self.assertLessEqual(max(map(len,self.conn.sent)),CHUNK)
        self.assertEqual(int(self.conn.headers['Content-Length']),sum(map(len,self.conn.sent)))
        self.assertEqual(b''.join(self.conn.sent[1:-1]),self.path.read_bytes())
        self.assertIn(b'name="nopartial"\r\n\r\n1',self.conn.sent[0])
        self.assertNotIn(b'renameifexists',self.conn.sent[0])
        self.assertNotIn(SECRET,self.conn.requests[0][1])
        self.assertEqual(progress[-1][0],self.path.stat().st_size)
        self.assertTrue(self.conn.closed)

    def test_api_error_on_http_success_is_not_reported_as_upload_success(self):
        client=self.client(Response({'result':2008,'error':'remote echo '+SECRET}))
        with self.assertRaises(CloudError) as error:client.upload_file(3,self.path)
        self.assertIn('full',str(error.exception));self.assertNotIn(SECRET,str(error.exception))
        self.assertTrue(self.path.is_file())
        client=self.client(Response({'result':0,'metadata':[{'name':self.path.name,'size':1,'fileid':51}]}))
        with self.assertRaises(CloudError):client.upload_file(3,self.path)

    def test_busy_signal_aborts_upload_and_closes_connection(self):
        client=self.client(Response({'result':0}))
        busy=[False]
        self.conn.on_send=lambda block:busy.__setitem__(0,True) if len(block)==CHUNK else None
        with self.assertRaises(UploadPaused):client.upload_file(3,self.path,allowed=lambda:not busy[0])
        self.assertTrue(self.conn.closed);self.assertEqual(self.conn.responses,0)
        self.assertEqual(len(self.conn.sent),2)
        self.assertTrue(self.path.is_file())

    def test_modified_source_and_symlink_are_rejected(self):
        client=self.client(Response({'result':0}))
        changed=[False]
        def mutate(block):
            if len(block)==CHUNK and not changed[0]:
                with self.path.open('ab') as file:file.write(b'changed')
                changed[0]=True
        self.conn.on_send=mutate
        with self.assertRaises(CloudError):client.upload_file(3,self.path)
        self.assertEqual(self.conn.responses,0)
        link=self.path.parent/'part-0002.ts';link.symlink_to(self.path)
        with self.assertRaises(CloudError):client.upload_file(3,link)

    def test_no_redirect_or_oversized_json_is_accepted(self):
        client=self.client(Response({'result':0},status=302))
        with self.assertRaises(CloudError):client.verify()
        client=self.client(Response(b'x'*(1024*1024+1)))
        with self.assertRaises(CloudError):client.verify()


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.store=Store(self.root/'profile');self.timers=Timers(self.store)
        self.drive=self.root/'drive';self.drive.mkdir();self.timers.set_folder(self.drive)
        self.now=int(time.time());self.clock=[self.now]
        self.calls=[];self.fail=[False];parent=self
        class Client:
            def __init__(self,config):self.config=config
            def verify(self):return {'userid':2 if self.config['token']=='different-account' else 1}
            def folder(self,parentid,name):parent.calls.append(('folder',parentid,name));return 10 if parentid==0 else 11
            def upload_file(self,folder,path,allowed=lambda:True,progress=lambda sent,total:None):
                if not allowed():raise UploadPaused('Busy')
                if parent.fail[0]:raise OSError('unsafe credential echo '+SECRET)
                parent.calls.append(('file',folder,path.name));progress(path.stat().st_size,path.stat().st_size)
                return {'fileid':100+len(parent.calls),'size':path.stat().st_size}
            def verify_file(self,fileid,path,allowed=lambda:True):return file_digests(path,allowed)
        self.factory=Client
        self.cloud=Cloud(self.store,self.timers,Client,clock=lambda:self.clock[0])
        self.cloud.set_config(CONFIG)
    def tearDown(self):self.temp.cleanup()
    def add(self,state='complete',offset=0):
        ident=self.timers.schedule(CHANNEL,'Sport / final',self.now+1000+offset,self.now+2000+offset,PROVIDER,before=0,after=0)
        folder=self.drive/('SofaTV-'+ident);folder.mkdir()
        (folder/'part-0001.ts').write_bytes(b'G'*188*3)
        (folder/'programme.json').write_text(json.dumps({'title':'Sport / final'}))
        self.timers.update(ident,state=state,bytes=564)
        return ident,folder

    def test_queue_survives_restart_and_duplicate_scans_and_keeps_local_files(self):
        ident,folder=self.add()
        self.assertEqual(self.cloud.enqueue_finished(),2)
        self.assertEqual(self.cloud.enqueue_finished(),0)
        reopened=Cloud(Store(self.store.directory),self.timers,self.factory,clock=lambda:self.clock[0])
        reopened.recover()
        self.assertTrue(reopened.process_one());self.assertTrue(reopened.process_one())
        self.assertFalse(reopened.process_one())
        self.assertEqual({x['state'] for x in reopened.jobs(ident)},{'uploaded'})
        self.assertEqual(sorted(p.name for p in folder.iterdir()),['part-0001.ts','programme.json'])
        self.assertEqual(self.cloud.enqueue_finished(),0)
        names=[x[2] for x in self.calls if x[0]=='folder']
        self.assertIn(ROOT_FOLDER,names)
        recording_names=[x for x in names if x!=ROOT_FOLDER]
        self.assertEqual(len(set(recording_names)),1)
        self.assertNotIn('/',recording_names[0])

    def test_recording_and_disabled_account_do_not_upload(self):
        self.add(state='recording')
        self.assertEqual(self.cloud.enqueue_finished(),0)
        ident,_=self.add(offset=5000)
        self.cloud.enqueue_finished()
        self.assertFalse(self.cloud.process_one(allowed=lambda:False))
        self.cloud.set_enabled(False)
        self.assertFalse(self.cloud.process_one())
        self.assertEqual(self.calls,[])
        self.assertEqual(self.cloud.jobs(ident)[0]['state'],'queued')

    def test_failure_backs_off_with_safe_message_and_restart_recovers_active_job(self):
        ident,_=self.add();self.cloud.enqueue_finished();self.fail[0]=True
        self.assertTrue(self.cloud.process_one())
        retries=[x for x in self.cloud.jobs() if x['state']=='retry']
        self.assertEqual(len(retries),1);job=retries[0]
        self.assertEqual(job['next_try'],self.now+30);self.assertEqual(job['attempts'],1)
        self.assertNotIn(SECRET,job['message'])
        # Upload the other queued file; the retry must still wait.
        self.fail[0]=False;self.cloud.process_one();self.assertFalse(self.cloud.process_one())
        self.clock[0]+=31;self.assertTrue(self.cloud.process_one())
        self.assertEqual({x['state'] for x in self.cloud.jobs(ident)},{'uploaded'})
        with self.store.connect() as db:db.execute("UPDATE cloud_uploads SET state='uploading' WHERE filename='part-0001.ts'")
        # Constructing the UI facade must not reset a genuine in-flight transfer.
        other=Cloud(self.store,self.timers,self.factory)
        self.assertIn('uploading',{x['state'] for x in other.jobs()})
        other.recover();self.assertIn('queued',{x['state'] for x in other.jobs()})

    def test_account_change_isolates_jobs_but_token_rotation_preserves_identity(self):
        self.add();self.cloud.enqueue_finished()
        self.cloud.set_config(dict(CONFIG,token='rotated-same-account'))
        self.assertEqual(len(self.cloud.jobs()),2)
        self.cloud.set_config(dict(CONFIG,token='different-account'))
        self.assertEqual(self.cloud.jobs(),[])
        self.assertFalse(self.cloud.process_one())
        self.cloud.set_config(CONFIG)
        self.assertEqual(len(self.cloud.jobs()),2)
        self.assertEqual(os.stat(self.cloud.config_file).st_mode&0o777,0o600)
        self.assertNotIn(SECRET,json.dumps(self.cloud.options()))
        self.assertNotIn(SECRET,json.dumps(self.cloud.jobs()))

    def test_missing_drive_and_changed_part_retry_without_deleting(self):
        ident,folder=self.add();self.cloud.enqueue_finished()
        (self.drive/'.sofatv-volume.json').unlink()
        self.assertTrue(self.cloud.process_one())
        self.assertIn('retry',{x['state'] for x in self.cloud.jobs()})
        self.assertTrue((folder/'part-0001.ts').is_file())
        self.assertEqual([x for x in self.calls if x[0]=='file'],[])

    def test_disconnection_clears_secret_and_stops_queue(self):
        self.add();self.cloud.enqueue_finished();self.cloud.disconnect()
        self.assertFalse(self.cloud.config_file.exists())
        self.assertFalse(self.cloud.process_one())
        self.assertFalse(self.cloud.options()['connected'])


if __name__=='__main__':unittest.main()
