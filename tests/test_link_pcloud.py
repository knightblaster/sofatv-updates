import contextlib
import http.client
import io
import json
from pathlib import Path
import re
import sys
import tempfile
import threading
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from link_pcloud import LinkError,device_origin,load_credentials,link_device,make_server

SECRET='private-token-that-must-never-reach-a-page'
CONFIG={'host':'eapi.pcloud.com','token':SECRET,'token_type':'auth'}


class Response(io.BytesIO):
    def __init__(self,status=200,body=b'{"ok":true}'):
        super().__init__(body);self.status=status


class Connection:
    def __init__(self,response=None,error=None):
        self.response=response or Response();self.error=error;self.request_args=None;self.closed=False
    def request(self,*args):
        self.request_args=args
        if self.error:raise self.error
    def getresponse(self):return self.response
    def close(self):self.closed=True


@contextlib.contextmanager
def bridge(linker):
    server=make_server(CONFIG,linker=linker)
    worker=threading.Thread(target=server.serve_forever,kwargs={'poll_interval':.01},daemon=True)
    worker.start()
    try:yield server
    finally:
        server.shutdown();server.server_close();worker.join(2)


def request(server,method,path='/',body=None,headers=None):
    connection=http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=3)
    try:
        connection.request(method,path,body,headers or {})
        response=connection.getresponse();return response.status,response.read()
    finally:connection.close()


class LinkTests(unittest.TestCase):
    def test_only_literal_private_pi_addresses_are_allowed(self):
        self.assertEqual(device_origin('192.168.1.50'),'http://192.168.1.50:8765')
        self.assertEqual(device_origin('http://10.0.0.8:8765/'),'http://10.0.0.8:8765')
        for address in ('https://192.168.1.50','http://8.8.8.8','example.com','localhost',
                        'http://127.0.0.1:8765','http://169.254.1.2:8765','http://192.168.1.50:80',
                        'http://username:secret@192.168.1.50','http://192.168.1.50/anything',
                        'http://192.168.1.50?token=secret','http://192.168.1.50#secret','http://[::1]'):
            with self.subTest(address=address),self.assertRaises(LinkError):device_origin(address)
        self.assertEqual(device_origin('127.0.0.1',allow_loopback=True),'http://127.0.0.1:8765')

    def test_credentials_loaded_without_extra_fields_or_leaking_errors(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'credentials.json'
            path.write_text(json.dumps(dict(CONFIG,email='not-for-device@example.test',userid=123)))
            self.assertEqual(load_credentials(path),CONFIG)
            path.write_text(json.dumps(dict(CONFIG,host='attacker.example/'+SECRET)))
            with self.assertRaises(LinkError) as caught:load_credentials(path)
            self.assertNotIn(SECRET,str(caught.exception))

    def test_direct_link_uses_exact_origin_and_json_post_without_redirects(self):
        connection=Connection();destinations=[]
        def factory(host,port,timeout):destinations.append((host,port,timeout));return connection
        self.assertIsNone(link_device('192.168.1.50','123456',CONFIG,factory))
        self.assertEqual(destinations,[('192.168.1.50',8765,20)])
        method,path,body,headers=connection.request_args
        self.assertEqual((method,path),('POST','/api/cloud'))
        self.assertEqual(json.loads(body),dict(CONFIG,code='123456'))
        self.assertEqual(headers['Origin'],'http://192.168.1.50:8765')
        self.assertTrue(connection.closed)
        for response in (Response(302,b'location='+SECRET.encode()),Response(400,SECRET.encode()),Response(200,SECRET.encode())):
            failing=Connection(response)
            with self.assertRaises(LinkError) as caught:link_device('192.168.1.50','123456',CONFIG,lambda *a,**k:failing)
            self.assertNotIn(SECRET,str(caught.exception))

    def test_network_exception_never_exposes_token(self):
        connection=Connection(error=OSError(SECRET))
        with self.assertRaises(LinkError) as caught:link_device('192.168.1.50','123456',CONFIG,lambda *a,**k:connection)
        self.assertNotIn(SECRET,str(caught.exception))

    def test_local_page_and_csrf_checks_keep_credentials_server_side(self):
        calls=[]
        with bridge(lambda *args:calls.append(args)) as server:
            status,page=request(server,'GET')
            self.assertEqual(status,200);self.assertNotIn(SECRET.encode(),page)
            nonce=re.search(rb'nonce="([A-Za-z0-9_-]+)"',page).group(1).decode()
            body=json.dumps({'device':'192.168.1.50','code':'123456','nonce':nonce})
            origin='http://127.0.0.1:'+str(server.server_port)
            headers={'Content-Type':'application/json','Origin':origin}
            for overrides in ({'Origin':'http://evil.example'},{'Host':'evil.example'},{}):
                bad_body=body if overrides else json.dumps({'device':'192.168.1.50','code':'123456','nonce':'wrong'})
                status,result=request(server,'POST','/link',bad_body,dict(headers,**overrides))
                self.assertEqual(status,403);self.assertNotIn(SECRET.encode(),result)
            status,result=request(server,'POST','/link',body,headers)
            self.assertEqual(status,200);self.assertNotIn(SECRET.encode(),result)
            self.assertEqual(calls,[('http://192.168.1.50:8765','123456',CONFIG)])

    def test_local_bridge_rejects_oversized_requests_and_hides_linker_errors(self):
        def fail(*args):raise OSError(SECRET)
        with bridge(fail) as server:
            _,page=request(server,'GET')
            nonce=re.search(rb'nonce="([A-Za-z0-9_-]+)"',page).group(1).decode()
            headers={'Content-Type':'application/json','Origin':'http://127.0.0.1:'+str(server.server_port)}
            status,_=request(server,'POST','/link','x'*4097,headers)
            self.assertEqual(status,413)
            body=json.dumps({'device':'192.168.1.50','code':'123456','nonce':nonce})
            status,result=request(server,'POST','/link',body,headers)
            self.assertEqual(status,400);self.assertNotIn(SECRET.encode(),result)


if __name__=='__main__':
    unittest.main()
