"""Bounded background artwork cache; the TV thread calls local(), never cache().

Only public HTTP(S) image hosts are fetched. DNS addresses are validated and
connections are pinned to one validated address (TLS still checks the hostname).
Private-network provider logos are deliberately omitted rather than exposing
local services to arbitrary playlist/guide URLs. Nothing logs artwork URLs.
"""
import hashlib
import http.client
import ipaddress
import os
from pathlib import Path
import socket
import ssl
import struct
import tempfile
import threading
import time
from urllib.parse import urljoin, urlsplit, urlunsplit
import zlib

MAX_DOWNLOAD=512*1024
MAX_CACHE=100*1024*1024
MAX_FILES=2000
MAX_DIMENSION=2048
MAX_PIXELS=4*1024*1024
TIMEOUT=3.0
_LOCK=threading.RLock()
_DNS_SLOTS=threading.BoundedSemaphore(4)


def _url(value):
    if not isinstance(value,str) or not value or len(value)>4096 or any(ord(c)<33 for c in value):raise ValueError()
    parsed=urlsplit(value)
    host=parsed.hostname
    if (parsed.scheme not in ('http','https') or not host or parsed.username is not None
        or parsed.password is not None or '%' in host):raise ValueError()
    host=host.encode('idna').decode('ascii').lower().rstrip('.')
    if host=='localhost' or host.endswith(('.localhost','.local','.internal','.lan','.home')):raise ValueError()
    try:
        literal=ipaddress.ip_address(host)
        if not literal.is_global:raise ValueError()
    except ValueError:
        # Distinguish an invalid/private literal from an ordinary DNS name.
        if ':' in host or host.replace('.','').isdigit() or '.' not in host:raise
    port=parsed.port or (443 if parsed.scheme=='https' else 80)
    if not 1<=port<=65535:raise ValueError()
    display='['+host+']' if ':' in host else host
    netloc=display if port==(443 if parsed.scheme=='https' else 80) else display+':'+str(port)
    return urlunsplit((parsed.scheme,netloc,parsed.path or '/',parsed.query,'')),host,port


def _system_resolver(host):
    return list(dict.fromkeys(value[4][0] for value in socket.getaddrinfo(host,None,type=socket.SOCK_STREAM)))


def _resolve(host,resolver,deadline):
    # getaddrinfo itself has no Python timeout; isolate it behind a bounded daemon.
    remaining=deadline-time.monotonic()
    if remaining<=0 or not _DNS_SLOTS.acquire(timeout=remaining):raise ValueError()
    ready=threading.Event();result=[]
    def worker():
        try:result.extend(resolver(host))
        except Exception:pass
        finally:_DNS_SLOTS.release();ready.set()
    threading.Thread(target=worker,daemon=True,name='SofaTV-artwork-DNS').start()
    if not ready.wait(max(0,deadline-time.monotonic())) or not result:raise ValueError()
    addresses=[]
    for value in result:
        address=ipaddress.ip_address(value)
        if not address.is_global:raise ValueError()
        addresses.append(str(address))
    return addresses


class _PinnedHTTP(http.client.HTTPConnection):
    def __init__(self,host,port,address,timeout):
        super().__init__(host,port,timeout=timeout);self.address=address;self.deadline=time.monotonic()+timeout
    def connect(self):
        remaining=self.deadline-time.monotonic()
        if remaining<=0:raise ValueError()
        self.sock=socket.create_connection((self.address,self.port),remaining)


class _PinnedHTTPS(_PinnedHTTP):
    def connect(self):
        remaining=self.deadline-time.monotonic()
        if remaining<=0:raise ValueError()
        raw=socket.create_connection((self.address,self.port),remaining)
        try:
            remaining=self.deadline-time.monotonic()
            if remaining<=0:raise ValueError()
            raw.settimeout(remaining)
            self.sock=ssl.create_default_context().wrap_socket(raw,server_hostname=self.host)
        except BaseException:raw.close();raise


