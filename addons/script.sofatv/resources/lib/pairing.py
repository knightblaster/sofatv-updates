"""Short-lived LAN setup endpoint. No remote control or credential-read API."""
from collections import deque
import hashlib
import ipaddress
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import secrets
import threading
import time

from .core import ProviderError, validate_config


class PairingGate:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.RLock()
        self.code = ''
        self.deadline = 0
        self.attempts = deque()

    def arm(self, seconds=600):
        with self.lock:
            self.code = '%06d' % secrets.randbelow(1000000)
            self.deadline = self.clock()+seconds
            self.attempts.clear()
            return self.code

    def close(self):
        with self.lock:
            self.deadline = 0

    def active(self):
        with self.lock:
            return self.clock()<self.deadline

    def accept(self, code):
        with self.lock:
            now = self.clock()
            while self.attempts and self.attempts[0]<now-60:
                self.attempts.popleft()
            if now>=self.deadline or len(self.attempts)>=5:
                return False
            self.attempts.append(now)
            value=str(code)
            return len(value)==6 and value.isascii() and value.isdigit() and secrets.compare_digest(value,self.code)


def make_server(address, store, gate, web_file, on_config, auth_factory, on_cloud=None, companion=None):
    page = Path(web_file).read_bytes()
    companion_file=Path(web_file).with_name('companion.html')
    companion_page=companion_file.read_bytes() if companion is not None and companion_file.is_file() else None

    class Handler(BaseHTTPRequestHandler):
        server_version = 'SofaTV'
        sys_version = ''

        def setup(self):
            super().setup()
            self.connection.settimeout(15)

        def log_message(self, *args):
            pass  # Request bodies, URLs and provider credentials never enter this log.

        def reply(self, status, value, content_type='application/json; charset=utf-8', extra=None):
            data = value if isinstance(value,bytes) else json.dumps(value).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type',content_type)
            self.send_header('Content-Length',str(len(data)))
            self.send_header('Cache-Control','no-store')
            self.send_header('X-Content-Type-Options','nosniff')
            self.send_header('Referrer-Policy','no-referrer')
            self.send_header('Content-Security-Policy',"default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
            self.send_header('X-Frame-Options','DENY')
            for key,value in (extra or {}).items():self.send_header(key,value)
            self.end_headers()
            try:
                self.wfile.write(data)
            except (BrokenPipeError,ConnectionResetError):
                pass

        def valid_host(self):
            host = self.headers.get('Host','')
            # Setup uses a literal LAN address, preventing DNS rebinding via attacker hostnames.
            try:
                name, port = host.rsplit(':',1)
                ipaddress.IPv4Address(name)
                local=self.connection.getsockname()[0]
                return int(port)==self.server.server_port and name==local
            except (ValueError,TypeError):
                return False

        def do_GET(self):
            if not self.valid_host():
                return self.reply(403,{'error':'Use the address shown on your television.'})
            if len(self.path)>2048:return self.reply(414,{'error':'Request address is too long.'})
            if companion is not None and self.path in ('/companion','/companion/') and companion_page is not None:
                return self.reply(200,companion_page,'text/html; charset=utf-8')
            if companion is not None and self.path.startswith('/api/companion/'):
                status,value,extra=companion.dispatch('GET',self.path,self.headers,client=self.client_address[0])
                return self.reply(status,value,extra=extra)
            if self.path not in ('/','/index.html'):
                return self.reply(404,{'error':'Not found'})
            self.reply(200,page,'text/html; charset=utf-8')

        def do_POST(self):
            if companion is not None and self.path.startswith('/api/companion/'):
                if len(self.path)>2048:return self.reply(414,{'error':'Request address is too long.'})
                if not self.valid_host() or self.headers.get('Origin')!='http://'+self.headers.get('Host','') or self.headers.get('Sec-Fetch-Site','same-origin') not in ('same-origin','none'):
                    return self.reply(403,{'error':'Use the address shown on your television.'})
                if self.headers.get('Content-Type','').split(';')[0].strip()!='application/json':return self.reply(415,{'error':'Unsupported request'})
                try:
                    maximum=1024*1024 if self.path=='/api/companion/household/state' else 16384
                    if self.headers.get('Transfer-Encoding') or len(self.headers.get_all('Content-Length',[]))!=1:raise ValueError()
                    length=int(self.headers.get('Content-Length','0'))
                    if not 1<=length<=maximum:return self.reply(413,{'error':'Request is too large or empty.'})
                    values=json.loads(self.rfile.read(length))
                    if not isinstance(values,dict):raise ValueError()
                except (ValueError,UnicodeError,OSError):return self.reply(400,{'error':'Check the request and try again.'})
                status,value,extra=companion.dispatch('POST',self.path,self.headers,values,client=self.client_address[0])
                return self.reply(status,value,extra=extra)
            if self.path not in ('/api/setup','/api/cloud') or (self.path=='/api/cloud' and on_cloud is None):
                return self.reply(404,{'error':'Not found'})
            if not self.valid_host() or self.headers.get('Origin','http://'+self.headers.get('Host','')) != 'http://'+self.headers.get('Host',''):
                return self.reply(403,{'error':'Use the address shown on your television.'})
            if self.headers.get('Content-Type','').split(';')[0].strip() != 'application/json':
                return self.reply(415,{'error':'Unsupported request'})
            try:
                length = int(self.headers.get('Content-Length','0'))
                if not 1<=length<=8192:
                    return self.reply(413,{'error':'Request is too large or empty.'})
                values = json.loads(self.rfile.read(length))
                if not isinstance(values,dict):
                    raise ValueError()
            except (ValueError,UnicodeError,OSError):
                return self.reply(400,{'error':'Please check your details and try again.'})
            if not gate.accept(values.get('code','')):
                return self.reply(403,{'error':'The code is incorrect, expired, or temporarily rate-limited. Open Setup on the TV; after repeated attempts, wait a minute.'})
            # Serialize account changes and consume the pairing window only after validation.
            with self.server.config_lock:
                if not gate.active():
                    return self.reply(403,{'error':'Open Setup on the television to continue.'})
                try:
                    if self.path=='/api/cloud':
                        on_cloud({k:values[k] for k in ('host','token','token_type') if k in values})
                    else:
                        config = validate_config(values)
                        auth_factory(config).authenticate()
                        on_config(config)
                    gate.close()
                except (ValueError,ProviderError) as exc:
                    return self.reply(400,{'error':'Unable to link pCloud. Check the account connection and try again.' if self.path=='/api/cloud' else str(exc)})
                except Exception:
                    return self.reply(500,{'error':'Unable to save the account. Please try again.'})
            self.reply(200,{'ok':True})

    class BoundedServer(ThreadingHTTPServer):
        request_queue_size=8
        def __init__(self,*args,**kwargs):
            self.workers=threading.BoundedSemaphore(4)
            super().__init__(*args,**kwargs)
        def process_request(self,request,address):
            if not self.workers.acquire(blocking=False):
                self.shutdown_request(request);return
            try:super().process_request(request,address)
            except BaseException:self.workers.release();raise
        def process_request_thread(self,request,address):
            try:super().process_request_thread(request,address)
            finally:self.workers.release()
    server = BoundedServer(address,Handler)
    server.daemon_threads = True
    server.config_lock = threading.Lock()
    return server
