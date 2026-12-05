import http.client
import io
import sys
import threading
from pathlib import Path
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'addons/script.sofatv'))
from resources.lib.cloud_playback import CloudPlaybackProxy
from resources.lib.cloud import CloudError

class ContentResponse(io.BytesIO):
    def __init__(self,body,status,headers):super().__init__(body);self.status=status;self.headers=headers
    def getheader(self,name):return self.headers.get(name)

class Remote:
    calls=[];closed=0;closed_condition=threading.Condition()
    def __init__(self,host,timeout):
        if host!='c1.pcloud.com':raise AssertionError(host)
    def request(self,method,path,headers):self.method=method;self.headers=headers;type(self).calls.append((method,path,headers))
    def getresponse(self):
        body=b'abcdefghij';status=200;headers={'Content-Length':'10'}
        if self.headers.get('Range')=='bytes=3-5':body=b'def';status=206;headers={'Content-Length':'3','Content-Range':'bytes 3-5/10'}
        return ContentResponse(body,status,headers)
    def close(self):
        with type(self).closed_condition:
            type(self).closed+=1;type(self).closed_condition.notify_all()

class ProxyTests(unittest.TestCase):
    def setUp(self):
        Remote.calls=[];Remote.closed=0;self.links=[];parent=self
        class Client:
            def file_link(self,fileid):
                parent.links.append(fileid)
                return {'url':'https://c1.pcloud.com/fresh-'+str(len(parent.links)),'expires':9999999999}
        class Cloud:
            def config(self):return {'host':'api.pcloud.com','userid':1}
            client_factory=lambda self,config:Client()
        class Library:
            cloud=Cloud()
            def _recording(self,recording):return Client(),{'parts':[{'fileid':77,'size':10}]},[]
        self.library=Library();self.proxy=CloudPlaybackProxy(self.library,Remote)
        self.url=self.proxy.urls('recording')[0]
    def tearDown(self):self.proxy.close()
    def request(self,url=None,method='GET',headers=None):
        from urllib.parse import urlsplit
        parts=urlsplit(url or self.url);connection=http.client.HTTPConnection('127.0.0.1',self.proxy.server.server_port,timeout=3)
        try:
            connection.request(method,parts.path,headers=headers or {})
            response=connection.getresponse();return response.status,response.read(),dict(response.getheaders())
        finally:connection.close()
    def test_link_refreshed_for_each_part_read_and_seek_with_no_cloud_url_in_kodi_path(self):
        self.assertIn('127.0.0.1',self.url);self.assertNotIn('pcloud',self.url)
        status,body,headers=self.request();self.assertEqual((status,body),(200,b'abcdefghij'))
        status,body,headers=self.request(headers={'Range':'bytes=3-5'})
        self.assertEqual((status,body),(206,b'def'));self.assertEqual(headers['Content-Range'],'bytes 3-5/10')
        self.assertEqual(self.links,[77,77]);self.assertNotEqual(Remote.calls[0][1],Remote.calls[1][1])
        with Remote.closed_condition:
            self.assertTrue(Remote.closed_condition.wait_for(lambda:Remote.closed==2,timeout=1))
    def test_cloud_hls_manifest_has_actual_durations_and_no_ephemeral_remote_links(self):
        self.library._recording=lambda ident:(None,{'parts':[{'fileid':77,'size':10,'duration':14.5},{'fileid':78,'size':10,'duration':13.3}]},[])
        self.url=self.proxy.manifest_url('recording')
        status,body,headers=self.request()
        self.assertEqual(status,200);self.assertEqual(headers['Content-Type'],'application/vnd.apple.mpegurl')
        text=body.decode();self.assertIn('#EXT-X-TARGETDURATION:15',text)
        self.assertIn('#EXTINF:14.500,',text);self.assertIn('#EXTINF:13.300,',text)
        self.assertIn('#EXT-X-DISCONTINUITY',text);self.assertIn('#EXT-X-ENDLIST',text)
        self.assertNotIn('pcloud.com',text);self.assertEqual(self.links,[])

    def test_invalid_range_host_and_revoked_session_do_not_reach_pcloud(self):
        self.assertEqual(self.request(headers={'Range':'bytes=0-1,4-5'})[0],416)
        self.assertEqual(self.request(headers={'Host':'attacker.example'})[0],403)
        self.proxy.clear();self.assertEqual(self.request()[0],404);self.assertEqual(self.links,[])
    def test_account_change_revokes_existing_capability_urls(self):
        self.library.cloud.config=lambda:{'host':'api.pcloud.com','userid':2}
        self.assertEqual(self.request()[0],403);self.assertEqual(self.links,[])
    def test_new_selection_revokes_old_urls_and_head_has_no_body(self):
        self.proxy.urls('next');self.assertEqual(self.request()[0],404)
        self.url=self.proxy.urls('recording')[0]
        status,body,headers=self.request(method='HEAD')
        self.assertEqual(status,200);self.assertEqual(body,b'');self.assertEqual(headers['Content-Length'],'10')

    def test_stopping_selection_remains_readable_until_retired_without_revoking_next_selection(self):
        stopping=self.proxy.session_ids();next_url=self.proxy.urls('next',retain=True)[0]
        self.assertEqual(self.request(method='HEAD')[0],200)
        self.assertEqual(self.request(next_url,method='HEAD')[0],200)
        self.proxy.clear(stopping)
        self.assertEqual(self.request(method='HEAD')[0],404)
        self.assertEqual(self.request(next_url,method='HEAD')[0],200)

if __name__=='__main__':unittest.main()
