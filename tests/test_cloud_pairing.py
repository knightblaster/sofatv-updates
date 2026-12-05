"""Exercise the optional cloud-link endpoint over an actual loopback socket."""
import http.client
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'addons/script.sofatv'))
from resources.lib.core import Store, ProviderError
from resources.lib.pairing import PairingGate, make_server

TOKEN='synthetic-token-that-must-never-be-returned'


class CloudPairingTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.store=Store(self.root/'profile');self.gate=PairingGate();self.code=self.gate.arm()
        self.page=self.root/'index.html';self.page.write_text('<h1>Local setup</h1>')
        self.linked=[];self.callback=self.linked.append
        self.server=None;self.thread=None
        self.start_server(lambda values:self.callback(values))

    def start_server(self,on_cloud):
        if self.server:
            self.server.shutdown();self.server.server_close();self.thread.join()
        class Auth:
            def __init__(self,values):pass
            def authenticate(self):return {'auth':1}
        self.server=make_server(('127.0.0.1',0),self.store,self.gate,self.page,
                                self.store.save_config,Auth,on_cloud=on_cloud)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.base='http://127.0.0.1:%d'%self.server.server_port

    def tearDown(self):
        self.server.shutdown();self.server.server_close();self.thread.join();self.temp.cleanup()

    def request(self,path='/api/cloud',values=None,headers=None,method='POST',raw=None):
        if values is None:values={'code':self.code,'host':'api.pcloud.com','token':TOKEN,'token_type':'auth'}
        body=json.dumps(values).encode() if raw is None else raw
        request_headers={'Content-Type':'application/json'}
        request_headers.update(headers or {})
        connection=http.client.HTTPConnection('127.0.0.1',self.server.server_port,timeout=3)
        try:
            connection.request(method,path,body if method=='POST' else None,request_headers)
            response=connection.getresponse();data=response.read()
            return response.status,data,dict(response.getheaders())
        finally:connection.close()

    def test_pin_is_required_and_success_consumes_pairing_window(self):
        status,data,_=self.request(values={'code':'wrong','host':'api.pcloud.com','token':TOKEN})
        self.assertEqual(status,403);self.assertEqual(self.linked,[])
        status,data,headers=self.request(headers={'Origin':self.base})
        self.assertEqual(status,200);self.assertEqual(json.loads(data),{'ok':True})
        self.assertEqual(self.linked,[{'host':'api.pcloud.com','token':TOKEN,'token_type':'auth'}])
        self.assertNotIn(TOKEN.encode(),data)
        self.assertEqual(headers['Cache-Control'],'no-store')
        self.assertFalse(self.gate.active())
        self.assertEqual(self.request()[0],403)

    def test_host_and_origin_must_match_literal_tv_address(self):
        cases=[{'Origin':'https://attacker.example'},
               {'Origin':'http://127.0.0.1:%d'%(self.server.server_port+1)},
               {'Host':'attacker.example:%d'%self.server.server_port},
               {'Host':'127.0.0.1:%d'%(self.server.server_port+1)}]
        for headers in cases:
            with self.subTest(headers=headers):self.assertEqual(self.request(headers=headers)[0],403)
        self.assertEqual(self.linked,[])
        self.assertTrue(self.gate.active())

    def test_expired_pairing_window_blocks_cloud_link(self):
        self.gate.close()
        self.assertEqual(self.request()[0],403)
        self.assertEqual(self.linked,[])

    def test_endpoint_is_optional_and_disconnect_endpoint_is_unsupported(self):
        self.assertEqual(self.request('/api/cloud/disconnect')[0],404)
        self.assertEqual(self.request('/api/disconnect')[0],404)
        self.assertEqual(self.linked,[])
        self.start_server(None)
        self.assertEqual(self.request()[0],404)
        self.assertEqual(self.linked,[])

    def test_no_get_api_can_read_back_token_or_configuration(self):
        self.assertEqual(self.request()[0],200)
        for path in ('/api/cloud','/api/cloud/config','/api/cloud/status','/api/setup','/pcloud.json'):
            with self.subTest(path=path):
                status,data,_=self.request(path,method='GET')
                self.assertEqual(status,404);self.assertNotIn(TOKEN.encode(),data)
        status,data,_=self.request('/',method='GET')
        self.assertEqual(status,200);self.assertNotIn(TOKEN.encode(),data)

    def test_request_validates_json_and_limits_payload_before_callback(self):
        self.assertEqual(self.request(headers={'Content-Type':'text/plain'})[0],415)
        self.assertEqual(self.request(raw=b'{broken')[0],400)
        self.assertEqual(self.request(raw=b'[]')[0],400)
        self.assertEqual(self.request(raw=b'x'*8193)[0],413)
        self.assertEqual(self.linked,[])

    def test_only_connection_fields_are_forwarded_to_cloud_callback(self):
        values={'code':self.code,'host':'eapi.pcloud.com','token':TOKEN,'token_type':'access_token',
                'enabled':False,'action':'disconnect','userid':999,'folder':'sensitive-folder'}
        self.assertEqual(self.request(values=values)[0],200)
        self.assertEqual(self.linked,[{'host':'eapi.pcloud.com','token':TOKEN,'token_type':'access_token'}])

    def test_callback_failure_never_returns_secret_or_consumes_code(self):
        for error_type in (RuntimeError,ValueError,ProviderError):
            def fail(values,error_type=error_type):
                raise error_type('An upstream error echoed '+values['token'])
            self.callback=fail
            status,data,_=self.request()
            with self.subTest(error_type=error_type):
                self.assertIn(status,(400,500))
                self.assertNotIn(TOKEN.encode(),data)
                self.assertTrue(self.gate.active())
        self.callback=self.linked.append
        self.assertEqual(self.request()[0],200)


if __name__=='__main__':unittest.main()
