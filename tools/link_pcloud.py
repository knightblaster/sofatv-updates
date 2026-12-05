#!/usr/bin/env python3
"""Link a Pi to an existing private pCloud credential file without browser exposure.

Example: python3 tools/link_pcloud.py --credentials /private/pcloud-link.json
The temporary localhost page asks only for the Pi's LAN address and TV code.
"""
import argparse
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import http.client
import ipaddress
import json
from pathlib import Path
import re
import secrets
import stat
import threading
from urllib.parse import urlsplit
import webbrowser

HOSTS=('api.pcloud.com','eapi.pcloud.com')


class LinkError(Exception):
    """Fixed messages only: underlying network errors can contain credentials."""


def device_origin(value, allow_loopback=False):
    if not isinstance(value,str):
        raise LinkError('Enter the Pi address shown on the television.')
    candidate=value.strip()
    if '://' not in candidate:candidate='http://'+candidate
    try:
        parsed=urlsplit(candidate)
        ip=ipaddress.IPv4Address(parsed.hostname or '')
        if (parsed.scheme!='http' or parsed.username is not None or parsed.password is not None
            or parsed.path not in ('','/') or parsed.query or parsed.fragment
            or parsed.port not in (None,8765) or ip.is_unspecified or ip.is_link_local
            or ip.is_multicast or ip.is_reserved
            or (ip.is_loopback and not allow_loopback)
            or (not ip.is_loopback and not any(ip in net for net in (
                ipaddress.IPv4Network('10.0.0.0/8'),ipaddress.IPv4Network('172.16.0.0/12'),
                ipaddress.IPv4Network('192.168.0.0/16'))))):
            raise ValueError()
    except (ValueError,TypeError):
        raise LinkError('Use a private IPv4 address for this Pi, such as http://192.168.1.50:8765, without a path.') from None
    return 'http://'+str(ip)+':8765'


def load_credentials(path):
    try:
        path=Path(path)
        info=path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_size>8192:raise ValueError()
        value=json.loads(path.read_text())
        if not isinstance(value,dict):raise ValueError()
        host=value.get('host','api.pcloud.com')
        token=value.get('token','')
        token_type=value.get('token_type','access_token')
        if (host not in HOSTS or token_type not in ('access_token','auth')
            or not isinstance(token,str) or not 1<=len(token)<=4096
            or any(ord(c)<33 for c in token)):raise ValueError()
        return {'host':host,'token':token,'token_type':token_type}
    except (OSError,ValueError,TypeError,UnicodeError):
        raise LinkError('The private pCloud credential file could not be read or has invalid fields.') from None


def link_device(device, code, credentials, connection_factory=http.client.HTTPConnection,
                allow_loopback=False):
    origin=device_origin(device,allow_loopback)
    if not isinstance(code,str) or not re.fullmatch(r'[0-9]{6}',code):
        raise LinkError('Enter the six-digit setup code shown on the television.')
    connection=None
    try:
        # http.client does not follow redirects or use HTTP_PROXY environment variables.
        connection=connection_factory(urlsplit(origin).hostname,8765,timeout=20)
        payload=json.dumps(dict(credentials,code=code),separators=(',',':')).encode('utf-8')
        connection.request('POST','/api/cloud',payload,{
            'Content-Type':'application/json','Origin':origin,'Accept':'application/json',
            'User-Agent':'SofaTV-Local-Link/0.3.0'})
        response=connection.getresponse()
        raw=response.read(8193)
        if response.status==403:
            raise LinkError('The TV code is incorrect, expired or rate-limited. Open setup on the TV and try again.')
        if response.status!=200 or len(raw)>8192:
            raise LinkError('The Pi did not accept the pCloud link. Check its setup screen and try again.')
        result=json.loads(raw)
        if not isinstance(result,dict) or result.get('ok') is not True:
            raise LinkError('The Pi did not confirm the pCloud link. Try again from its setup screen.')
    except LinkError:raise
    except Exception:
        raise LinkError('Could not link this Pi. Check that it is online on the same home network.') from None
    finally:
        if connection:
            try:connection.close()
            except Exception:pass


