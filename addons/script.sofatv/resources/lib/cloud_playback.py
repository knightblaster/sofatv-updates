"""Loopback-only cloud playback that refreshes expiring pCloud links per request.

Kodi receives opaque localhost part URLs, not provider tokens or remote signed
links. Range requests are forwarded unchanged for seeking without transcoding.
"""
import http.client
import math
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import re
import secrets
import threading
from urllib.parse import urlsplit

from .cloud import CHUNK, CloudError, identity


class CloudPlaybackProxy:
    def __init__(self, library, connection_factory=http.client.HTTPSConnection):
        self.library=library;self.factory=connection_factory
        self.sessions={};self.lock=threading.Lock();parent=self

        class Handler(BaseHTTPRequestHandler):
            def setup(self):
                super().setup();self.connection.settimeout(30)
            def log_message(self,*args):pass
            def fail(self,status):
                body=b'Cloud recording unavailable. Retry from the library.'
                self.send_response(status);self.send_header('Content-Type','text/plain')
                self.send_header('Content-Length',str(len(body)));self.send_header('Cache-Control','no-store')
                self.end_headers()
                if self.command!='HEAD':self.wfile.write(body)
            def do_HEAD(self):self.serve(False)
            def do_GET(self):self.serve(True)
            def serve(self,send_body):
                if self.headers.get('Host')!='127.0.0.1:'+str(self.server.server_port):return self.fail(403)
                playlist=re.fullmatch(r'/([a-f0-9]{48})/index\.m3u8',self.path)
                if playlist:
                    with parent.lock:session=parent.sessions.get(playlist.group(1))
                    config=parent.library.cloud.config()
                    if session is None:return self.fail(404)
                    if not config or identity(config)!=session['account']:return self.fail(403)
                    parts=session['parts'];target=max(1,math.ceil(max(float(part.get('duration',15)) for part in parts)))
                    lines=['#EXTM3U','#EXT-X-VERSION:3','#EXT-X-TARGETDURATION:'+str(target),'#EXT-X-MEDIA-SEQUENCE:0','#EXT-X-PLAYLIST-TYPE:VOD']
                    for number,part in enumerate(parts):
                        if number:lines.append('#EXT-X-DISCONTINUITY')
                        lines.extend(('#EXTINF:%.3f,'%float(part.get('duration',15)),'/%s/%d.ts'%(playlist.group(1),number)))
                    lines.append('#EXT-X-ENDLIST');body=('\n'.join(lines)+'\n').encode()
                    self.send_response(200);self.send_header('Content-Type','application/vnd.apple.mpegurl')
                    self.send_header('Content-Length',str(len(body)));self.send_header('Cache-Control','no-store');self.end_headers()
                    if send_body:self.wfile.write(body)
                    return
                match=re.fullmatch(r'/([a-f0-9]{48})/([0-9]{1,5})\.ts',self.path)
                if not match:return self.fail(404)
                with parent.lock:session=parent.sessions.get(match.group(1))
                number=int(match.group(2))
                if session is None or number>=len(session['parts']):return self.fail(404)
                config=parent.library.cloud.config()
                if not config or identity(config)!=session['account']:return self.fail(403)
                requested=self.headers.get('Range')
                if requested and not re.fullmatch(r'bytes=(?:[0-9]+-[0-9]*|-[0-9]+)',requested):return self.fail(416)
                connection=None;started=False
                try:
                    client=parent.library.cloud.client_factory(config)
                    link=client.file_link(session['parts'][number]['fileid'])
                    parsed=urlsplit(link['url'])
                    connection=parent.factory(parsed.hostname,timeout=15)
                    headers={'User-Agent':'SofaTV/1.0.0'}
                    if requested:headers['Range']=requested
                    connection.request(self.command,parsed.path+('?' + parsed.query if parsed.query else ''),headers=headers)
                    response=connection.getresponse()
                    if response.status not in (200,206,416) or (requested and response.status==200):raise CloudError('Invalid cloud range response.')
                    length=response.getheader('Content-Length')
                    if length is None or not length.isdecimal():raise CloudError('Cloud content length is missing.')
                    if int(length)>session['parts'][number]['size']:raise CloudError('Cloud file changed.')
                    content_range=response.getheader('Content-Range')
                    if response.status==206:
                        selected=re.fullmatch(r'bytes ([0-9]+)-([0-9]+)/([0-9]+)',content_range or '')
                        if not selected:raise CloudError('Invalid cloud range.')
                        first,last,total=map(int,selected.groups())
                        if total!=session['parts'][number]['size'] or last<first or last-first+1!=int(length):raise CloudError('Cloud range changed.')
                    elif response.status==200 and int(length)!=session['parts'][number]['size']:
                        raise CloudError('Cloud file changed.')
                    elif response.status==416:
                        return self.fail(416)
                    self.send_response(response.status);self.send_header('Content-Type','video/mp2t')
                    self.send_header('Content-Length',length);self.send_header('Accept-Ranges','bytes')
                    self.send_header('Cache-Control','no-store')
                    if content_range:self.send_header('Content-Range',content_range)
                    self.end_headers();started=True
                    if send_body:
                        remaining=int(length)
                        while remaining:
                            with parent.lock:still_active=match.group(1) in parent.sessions
                            current=parent.library.cloud.config()
                            if not still_active or not current or identity(current)!=session['account']:break
                            data=response.read(min(CHUNK,remaining))
                            if not data:break
                            self.wfile.write(data);remaining-=len(data)
                except (BrokenPipeError,ConnectionResetError,TimeoutError):pass
                except Exception:
                    if not started:
                        try:self.fail(502)
                        except OSError:pass
                finally:
                    if connection:connection.close()

        self.server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        self.server.daemon_threads=True
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True,name='SofaTV-cloud-playback')
        self.thread.start()

    def urls(self, recording, retain=False):
        config=self.library.cloud.config()
        if not config:raise CloudError('Connect pCloud first.')
        _,item,_=self.library._recording(recording)
        nonce=secrets.token_hex(24)
        with self.lock:
            # Normal selections revoke old capability URLs. During native
            # handover, the service retires the stopped selection explicitly.
            if not retain:self.sessions.clear()
            self.sessions[nonce]={'account':identity(config),'parts':item['parts']}
        return ['http://127.0.0.1:%d/%s/%d.ts'%(self.server.server_port,nonce,number) for number in range(len(item['parts']))]

    def manifest_url(self, recording, retain=False):
        first=self.urls(recording,retain=retain)[0]
        return first.rsplit('/',1)[0]+'/index.m3u8'

    def session_ids(self):
        with self.lock:return tuple(self.sessions)

    def clear(self, sessions=None):
        with self.lock:
            if sessions is None:self.sessions.clear()
            else:
                for nonce in sessions:self.sessions.pop(nonce,None)

    def close(self):
        self.clear();self.server.shutdown();self.server.server_close();self.thread.join(2)
