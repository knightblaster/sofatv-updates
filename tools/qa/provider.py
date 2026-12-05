#!/usr/bin/env python3
"""Loopback-only synthetic Xtream fixture; supplies no real broadcast content."""
from pathlib import Path
import argparse,json,sys,threading,time,xml.sax.saxutils as xml
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from urllib.parse import urlsplit,parse_qs
if __package__ in (None,''):sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from tools.qa.bridge import marker
from tools.qa.fixtures import SOURCE,Store


def server(work,media=None):
    work=marker(work);prepared=json.loads((work/'prepare-result.json').read_text());fixture=json.loads((work/'fixture.json').read_text())
    store=Store(Path(prepared['runtime'])/'userdata/addon_data/script.sofatv')
    media=Path(media).resolve() if media else None
    if media and (not media.is_file() or media.stat().st_size>32*1024*1024):raise ValueError('Use a synthetic TS clip of at most 32 MiB.')
    lock=threading.Lock();stats={'active':0,'peak':0,'opened':0}
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def reply(self,value,kind='application/json',status=200):
            blob=value if isinstance(value,bytes) else json.dumps(value,ensure_ascii=False).encode()
            self.send_response(status);self.send_header('Content-Type',kind);self.send_header('Content-Length',str(len(blob)));self.end_headers()
            try:self.wfile.write(blob)
            except (BrokenPipeError,ConnectionResetError):pass
        def do_GET(self):
            path=urlsplit(self.path);query=parse_qs(path.query)
            current=json.loads((work/'fixture.json').read_text())
            if path.path=='/stats':
                with lock:result=dict(stats)
                self.reply(result);return
            if current['scenario'] in ('offline','error'):
                self.reply({'error':'Synthetic unavailable source'},status=503);return
            if path.path=='/player_api.php':
                if query.get('username')!=['qa'] or query.get('password')!=['qa']:value={'user_info':{'auth':0}}
                elif query.get('action')==['get_live_categories']:
                    with store.connect() as db:value=[{'category_id':r['id'],'category_name':r['name']} for r in db.execute('SELECT * FROM categories ORDER BY id')]
                elif query.get('action')==['get_live_streams']:
                    with store.connect() as db:value=[{'stream_id':r['id'],'name':r['name'],'category_id':r['category'],'epg_channel_id':r['epg_id']} for r in db.execute('SELECT * FROM channels ORDER BY num')]
                else:value={'user_info':{'auth':1,'status':'Active'}}
                self.reply(value);return
            if path.path=='/xmltv.php':
                def stamp(t):return time.strftime('%Y%m%d%H%M%S +0000',time.gmtime(t))
                parts=['<tv>']
                with store.connect() as db:
                    for row in db.execute('SELECT p.*,m.episode_id,m.is_new,m.category FROM programmes p LEFT JOIN programme_metadata m ON m.channel=p.channel AND m.start=p.start ORDER BY p.channel,p.start'):
                        parts.append('<programme channel="'+xml.escape(row['channel'],{'"':'&quot;'})+'" start="'+stamp(row['start'])+'" stop="'+stamp(row['stop'])+'"><title>'+xml.escape(row['title'])+'</title><desc>'+xml.escape(row['description'])+'</desc>'+('<episode-num system="xmltv_ns">'+xml.escape(row['episode_id'])+'</episode-num>' if row['episode_id'] else '')+('<category>'+xml.escape(row['category'])+'</category>' if row['category'] else '')+('<new/>' if row['is_new'] else '')+'</programme>')
                parts.append('</tv>');self.reply(''.join(parts).encode(),'application/xml');return
            if path.path.startswith('/live/qa/qa/'):
                if not media:self.reply({'error':'No synthetic test clip configured'},status=404);return
                with lock:
                    if stats['active']>=4:self.reply({'error':'Synthetic connection budget'},status=503);return
                    stats['active']+=1;stats['opened']+=1;stats['peak']=max(stats['peak'],stats['active'])
                self.send_response(200);self.send_header('Content-Type','video/mp2t');self.end_headers()
                try:
                    while True:
                        with media.open('rb') as source:
                            while block:=source.read(188*256):self.wfile.write(block);self.wfile.flush();time.sleep(.03)
                except (BrokenPipeError,ConnectionResetError):pass
                finally:
                    with lock:stats['active']-=1
                return
            self.reply({'error':'Synthetic endpoint not found'},status=404)
    service=ThreadingHTTPServer(('127.0.0.1',fixture['port']),Handler);service.daemon_threads=True
    return service


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--work',required=True);p.add_argument('--media');args=p.parse_args()
    instance=server(args.work,args.media);print('Synthetic loopback fixture ready.',flush=True)
    try:instance.serve_forever()
    except KeyboardInterrupt:pass
    finally:instance.server_close()