def _open(url,addresses,timeout):
    parsed=urlsplit(url);connection=None
    try:
        factory=_PinnedHTTPS if parsed.scheme=='https' else _PinnedHTTP
        connection=factory(parsed.hostname,parsed.port or (443 if parsed.scheme=='https' else 80),addresses[0],timeout)
        path=urlunsplit(('','',parsed.path or '/',parsed.query,''))
        connection.request('GET',path,headers={'User-Agent':'SofaTV-Artwork/1','Accept':'image/png,image/jpeg,image/webp',
                           'Accept-Encoding':'identity','Connection':'close'})
        remaining=connection.deadline-time.monotonic()
        if remaining<=0:raise ValueError()
        connection.sock.settimeout(remaining)
        response=connection.getresponse();response._sofatv_connection=connection
        return response
    except BaseException:
        if connection:connection.close()
        raise


def _dimensions(width,height):
    if not (1<=width<=MAX_DIMENSION and 1<=height<=MAX_DIMENSION and width*height<=MAX_PIXELS):raise ValueError()


def image_type(data):
    """Validate container signatures and bounded dimensions; never accept SVG/HTML."""
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        offset=8;seen_header=False;seen_data=False;ended=False
        while offset+12<=len(data):
            length=int.from_bytes(data[offset:offset+4],'big');kind=data[offset+4:offset+8]
            if length>MAX_DOWNLOAD or offset+12+length>len(data):raise ValueError()
            payload=data[offset+8:offset+8+length]
            crc=int.from_bytes(data[offset+8+length:offset+12+length],'big')
            if zlib.crc32(kind+payload)&0xffffffff!=crc:raise ValueError()
            if not seen_header:
                if kind!=b'IHDR' or length!=13:raise ValueError()
                _dimensions(*struct.unpack('>II',payload[:8]));seen_header=True
            elif kind==b'IHDR':raise ValueError()
            if kind in (b'acTL',b'fcTL',b'fdAT'):raise ValueError()
            if kind==b'IDAT':seen_data=True
            if kind==b'IEND':
                if length or offset+12!=len(data):raise ValueError()
                ended=True;break
            offset+=12+length
        if not seen_header or not seen_data or not ended:raise ValueError()
        return 'png'
    if data.startswith(b'\xff\xd8') and data.endswith(b'\xff\xd9'):
        offset=2;found=False
        while offset+4<=len(data):
            if data[offset]!=255:raise ValueError()
            while offset<len(data) and data[offset]==255:offset+=1
            if offset>=len(data):raise ValueError()
            marker=data[offset];offset+=1
            if marker in (0xd9,0xda):break
            if marker in range(0xd0,0xd8) or marker==0x01:continue
            if offset+2>len(data):raise ValueError()
            length=int.from_bytes(data[offset:offset+2],'big')
            if length<2 or offset+length>len(data):raise ValueError()
            if marker in (0xc0,0xc1,0xc2,0xc3,0xc5,0xc6,0xc7,0xc9,0xca,0xcb,0xcd,0xce,0xcf):
                if length<8:raise ValueError()
                height,width=struct.unpack('>HH',data[offset+3:offset+7]);_dimensions(width,height);found=True
            offset+=length
        if not found:raise ValueError()
        return 'jpg'
    if len(data)>=30 and data[:4]==b'RIFF' and data[8:12]==b'WEBP':
        if int.from_bytes(data[4:8],'little')+8!=len(data):raise ValueError()
        kind=data[12:16]
        if kind==b'VP8X':
            if data[20]&2:raise ValueError()  # No animated artwork decoding overhead.
            width=1+int.from_bytes(data[24:27],'little');height=1+int.from_bytes(data[27:30],'little')
        elif kind==b'VP8L' and data[20]==0x2f:
            width=1+(data[21]|((data[22]&63)<<8));height=1+((data[22]>>6)|(data[23]<<2)|((data[24]&15)<<10))
        elif kind==b'VP8 ' and data[23:26]==b'\x9d\x01\x2a':
            width=int.from_bytes(data[26:28],'little')&0x3fff;height=int.from_bytes(data[28:30],'little')&0x3fff
        else:raise ValueError()
        _dimensions(width,height);return 'webp'
    raise ValueError()


