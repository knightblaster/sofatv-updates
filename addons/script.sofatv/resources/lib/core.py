"""Kodi-independent storage and provider adapter. No third-party runtime dependencies."""
import contextlib
import fcntl
import datetime as dt
import gzip
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import time
from urllib.parse import quote, urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

VERSION = '1.99.1'
MAX_JSON = 32 * 1024 * 1024
MAX_EPG = 64 * 1024 * 1024


class ProviderError(Exception):
    """A deliberately credential-free user-facing error."""


def clean_text(value, limit=240):
    # Kodi interprets square-bracket markup. Provider text must stay literal.
    return str(value or '').replace('[', '(').replace(']', ')').replace('\x00', '')[:limit]


def validate_config(values):
    if not isinstance(values, dict):
        raise ValueError('Please enter your provider details.')
    server = str(values.get('server', '')).strip().rstrip('/')
    if '://' not in server:
        server = 'http://' + server
    p = urlsplit(server)
    try:
        valid_port = p.port
    except ValueError:
        raise ValueError('The server port is invalid.') from None
    if (p.scheme not in ('http', 'https') or not p.hostname or p.username or p.password
            or p.query or p.fragment or any(ord(c) < 33 for c in server)
            or len(server) > 1000):
        raise ValueError('Use the provider server address, including its port if supplied.')
    path = p.path.rstrip('/')
    for suffix in ('/player_api.php', '/get.php', '/xmltv.php', '/c'):
        if path.endswith(suffix):
            path = path[:-len(suffix)]
            break
    result = {'server': urlunsplit((p.scheme, p.netloc, path, '', ''))}
    for field in ('username', 'password'):
        value = str(values.get(field, ''))
        if not value or len(value) > 512 or any(ord(c) < 32 for c in value):
            raise ValueError('Please enter a valid %s.' % field)
        result[field] = value
    result['format'] = values.get('format', 'ts')
    if result['format'] not in ('ts', 'm3u8'):
        raise ValueError('Choose MPEG-TS or HLS.')
    return result


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(dir=str(path.parent), prefix='.write-')
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(value, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


class Store:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.database = self.directory / 'catalog.sqlite'
        self.config_file = self.directory / 'provider.json'
        with (self.directory/'.schema.lock').open('a+b') as schema_lock:
            fcntl.flock(schema_lock,fcntl.LOCK_EX)
            with self.connect() as db:
                db.executescript('''
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT);
                CREATE TABLE IF NOT EXISTS categories(id TEXT PRIMARY KEY,name TEXT);
                CREATE TABLE IF NOT EXISTS channels(
                    id TEXT PRIMARY KEY,name TEXT,category TEXT,epg_id TEXT,num INTEGER);
                CREATE INDEX IF NOT EXISTS channels_category ON channels(category,num);
                CREATE TABLE IF NOT EXISTS favourites(id TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS programmes(
                    channel TEXT,start INTEGER,stop INTEGER,title TEXT,description TEXT,
                    PRIMARY KEY(channel,start));
                CREATE INDEX IF NOT EXISTS programmes_time ON programmes(channel,stop,start);
                CREATE TABLE IF NOT EXISTS commands(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,kind TEXT,payload TEXT);
            ''')
            with self.connect() as db:
                db.execute('''CREATE TABLE IF NOT EXISTS programme_metadata(
                    channel TEXT,start INTEGER,episode_id TEXT,is_new INTEGER,category TEXT,
                    PRIMARY KEY(channel,start))''')
            with self.connect() as db:
                db.executescript('''CREATE TABLE IF NOT EXISTS channel_art(id TEXT PRIMARY KEY,icon TEXT);
                    CREATE TABLE IF NOT EXISTS programme_art(channel TEXT,start INTEGER,icon TEXT,PRIMARY KEY(channel,start));''')
        os.chmod(self.database, 0o600)

    @contextlib.contextmanager
    def connect(self):
        db = sqlite3.connect(str(self.database), timeout=5)
        db.row_factory = sqlite3.Row
        try:
            yield db
            db.commit()
        except BaseException as error:
            # Preserve the original extended SQLite error even if cleanup
            # also encounters a failing device. Never replay the transaction.
            for cleanup in (db.rollback, db.close):
                try:
                    cleanup()
                except sqlite3.Error as secondary:
                    if hasattr(error, 'add_note'):
                        error.add_note('SQLite cleanup: ' + getattr(secondary, 'sqlite_errorname', 'unknown'))
            raise
        else:
            db.close()

    @contextlib.contextmanager
    def catalog_session(self):
        """Keep one idle WAL connection for the lifetime of the service.

        Without it, the last short operation can tear down the WAL and shared
        memory while the dashboard and service are opening new connections.
        Materialize the read completely. A retained cursor/transaction would
        pin a snapshot and prevent checkpoint progress during long playback.
        No worker or UI callback shares this connection.
        """
        with self.connect() as keeper:
            keeper.execute('PRAGMA query_only=ON')
            keeper.execute('SELECT key FROM meta LIMIT 1').fetchall()
            yield

    def confirm_stopped(self):
        """Publish both fields in one commit after the native player closes."""
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES "
                       "('playing_recording',''),('playback_status','Stopped')")

    def config(self):
        try:
            return validate_config(json.loads(self.config_file.read_text(encoding='utf-8')))
        except (OSError, ValueError, TypeError):
            return None

    def save_config(self, values):
        config = validate_config(values)
        previous = self.config()
        # A different provider/account must never inherit another account's catalogue.
        changed = previous is None or any(previous[k] != config[k] for k in ('server','username','password'))
        if changed:
            with self.connect() as db:
                for table in ('categories','channels','programmes','favourites','commands','meta','channel_art','programme_art','programme_metadata'):
                    db.execute('DELETE FROM ' + table)
        atomic_json(self.config_file, config)
        self.command('refresh')

    def meta(self, key, default=''):
        # Only repeat a side-effect-free read after a short read or failed
        # shared-memory open. Never assume a profile is unrestricted on error.
        for attempt in range(2):
            try:
                with self.connect() as db:
                    row = db.execute('SELECT value FROM meta WHERE key=?', (key,)).fetchone()
                return row['value'] if row else default
            except sqlite3.OperationalError as exc:
                if attempt or getattr(exc, 'sqlite_errorname', '') not in (
                        'SQLITE_IOERR_SHORT_READ', 'SQLITE_IOERR_SHMOPEN'):
                    raise
                time.sleep(0.025)

    def set_meta(self, key, value):
        with self.connect() as db:
            db.execute('INSERT OR REPLACE INTO meta VALUES(?,?)', (key, str(value)))

    def command(self, kind, payload=''):
        if kind not in ('refresh','play','stop','pair','configure','play-recording','check-update','install-update','rollback-update','pair-cloud','record-now','timeshift-pause','go-live','previous-channel','play-cloud','download-cloud','delete-cloud','refresh-cloud-library','backup-settings','restore-settings','diagnostics','refresh-rules','timeshift-seek','apply-config','pair-companion','pair-household','sync-household','check-system-update','install-system-update','rollback-system-update','play-provider','refresh-provider-library','provider-series','play-catchup','household-pair','household-sync'):
            raise ValueError('Unknown command')
        with self.connect() as db:
            # Switching quickly should replace queued tuning requests, not play each one.
            if kind in ('play','stop','play-recording'):
                db.execute("DELETE FROM commands WHERE kind IN ('play','stop','play-recording')")
            if kind == 'refresh':
                db.execute("DELETE FROM commands WHERE kind='refresh'")
            if kind in ('install-update','rollback-update'):
                db.execute("DELETE FROM commands WHERE kind IN ('install-update','rollback-update')")
            elif kind in ('record-now','delete-cloud','download-cloud','restore-settings','refresh-cloud-library'):
                db.execute('DELETE FROM commands WHERE kind=? AND payload=?',(kind,str(payload)))
            db.execute('INSERT INTO commands(kind,payload) VALUES(?,?)', (kind,str(payload)))
        (self.directory/'command.wake').touch(mode=0o600)

    def take_commands(self):
        (self.directory/'command.wake').unlink(missing_ok=True)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            rows = db.execute('SELECT * FROM commands ORDER BY id').fetchall()
            db.execute('DELETE FROM commands')
        return [dict(r) for r in rows]

    def replace_catalog(self, categories, channels):
        if not channels:
            raise ProviderError('The provider returned no live channels. Your saved list was kept.')
        now = str(int(time.time()))
        with self.connect() as db:
            db.execute('DELETE FROM categories')
            db.executemany('INSERT OR REPLACE INTO categories VALUES(?,?)', categories)
            db.execute('DELETE FROM channels')
            db.executemany('INSERT OR REPLACE INTO channels VALUES(?,?,?,?,?)', channels)
            db.execute('INSERT OR REPLACE INTO meta VALUES(?,?)', ('catalog_updated',now))
            db.execute('INSERT OR REPLACE INTO meta VALUES(?,?)', ('status','Channels are ready'))
        self.set_meta('revision', time.time_ns())

    def set_channel_art(self, values):
        rows=[]
        for ident,address in values.items():
            try:
                url=urlsplit(str(address))
                if url.scheme in ('http','https') and url.hostname and not url.username and not url.password and len(str(address))<=2048:
                    rows.append((str(ident),str(address)))
            except ValueError:pass
        with self.connect() as db:
            db.execute('DELETE FROM channel_art');db.executemany('INSERT OR REPLACE INTO channel_art VALUES(?,?)',rows)

    def categories(self):
        with self.connect() as db:
            rows = db.execute('''SELECT categories.id,categories.name,COUNT(channels.id) AS count
                FROM categories JOIN channels ON channels.category=categories.id
                GROUP BY categories.id ORDER BY categories.name COLLATE NOCASE''').fetchall()
        return [dict(r) for r in rows]

    def count(self):
        with self.connect() as db:
            return db.execute('SELECT COUNT(*) FROM channels').fetchone()[0]

    def channels(self, category=None, favourite=False, search='', offset=0, limit=250):
        where, args = [], []
        if category is not None:
            where.append('c.category=?'); args.append(category)
        if favourite:
            where.append('f.id IS NOT NULL')
        if search:
            where.append("c.name LIKE ? ESCAPE '\\'")
            args.append('%' + search.replace('\\','\\\\').replace('%','\\%').replace('_','\\_') + '%')
        sql = '''SELECT c.*,CASE WHEN f.id IS NULL THEN 0 ELSE 1 END AS favourite
                 FROM channels c LEFT JOIN favourites f ON c.id=f.id'''
        if where:
            sql += ' WHERE ' + ' AND '.join(where)
        sql += ' ORDER BY c.num,c.name COLLATE NOCASE LIMIT ? OFFSET ?'
        with self.connect() as db:
            return [dict(r) for r in db.execute(sql, args+[limit,offset]).fetchall()]

    def channel(self, channel_id):
        with self.connect() as db:
            row = db.execute('SELECT * FROM channels WHERE id=?',(str(channel_id),)).fetchone()
        return dict(row) if row else None

    def toggle_favourite(self, channel_id):
        from .profiles import Profiles
        return Profiles(self).toggle_favourite(channel_id)

    def programmes(self, epg_id, now=None, limit=8):
        now=int(time.time()) if now is None else now
        with self.connect() as db:
            rows=[dict(r) for r in db.execute(
                """SELECT p.*,m.episode_id,m.is_new,m.category,COALESCE(a.icon,'') AS icon
                    FROM programmes p LEFT JOIN programme_metadata m ON m.channel=p.channel AND m.start=p.start
                    LEFT JOIN programme_art a ON a.channel=p.channel AND a.start=p.start
                    WHERE p.channel=? AND p.stop>? ORDER BY p.start LIMIT ?""",(epg_id,now,limit))]
        from .artwork import Artwork
        art=Artwork(self)
        for row in rows:row['icon']=art.local(row.get('icon',''))
        return rows