def page(nonce, device=''):
    # Only the CSRF nonce and optional Pi address reach the browser. Never credentials.
    return ('''<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Link pCloud to SofaTV</title>
<style>body{font:19px/1.5 system-ui,sans-serif;max-width:680px;margin:60px auto;padding:0 22px;background:#101a20;color:#f2f0e9}h1{font-size:36px}label{display:block;margin:24px 0 7px}input,button{font:inherit;box-sizing:border-box;width:100%;padding:15px;border-radius:7px;border:1px solid #74868d}button{background:#d6ef91;color:#101a20;font-weight:700;margin-top:28px;cursor:pointer}small{color:#b9c6c9}#status{min-height:60px;margin-top:25px}</style>
<h1>Link pCloud to SofaTV</h1><p>Open pCloud setup on the TV. Enter the Pi's address and its six-digit setup code below.</p>
<form id="link"><label for="device">Pi address</label><input id="device" name="device" required autocomplete="off" placeholder="192.168.1.50" value="'''+escape(device,quote=True)+'''">
<label for="code">TV setup code</label><input id="code" name="code" required inputmode="numeric" pattern="[0-9]{6}" maxlength="6" autocomplete="off">
<button>Link this Pi to pCloud</button></form><p id="status" role="status" aria-live="polite"></p>
<small>Your pCloud credential stays in the local helper and is sent directly to this Pi. It is never put into this page. Use your trusted home network.</small>
<script nonce="'''+nonce+'''">const form=document.getElementById('link'),status=document.getElementById('status');form.addEventListener('submit',async(event)=>{event.preventDefault();const button=form.querySelector('button');button.disabled=true;status.textContent='Linking…';try{const response=await fetch('/link',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({device:form.device.value,code:form.code.value,nonce:'''+json.dumps(nonce)+'''})});const result=await response.json();status.textContent=result.message;if(result.ok)form.hidden=true;else button.disabled=false;}catch(error){status.textContent='The local helper could not be reached. Open it again and retry.';button.disabled=false;}});</script></html>''').encode('utf-8')


def make_server(credentials, device='', linker=link_device):
    nonce=secrets.token_urlsafe(32)
    content=page(nonce,device)
    lock=threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup();self.connection.settimeout(5)

        def log_message(self,*args):
            pass

        def valid_host(self):
            return self.headers.get('Host')=='127.0.0.1:'+str(self.server.server_port)

        def reply(self,status,value,html=False):
            body=value if html else json.dumps(value).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type','text/html; charset=utf-8' if html else 'application/json')
            self.send_header('Content-Length',str(len(body)))
            self.send_header('Cache-Control','no-store')
            self.send_header('X-Content-Type-Options','nosniff')
            self.send_header('Referrer-Policy','no-referrer')
            self.send_header('Content-Security-Policy',"default-src 'none'; style-src 'unsafe-inline'; script-src 'nonce-"+nonce+"'; connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
            self.end_headers();self.wfile.write(body)

        def do_GET(self):
            if not self.valid_host():return self.reply(403,{'ok':False,'message':'Use the localhost link printed by the helper.'})
            if self.path!='/':return self.reply(404,{'ok':False,'message':'Not found.'})
            self.reply(200,content,html=True)

        def do_POST(self):
            origin='http://127.0.0.1:'+str(self.server.server_port)
            if not self.valid_host() or self.headers.get('Origin')!=origin:
                return self.reply(403,{'ok':False,'message':'Use the local helper page to continue.'})
            if self.path!='/link':return self.reply(404,{'ok':False,'message':'Not found.'})
            if self.headers.get('Content-Type','').split(';')[0].strip()!='application/json':
                return self.reply(415,{'ok':False,'message':'Unsupported request.'})
            try:
                length=int(self.headers.get('Content-Length','0'))
                if not 1<=length<=4096:return self.reply(413,{'ok':False,'message':'Request too large or empty.'})
                values=json.loads(self.rfile.read(length))
                if not isinstance(values,dict) or not isinstance(values.get('nonce'),str) or not secrets.compare_digest(values['nonce'],nonce):
                    return self.reply(403,{'ok':False,'message':'Reload the helper page and retry.'})
                target=device_origin(values.get('device',''))
                code=values.get('code','')
                with lock:
                    linker(target,code,credentials)
            except LinkError as exc:
                return self.reply(400,{'ok':False,'message':str(exc)})
            except Exception:
                return self.reply(400,{'ok':False,'message':'The link could not be saved. Check the Pi address and TV code.'})
            self.reply(200,{'ok':True,'message':'pCloud is linked on the Pi. You can close this page.'})
            threading.Thread(target=self.server.shutdown,daemon=True).start()

    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    server.daemon_threads=True
    return server


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--credentials',required=True,help='Private JSON file with pCloud host, token and token_type')
    parser.add_argument('--device',default='',help='Pi private IPv4 address, optionally with http:// and :8765')
    parser.add_argument('--code',help='Optional six-digit TV code for direct command-line linking')
    parser.add_argument('--no-browser',action='store_true',help='Print the localhost link without opening a browser')
    args=parser.parse_args()
    try:
        credentials=load_credentials(args.credentials)
        device=device_origin(args.device) if args.device else ''
        if args.code is not None:
            if not device:raise LinkError('Use --device with --code.')
            link_device(device,args.code,credentials)
            print('pCloud is linked on the Pi.')
            return
        server=make_server(credentials,device)
        address='http://127.0.0.1:'+str(server.server_port)+'/'
        print('Open '+address+' to link this Pi. Press Ctrl+C to stop.')
        if not args.no_browser:webbrowser.open(address)
        try:server.serve_forever(poll_interval=.2)
        except KeyboardInterrupt:pass
        finally:server.server_close()
    except LinkError as exc:
        parser.exit(1,str(exc)+'\n')


if __name__=='__main__':
    main()