class Artwork:
    def __init__(self,store,opener=None,resolver=None,max_bytes=MAX_CACHE):
        self.root=store.directory/'artwork';self.root.mkdir(exist_ok=True,mode=0o700)
        self.opener=opener or _open;self.resolver=resolver or _system_resolver
        self.max_bytes=max(1,min(MAX_CACHE,int(max_bytes)));self.failed={}

    @staticmethod
    def _key(url):
        canonical,_,_=_url(url)
        return hashlib.sha256(canonical.encode()).hexdigest()

    def local(self,url):
        try:
            key=self._key(url)
            for kind in ('png','jpg','webp'):
                path=self.root/(key+'.'+kind)
                if path.is_file() and not path.is_symlink():return str(path)
        except (ValueError,TypeError,OSError,UnicodeError):pass
        return ''

    def _download(self,url):
        deadline=time.monotonic()+TIMEOUT
        for _ in range(4):
            url,host,_=_url(url);addresses=_resolve(host,self.resolver,deadline)
            response=None
            try:
                remaining=deadline-time.monotonic()
                if remaining<=0:raise ValueError()
                response=self.opener(url,addresses,remaining)
                status=response.status
                if status in (301,302,303,307,308):
                    location=response.headers.get('Location','')
                    if not location:raise ValueError()
                    destination=urljoin(url,location)
                    if urlsplit(url).scheme=='https' and urlsplit(destination).scheme!='https':raise ValueError()
                    url=destination;continue
                if status!=200:raise ValueError()
                length=response.headers.get('Content-Length')
                if length is not None and (int(length)<1 or int(length)>MAX_DOWNLOAD):raise ValueError()
                encoding=response.headers.get('Content-Encoding','identity').lower()
                if encoding not in ('','identity'):raise ValueError()
                chunks=[];size=0
                while True:
                    remaining=deadline-time.monotonic()
                    if remaining<=0:raise ValueError()
                    connection=getattr(response,'_sofatv_connection',None)
                    if connection and connection.sock:connection.sock.settimeout(remaining)
                    reader=getattr(response,'read1',response.read)
                    chunk=reader(min(64*1024,MAX_DOWNLOAD+1-size))
                    if not chunk:break
                    chunks.append(chunk);size+=len(chunk)
                    if size>MAX_DOWNLOAD:raise ValueError()
                value=b''.join(chunks)
                if length is not None and size!=int(length):raise ValueError()
                return value
            finally:
                if response:
                    response.close()
                    connection=getattr(response,'_sofatv_connection',None)
                    if connection:connection.close()
        raise ValueError()

    def cleanup(self):
        with _LOCK:
            entries=[]
            for path in self.root.iterdir():
                if path.is_symlink():continue
                if path.suffix not in ('.png','.jpg','.webp') or not path.is_file():continue
                value=path.stat();entries.append((value.st_mtime_ns,path,value.st_size))
            total=sum(e[2] for e in entries);count=len(entries)
            for _,path,size in sorted(entries):
                if total<=self.max_bytes and count<=MAX_FILES:break
                path.unlink(missing_ok=True);total-=size;count-=1
            return total

    def cache(self,url):
        cached=self.local(url)
        if cached:return cached
        temporary=None
        try:
            key=self._key(url)
            if self.failed.get(key,0)>time.monotonic():return ''
            data=self._download(url);kind=image_type(data)
            if len(data)>self.max_bytes:raise ValueError()
            with _LOCK:
                fd,name=tempfile.mkstemp(prefix='.download-',dir=self.root);temporary=Path(name)
                os.fchmod(fd,0o600)
                with os.fdopen(fd,'wb') as output:
                    output.write(data);output.flush();os.fsync(output.fileno())
                destination=self.root/(key+'.'+kind);os.replace(temporary,destination);temporary=None
                self.cleanup()
            return self.local(url)
        except Exception:
            try:
                key=self._key(url)
                if len(self.failed)>=MAX_FILES:self.failed.clear()
                self.failed[key]=time.monotonic()+900
            except (ValueError,TypeError,UnicodeError):pass
            return ''
        finally:
            if temporary:temporary.unlink(missing_ok=True)

    def warm(self,urls,allowed=lambda:True,limit=30):
        result={'cached':0,'failed':0,'skipped':0};seen=set()
        for url in urls:
            if len(seen)>=max(0,min(100,int(limit))) or not allowed():break
            try:key=self._key(url)
            except (ValueError,TypeError,UnicodeError):result['skipped']+=1;continue
            if key in seen:continue
            seen.add(key)
            if self.local(url):result['skipped']+=1
            elif self.cache(url):result['cached']+=1
            else:result['failed']+=1
        return result