class XtreamClient:
    def __init__(self, config, opener=None):
        self.config = validate_config(config)
        self.opener = opener or urlopen

    def url(self, endpoint, **extra):
        params = {k:self.config[k] for k in ('username','password')}
        params.update(extra)
        return self.config['server'] + '/' + endpoint + '?' + urlencode(params)

    def fetch(self, endpoint='player_api.php', limit=MAX_JSON, **extra):
        try:
            req = Request(self.url(endpoint,**extra), headers={'User-Agent':'SofaTV/'+VERSION})
            with self.opener(req, timeout=12) as response:
                if urlsplit(response.geturl()).scheme not in ('http','https'):
                    raise ProviderError('The provider returned an unsupported address.')
                data = response.read(limit+1)
            if len(data) > limit:
                raise ProviderError('The provider response is too large.')
            return data
        except ProviderError:
            raise
        except Exception:
            # Never reflect URL-containing urllib exceptions into the UI or logs.
            raise ProviderError('Cannot reach the provider. Check Ethernet, server address, and login.') from None

    def api(self, **params):
        try:
            return json.loads(self.fetch(**params).decode('utf-8-sig'))
        except (ValueError, UnicodeError):
            raise ProviderError('The provider returned an unreadable response.') from None

    def authenticate(self):
        data = self.api()
        info = data.get('user_info') if isinstance(data,dict) else None
        if not isinstance(info,dict) or str(info.get('auth')) != '1':
            raise ProviderError('The provider did not accept this username and password.')
        if str(info.get('status','Active')).lower() != 'active':
            raise ProviderError('The provider reports that this subscription is not active.')
        return info

    def catalog(self):
        self.authenticate()
        groups = self.api(action='get_live_categories')
        streams = self.api(action='get_live_streams')
        if not isinstance(groups,list) or not isinstance(streams,list) or len(streams)>100000:
            raise ProviderError('The provider did not return a supported channel list.')
        categories = [(str(g['category_id']),clean_text(g.get('category_name','Other'),100))
                      for g in groups if isinstance(g,dict) and 'category_id' in g]
        known = {g[0] for g in categories}
        channels = []
        self.channel_icons={}
        for i,s in enumerate(streams):
            if not isinstance(s,dict):
                continue
            sid = str(s.get('stream_id',''))
            if not re.fullmatch(r'[0-9]{1,16}',sid):
                continue
            category = str(s.get('category_id','other'))
            if category not in known:
                categories.append((category,'Other')); known.add(category)
            self.channel_icons[sid]=str(s.get('stream_icon') or '')
            channels.append((sid,clean_text(s.get('name') or 'Channel '+sid),category,
                             str(s.get('epg_channel_id') or '')[:512],i+1))
        return categories,channels

    def stream_url(self, channel_id):
        if not re.fullmatch(r'[0-9]{1,16}',str(channel_id)):
            raise ValueError('Invalid channel')
        c = self.config
        return '%s/live/%s/%s/%s.%s' % (c['server'],quote(c['username'],safe=''),
            quote(c['password'],safe=''),channel_id,c['format'])


