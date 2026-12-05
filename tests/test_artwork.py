import io
import os
from pathlib import Path
import struct
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import zlib

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'addons/script.sofatv'))
from resources.lib.core import Store
from resources.lib.artwork import Artwork, image_type, MAX_DOWNLOAD, _PinnedHTTP, _PinnedHTTPS


def png(width=1,height=1):
    def chunk(kind,payload):
        return struct.pack('>I',len(payload))+kind+payload+struct.pack('>I',zlib.crc32(kind+payload)&0xffffffff)
    return b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>II5B',width,height,8,2,0,0,0))+chunk(b'IDAT',zlib.compress(b'\0\0\0\0'))+chunk(b'IEND',b'')


class Response(io.BytesIO):
    def __init__(self,value,status=200,headers=None):
        super().__init__(value);self.status=status;self.headers={'Content-Length':str(len(value))} if headers is None else headers


class ArtworkTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.store=Store(Path(self.temp.name)/'profile')
        self.calls=[];self.addresses=[]
        def opened(url,addresses,timeout):
            self.calls.append(url);self.addresses.append(addresses);self.assertGreater(timeout,0);self.assertLessEqual(timeout,3)
            return Response(png())
        self.art=Artwork(self.store,opener=opened,resolver=lambda host:['8.8.8.8'])
    def tearDown(self):self.temp.cleanup()

    def test_cache_creates_atomic_private_bitmap_and_local_never_uses_network(self):
        url='https://images.example.test/logo?token=synthetic-secret'
        self.assertEqual(self.art.local(url),'');self.assertEqual(self.calls,[])
        cached=self.art.cache(url)
        self.assertTrue(cached.endswith('.png'));self.assertEqual(Path(cached).read_bytes(),png())
        self.assertEqual(os.stat(cached).st_mode&0o777,0o600)
        self.assertNotIn('synthetic-secret',cached);self.assertNotIn('images',Path(cached).name)
        self.assertEqual(self.addresses,[['8.8.8.8']])
        self.art.opener=lambda *a:(_ for _ in ()).throw(AssertionError('GUI fetched network'))
        self.art.resolver=lambda *a:(_ for _ in ()).throw(AssertionError('GUI resolved network'))
        self.assertEqual(self.art.local(url+'#ignored'),cached)
        self.assertEqual(self.art.cache(url),cached)
        self.assertEqual(list(self.art.root.glob('.download-*')),[])

    def test_rejects_credentials_local_addresses_and_non_http_before_fetch(self):
        for url in ('file:///etc/passwd','data:image/png;base64,AA','https://u:p@images.example.test/a',
                    'http://127.0.0.1/logo','http://192.168.1.1/a','http://169.254.169.254/a',
                    'http://[::1]/a','http://localhost/a','http://x.local/a','http://2130706433/a',
                    'http://images.example.test/\r\nHeader:x'):
            with self.subTest(url=url):self.assertEqual(self.art.cache(url),'')
        self.assertEqual(self.calls,[])

    def test_dns_private_mixed_or_rebound_redirect_is_not_contacted(self):
        self.art.resolver=lambda host:['8.8.8.8','10.0.0.1']
        self.assertEqual(self.art.cache('https://images.example.test/a'),'');self.assertEqual(self.calls,[])
        def resolver(host):return ['8.8.8.8'] if host=='safe.example.test' else ['127.0.0.1']
        self.art.resolver=resolver
        def redirect(url,addresses,timeout):
            self.calls.append(url);return Response(b'',302,{'Location':'https://rebound.example.test/private'})
        self.art.opener=redirect
        self.assertEqual(self.art.cache('https://safe.example.test/a'),'')
        self.assertEqual(self.calls,['https://safe.example.test/a'])

    def test_public_redirect_is_revalidated_and_https_downgrade_refused(self):
        calls=[]
        def opened(url,addresses,timeout):
            calls.append(url)
            return Response(b'',302,{'Location':'https://cdn.example.test/logo'}) if len(calls)==1 else Response(png())
        self.art.opener=opened
        self.assertTrue(self.art.cache('https://safe.example.test/logo'))
        self.assertEqual(len(calls),2)
        self.art.opener=lambda *a:Response(b'',302,{'Location':'http://cdn.example.test/logo'})
        self.assertEqual(self.art.cache('https://safe.example.test/other'),'')

    def test_rejects_html_svg_bad_png_crc_and_oversized_dimensions(self):
        for index,value in enumerate((b'<svg></svg>',b'<html>login</html>',png()[:-1]+b'X',png(4096,4096),b'\x89PNG\r\n\x1a\n')):
            self.art.opener=lambda *args,value=value:Response(value)
            self.assertEqual(self.art.cache('https://images.example.test/'+str(index)),'')
        self.assertEqual(list(self.art.root.glob('*.png')),[])

    def test_rejects_oversized_or_truncated_or_encoded_downloads(self):
        responses=[lambda:Response(b'x',headers={'Content-Length':str(MAX_DOWNLOAD+1)}),
                   lambda:Response(b'x'*(MAX_DOWNLOAD+1),headers={}),
                   lambda:Response(png(),headers={'Content-Length':str(len(png())+2)}),
                   lambda:Response(png(),headers={'Content-Encoding':'gzip'}),
                   lambda:Response(png(),status=403)]
        for index,factory in enumerate(responses):
            self.art.opener=lambda *args,factory=factory:factory()
            self.assertEqual(self.art.cache('https://images.example.test/'+str(index)),'')

    def test_image_headers_support_jpeg_and_webp_with_bounded_dimensions(self):
        sof=b'\xff\xc0'+struct.pack('>H',17)+b'\x08'+struct.pack('>HH',1,1)+b'\x03\x01\x11\x00\x02\x11\x00\x03\x11\x00'
        jpeg=b'\xff\xd8'+sof+b'\xff\xd9'
        self.assertEqual(image_type(jpeg),'jpg')
        payload=b'\0'*10
        webp=b'RIFF'+struct.pack('<I',22)+b'WEBPVP8X'+struct.pack('<I',10)+payload
        self.assertEqual(image_type(webp),'webp')
        animated=bytearray(webp);animated[20]=2
        with self.assertRaises(ValueError):image_type(bytes(animated))

    def test_cache_evicts_oldest_to_size_and_entry_count_limits(self):
        size=len(png());self.art.max_bytes=size*2
        urls=['https://images.example.test/'+str(i) for i in range(3)]
        first=self.art.cache(urls[0]);os.utime(first,(1,1))
        self.assertTrue(self.art.cache(urls[1]));self.assertTrue(self.art.cache(urls[2]))
        self.assertEqual(self.art.local(urls[0]),'')
        self.assertLessEqual(sum(p.stat().st_size for p in self.art.root.glob('*.png')),size*2)
        with patch('resources.lib.artwork.MAX_FILES',1):self.art.cleanup()
        self.assertEqual(len(list(self.art.root.glob('*.png'))),1)

    def test_warm_deduplicates_and_stops_when_tv_becomes_busy(self):
        urls=['https://images.example.test/a','https://images.example.test/a','https://images.example.test/b']
        result=self.art.warm(urls,allowed=lambda:len(self.calls)<1,limit=30)
        self.assertEqual(result['cached'],1);self.assertEqual(len(self.calls),1)
        self.assertEqual(self.art.warm(urls,allowed=lambda:False)['cached'],0)
        self.assertEqual(self.art.warm(['https://images.example.test/c'],limit=0)['cached'],0)

    def test_failed_download_has_negative_cache_and_never_exposes_error(self):
        def failed(*args):self.calls.append(True);raise OSError('synthetic-secret http://private.example')
        self.art.opener=failed;url='https://images.example.test/bad'
        self.assertEqual(self.art.cache(url),'');self.assertEqual(self.art.cache(url),'')
        self.assertEqual(len(self.calls),1)
        self.assertEqual(list(self.art.root.iterdir()),[])

    def test_dns_timeout_is_bounded_and_does_not_contact_unresolved_host(self):
        release=threading.Event()
        self.art.resolver=lambda host:(release.wait(1),['8.8.8.8'])[1]
        try:
            with patch('resources.lib.artwork.TIMEOUT',.02):self.assertEqual(self.art.cache('https://slow.example.test/a'),'')
            self.assertEqual(self.calls,[])
        finally:release.set()

    def test_pinned_http_connects_to_resolved_ip_instead_of_hostname(self):
        class Socket:
            def close(self):pass
        with patch('resources.lib.artwork.socket.create_connection',return_value=Socket()) as connect:
            connection=_PinnedHTTP('images.example.test',8080,'8.8.8.8',3)
            connection.connect();self.assertEqual(connect.call_args.args[0],('8.8.8.8',8080));connection.close()

    def test_pinned_https_keeps_hostname_certificate_validation(self):
        class Socket:
            def settimeout(self,value):pass
            def close(self):pass
        raw=Socket()
        with patch('resources.lib.artwork.socket.create_connection',return_value=raw) as connect, \
             patch('resources.lib.artwork.ssl.create_default_context') as context:
            context.return_value.wrap_socket.return_value=raw
            connection=_PinnedHTTPS('images.example.test',443,'8.8.8.8',3);connection.connect()
            self.assertEqual(connect.call_args.args[0],('8.8.8.8',443))
            context.return_value.wrap_socket.assert_called_once_with(raw,server_hostname='images.example.test')
            connection.close()



if __name__=='__main__':unittest.main()