def xmltv_time(value):
    """XMLTV timestamps are UTC unless an explicit offset is present."""
    match = re.fullmatch(r'(\d{14})(?:\s*([+-]\d{4}|Z|UTC|GMT))?',(value or '').strip())
    if not match:
        raise ValueError('Invalid programme time')
    stamp, offset = match.groups()
    result = dt.datetime.strptime(stamp,'%Y%m%d%H%M%S')
    tz = dt.timezone.utc
    if offset and offset not in ('Z','UTC','GMT'):
        hours,mins = int(offset[1:3]),int(offset[3:5])
        if hours>23 or mins>59:
            raise ValueError('Invalid timezone')
        tz = dt.timezone(dt.timedelta(minutes=(hours*60+mins)*(1 if offset[0]=='+' else -1)))
    return int(result.replace(tzinfo=tz).timestamp())


def import_epg(store, data, now=None):
    if data[:2] == b'\x1f\x8b':
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as f:
            data = f.read(MAX_EPG+1)
    if len(data)>MAX_EPG or b'<!DOCTYPE' in data.upper() or b'<!ENTITY' in data.upper():
        raise ProviderError('The guide format is unsupported or too large.')
    now = int(time.time()) if now is None else now
    with store.connect() as db:
        known = {r[0] for r in db.execute('SELECT DISTINCT epg_id FROM channels')}
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='channel_options'").fetchone():
            from .experience import account
            known.update(r[0] for r in db.execute('SELECT epg_id FROM channel_options WHERE account=? AND epg_id IS NOT NULL',(account(store),)))
        db.execute('CREATE TEMP TABLE guide AS SELECT * FROM programmes WHERE 0')
        batch, metadata, artwork, imported = [], [], [], 0
        db.execute('CREATE TEMP TABLE guide_art AS SELECT * FROM programme_art WHERE 0')
        db.execute('CREATE TEMP TABLE guide_metadata AS SELECT * FROM programme_metadata WHERE 0')
        try:
            context = ET.iterparse(io.BytesIO(data),events=('start','end'))
            _,root = next(context)
            if root.tag != 'tv':
                raise ValueError('Expected XMLTV')
            for event,element in context:
                if event!='end' or element.tag not in ('programme','channel'):
                    continue
                if element.tag=='programme' and element.get('channel') in known:
                    try:
                        start,stop = xmltv_time(element.get('start')),xmltv_time(element.get('stop'))
                    except ValueError:
                        root.clear(); continue
                    if stop>now and start<now+14*86400 and stop>start:
                        batch.append((element.get('channel'),start,stop,
                            clean_text(element.findtext('title'),200),clean_text(element.findtext('desc'),1600)))
                        episode=element.find('episode-num')
                        episode_id=((episode.get('system','')+':'+(episode.text or '').strip())[:512] if episode is not None else '')
                        is_new=1 if element.find('new') is not None or element.find('premiere') is not None else (0 if element.find('previously-shown') is not None else None)
                        metadata.append((element.get('channel'),start,episode_id,is_new,clean_text(element.findtext('category'),100)))
                        art=element.find('icon');address=art.get('src','') if art is not None else ''
                        if address.startswith(('http://','https://')) and len(address)<2048:artwork.append((element.get('channel'),start,address))
                    if len(batch)>=500:
                        db.executemany('INSERT INTO guide VALUES(?,?,?,?,?)',batch)
                        db.executemany('INSERT OR REPLACE INTO guide_metadata VALUES(?,?,?,?,?)',metadata)
                        db.executemany('INSERT OR REPLACE INTO guide_art VALUES(?,?,?)',artwork)
                        imported+=len(batch); batch=[];metadata=[];artwork=[]
                root.clear()
            if batch:
                db.executemany('INSERT INTO guide VALUES(?,?,?,?,?)',batch); imported+=len(batch)
                db.executemany('INSERT OR REPLACE INTO guide_metadata VALUES(?,?,?,?,?)',metadata)
                db.executemany('INSERT OR REPLACE INTO guide_art VALUES(?,?,?)',artwork)
        except (ET.ParseError, ValueError, StopIteration):
            raise ProviderError('The provider guide could not be read. The saved guide was kept.') from None
        if imported:
            db.execute('DELETE FROM programmes')
            db.execute('INSERT OR REPLACE INTO programmes SELECT * FROM guide')
            db.execute('DELETE FROM programme_metadata')
            db.execute('INSERT OR REPLACE INTO programme_metadata SELECT * FROM guide_metadata')
            db.execute('DELETE FROM programme_art')
            db.execute('INSERT OR REPLACE INTO programme_art SELECT * FROM guide_art')
    if imported:
        store.set_meta('epg_updated',int(time.time()))
        store.set_meta('revision',time.time_ns())
    return imported
