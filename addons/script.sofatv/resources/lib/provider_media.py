"""Bounded, account-scoped Xtream movie/series and advertised archive adapter.

All browser reads are SQLite-only. refresh()/refresh_series() belong on the
service worker, never a Kodi window callback. Provider APIs generally return a
whole category: paging happens in SQLite after a byte/row-limited refresh.
Only playback() and catchup() return credential-bearing URLs, transiently.
"""
import datetime as dt
import hashlib
import json
import math
import re
import time
from urllib.parse import quote

from .core import XtreamClient, ProviderError, clean_text
from .experience import account

MAX_RESPONSE = 8 * 1024 * 1024
MAX_ITEMS = 25000
MAX_EPISODES = 5000
MAX_CACHED_ITEMS = 75000
KINDS = ('vod', 'series', 'episode')
EXTENSIONS = ('mp4', 'mkv', 'avi', 'mpeg', 'mpg', 'ts', 'm3u8', 'webm', 'mov', 'm4v')


class ProviderMediaError(ProviderError):
    pass


def _id(value):
    value = str(value or '')
    return value if re.fullmatch(r'[0-9]{1,16}', value) else ''


def _integer(value, default=0, maximum=1000000):
    try:
        number = int(value)
        return max(0, min(maximum, number))
    except (TypeError, ValueError, OverflowError):
        return default


class ProviderMedia:
    def __init__(self, store, client_factory=None, clock=None):
        self.store = store
        self.client_factory = client_factory or XtreamClient
        self.clock = clock or time.time
        with store.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS provider_items(
                    account TEXT,kind TEXT,id TEXT,title TEXT,category TEXT,
                    plot TEXT,year TEXT,duration REAL,extension TEXT,series_id TEXT,
                    season INTEGER,episode INTEGER,updated INTEGER,
                    PRIMARY KEY(account,kind,id));
                CREATE INDEX IF NOT EXISTS provider_items_page
                    ON provider_items(account,kind,category,title,id);
                CREATE TABLE IF NOT EXISTS provider_categories(
                    account TEXT,kind TEXT,id TEXT,name TEXT,updated INTEGER,
                    PRIMARY KEY(account,kind,id));
                CREATE TABLE IF NOT EXISTS provider_cache(
                    account TEXT,kind TEXT,scope TEXT,updated INTEGER,message TEXT,
                    PRIMARY KEY(account,kind,scope));
                CREATE TABLE IF NOT EXISTS provider_catchup(
                    account TEXT,id TEXT,days INTEGER,updated INTEGER,
                    PRIMARY KEY(account,id));
                CREATE TABLE IF NOT EXISTS provider_clock(
                    account TEXT PRIMARY KEY,zone TEXT,offset INTEGER,updated INTEGER);
                CREATE TABLE IF NOT EXISTS content_labels(
                    account TEXT,kind TEXT,id TEXT,rating INTEGER,adult INTEGER DEFAULT 0,
                    PRIMARY KEY(account,kind,id));
            ''')

    def _config(self):
        config = self.store.config()
        if not config:
            raise ProviderMediaError('Connect a provider before opening its library.')
        who = hashlib.sha256(json.dumps([config[k] for k in ('server', 'username', 'password')], ensure_ascii=False).encode()).hexdigest()
        return config, who

    def _request(self, client, **params):
        try:
            # fetch() caps bytes before JSON decoding; api() alone permits the
            # much larger live catalogue limit used elsewhere in the app.
            raw = client.fetch(limit=MAX_RESPONSE, **params)
            value = json.loads(raw.decode('utf-8-sig'))
        except Exception:
            raise ProviderMediaError('The provider library could not be loaded. Retry, or choose a smaller category.') from None
        return value

    def _text(self, value, config, limit=240):
        value = clean_text(value, limit)
        value = re.sub(r'https?://\S+', '(provider link)', value, flags=re.I)
        for key in ('username', 'password'):
            secret = config[key]
            if len(secret) >= 4:
                value = value.replace(secret, '(private)')
        return value

    @staticmethod
    def _bounds(offset, limit):
        return _integer(offset, maximum=MAX_CACHED_ITEMS), max(1, _integer(limit, default=100, maximum=200))

    @staticmethod
    def _row(row):
        result = dict(row)
        for key in ('account', 'extension', 'updated'):
            result.pop(key, None)
        result['media_id'] = result['kind'] + ':' + result['id']
        result['container'] = result['kind'] == 'series'
        return result

    def categories(self, kind):
        if kind not in ('vod', 'series'):
            return []
        who = account(self.store)
        with self.store.connect() as db:
            rows = db.execute('SELECT id,name FROM provider_categories WHERE account=? AND kind=? ORDER BY name COLLATE NOCASE,id', (who, kind)).fetchall()
        return [dict(row) for row in rows]

    def cached_page(self, kind, category=None, search='', offset=0, limit=100, series_id=None):
        if kind not in KINDS:
            raise ProviderMediaError('Choose Movies or Series.')
        offset, limit = self._bounds(offset, limit)
        who = account(self.store)
        clauses = ['account=?', 'kind=?']; args = [who, kind]
        if category is not None:
            clauses.append('category=?'); args.append(str(category))
        if series_id is not None:
            clauses.append('series_id=?'); args.append(_id(series_id))
        if search:
            clauses.append("title LIKE ? ESCAPE '\\'")
            args.append('%' + str(search)[:200].replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%')
        where = ' AND '.join(clauses)
        scope = str(series_id) if kind == 'episode' else str(category or '*')
        with self.store.connect() as db:
            total = db.execute('SELECT COUNT(*) FROM provider_items WHERE ' + where, args).fetchone()[0]
            order = 'season,episode,title COLLATE NOCASE,id' if kind == 'episode' else 'title COLLATE NOCASE,id'
            rows = db.execute('SELECT * FROM provider_items WHERE ' + where + ' ORDER BY ' + order + ' LIMIT ? OFFSET ?', args + [limit, offset]).fetchall()
            state = db.execute('SELECT updated,message FROM provider_cache WHERE account=? AND kind=? AND scope IN (?,?) ORDER BY updated DESC LIMIT 1', (who, kind, scope, '*')).fetchone()
        available = bool(state or total)
        return {'items': [self._row(row) for row in rows], 'total': total, 'offset': offset,
                'limit': limit, 'available': available, 'updated': state['updated'] if state else 0,
                'message': state['message'] if state else 'Refresh the provider library to load available titles.'}

    # Page never performs I/O against the provider, even in legacy callers.
    page = cached_page

    def cached_search(self, query, limit=100, offset=0):
        offset, limit = self._bounds(offset, limit)
        pattern = '%' + str(query)[:200].replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'
        with self.store.connect() as db:
            args = [account(self.store), pattern]
            total = db.execute("SELECT COUNT(*) FROM provider_items WHERE account=? AND title LIKE ? ESCAPE '\\'", args).fetchone()[0]
            rows = db.execute("SELECT * FROM provider_items WHERE account=? AND title LIKE ? ESCAPE '\\' ORDER BY title COLLATE NOCASE,kind,id LIMIT ? OFFSET ?", args + [limit, offset]).fetchall()
        return {'items': [self._row(row) for row in rows], 'total': total, 'offset': offset, 'limit': limit, 'available': bool(total), 'message': ''}

    def _ensure_account(self, who):
        if not who or account(self.store) != who:
            raise ProviderMediaError('Provider changed. Refresh the current provider library.')

    def _prune_accounts(self, db, who):
        for table in ('provider_items', 'provider_categories', 'provider_cache', 'provider_catchup', 'provider_clock'):
            db.execute('DELETE FROM ' + table + ' WHERE account<>?', (who,))

    def _state(self, db, who, kind, scope, message=''):
        db.execute('INSERT OR REPLACE INTO provider_cache VALUES(?,?,?,?,?)', (who, kind, scope, int(self.clock()), message))
        db.execute('DELETE FROM provider_cache WHERE rowid IN (SELECT rowid FROM provider_cache WHERE account=? ORDER BY updated DESC,rowid DESC LIMIT -1 OFFSET 128)', (who,))

    def _item(self, raw, kind, config, now, series_id='', season=0):
        if not isinstance(raw, dict):
            return None
        ident = _id(raw.get('series_id') if kind == 'series' else raw.get('id', raw.get('stream_id')))
        if not ident:
            return None
        ext = '' if kind == 'series' else str(raw.get('container_extension') or 'mp4').lower()
        if ext and ext not in EXTENSIONS:
            return None
        info = raw.get('info') if isinstance(raw.get('info'), dict) else raw
        duration = _integer(info.get('duration_secs'), maximum=7*86400)
        if not duration:
            parts = str(info.get('duration') or '').split(':')
            if len(parts) == 3 and all(p.isdigit() for p in parts):
                duration = min(7*86400, int(parts[0])*3600 + int(parts[1])*60 + int(parts[2]))
        release = str(info.get('releasedate') or info.get('releaseDate') or raw.get('year') or '')
        year = release[:4] if re.fullmatch(r'[12][0-9]{3}', release[:4]) else ''
        return (kind, ident, self._text(raw.get('title') or raw.get('name') or ('Title ' + ident), config),
                _id(raw.get('category_id')), self._text(info.get('plot') or raw.get('plot') or '', config, 1600), year,
                duration, ext, series_id, _integer(raw.get('season', season), maximum=9999),
                _integer(raw.get('episode_num'), maximum=100000), now)

    def _labels(self, db, who, kind, raw, accepted):
        accepted={row[2] for row in accepted}
        for value in raw:
            if not isinstance(value,dict):continue
            ident=_id(value.get('series_id') if kind=='series' else value.get('id',value.get('stream_id')))
            if ident not in accepted:continue
            info=value.get('info') if isinstance(value.get('info'),dict) else {}
            age=value.get('age_rating',value.get('age',info.get('age_rating',info.get('age'))))
            # Xtream `rating` is normally an IMDb score, never an age limit.
            rating=int(age) if re.fullmatch(r'[0-9]{1,2}',str(age)) and 0<=int(age)<=21 else None
            adult=value.get('is_adult',info.get('is_adult'))
            if rating is None and str(adult) not in ('0','1','True','False'):continue
            media_id=kind+':'+ident
            old=db.execute("SELECT rating,adult FROM content_labels WHERE account=? AND kind='provider' AND id=?",(who,media_id)).fetchone()
            # A refresh may add a provider restriction, but cannot relax a
            # stricter household label or erase one when metadata is missing.
            if old and old['rating'] is not None:rating=max(old['rating'],rating) if rating is not None else old['rating']
            adult=max(old['adult'] if old else 0,1 if str(adult) in ('1','True') else 0)
            db.execute("INSERT OR REPLACE INTO content_labels VALUES(?,'provider',?,?,?)",(who,media_id,rating,adult))

    def refresh(self, kind, category=None):
        if kind == 'catchup':
            return self.refresh_catchup()
        if kind not in ('vod', 'series'):
            raise ProviderMediaError('Choose Movies or Series.')
        if category is not None and not _id(category):
            raise ProviderMediaError('The provider category is invalid.')
        config, who = self._config(); client = self.client_factory(config); now = int(self.clock())
        groups = self._request(client, action='get_' + kind + '_categories')
        if not isinstance(groups, list) or len(groups) > 5000:
            raise ProviderMediaError('This provider does not offer a supported library catalogue.')
        categories = [(who, kind, _id(g.get('category_id')), self._text(g.get('category_name') or 'Other', config, 100), now)
                      for g in groups if isinstance(g, dict) and _id(g.get('category_id'))]
        # Save groups first so a very large all-category response can be retried
        # one category at a time from the remote-friendly browser.
        self._ensure_account(who)
        with self.store.connect() as db:
            self._prune_accounts(db, who)
            db.execute('DELETE FROM provider_categories WHERE account=? AND kind=?', (who, kind))
            db.executemany('INSERT OR REPLACE INTO provider_categories VALUES(?,?,?,?,?)', categories)
        params = {'action': 'get_vod_streams' if kind == 'vod' else 'get_series'}
        if category is not None:
            params['category_id'] = str(category)
        raw = self._request(client, **params)
        if not isinstance(raw, list) or len(raw) > MAX_ITEMS:
            raise ProviderMediaError('This provider library is too large. Choose one category to refresh.')
        rows = []
        for value in raw:
            item = self._item(value, kind, config, now)
            if item:
                if category is not None:
                    if item[3] and item[3] != str(category):
                        continue
                    item = item[:3] + (str(category),) + item[4:]
                rows.append((who,) + item)
        self._ensure_account(who)
        with self.store.connect() as db:
            # Category reads accumulate only up to the same documented bound.
            if category is None:
                db.execute('DELETE FROM provider_items WHERE account=? AND kind=?', (who, kind))
            else:
                db.execute('DELETE FROM provider_items WHERE account=? AND kind=? AND category=?', (who, kind, str(category)))
            db.executemany('INSERT OR REPLACE INTO provider_items VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)', rows)
            self._labels(db,who,kind,raw,rows)
            db.execute('DELETE FROM provider_items WHERE rowid IN (SELECT rowid FROM provider_items WHERE account=? AND kind=? ORDER BY updated DESC,rowid DESC LIMIT -1 OFFSET ?)', (who, kind, MAX_ITEMS))
            self._state(db, who, kind, str(category or '*'), '' if rows else 'This provider has no titles in this selection.')
        return self.cached_page(kind, category=category)

    def refresh_series(self, series_id):
        series_id = _id(series_id)
        if not series_id:
            raise ProviderMediaError('The selected series is invalid.')
        config, who = self._config(); now = int(self.clock())
        raw = self._request(self.client_factory(config), action='get_series_info', series_id=series_id)
        episodes = raw.get('episodes') if isinstance(raw, dict) else None
        if not isinstance(episodes, dict) or len(episodes) > 1000:
            raise ProviderMediaError('This provider did not return supported series episodes.')
        info=raw.get('info') if isinstance(raw.get('info'),dict) else {}
        category=_id(info.get('category_id'))
        if not category:
            with self.store.connect() as db:
                parent=db.execute("SELECT category FROM provider_items WHERE account=? AND kind='series' AND id=?",(who,series_id)).fetchone()
            if parent:category=parent['category']
        rows = []; seen = 0
        for season, values in episodes.items():
            if not isinstance(values, list):
                continue
            for value in values:
                seen += 1
                if seen > MAX_EPISODES:
                    raise ProviderMediaError('This series has too many episodes for the local library.')
                item = self._item(value, 'episode', config, now, series_id, _integer(season, maximum=9999))
                if item:
                    if not item[3]:item=item[:3]+(category,)+item[4:]
                    rows.append((who,) + item)
        self._ensure_account(who)
        with self.store.connect() as db:
            self._prune_accounts(db, who)
            db.execute('DELETE FROM provider_items WHERE account=? AND kind=? AND series_id=?', (who, 'episode', series_id))
            db.executemany('INSERT OR REPLACE INTO provider_items VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)', rows)
            self._labels(db,who,'episode',(value for values in episodes.values() if isinstance(values,list) for value in values),rows)
            count = db.execute('SELECT COUNT(*) FROM provider_items WHERE account=?', (who,)).fetchone()[0]
            if count > MAX_CACHED_ITEMS:
                db.execute("DELETE FROM provider_items WHERE rowid IN (SELECT rowid FROM provider_items WHERE account=? AND kind='episode' ORDER BY updated,rowid LIMIT ?)", (who, count-MAX_CACHED_ITEMS))
            self._state(db, who, 'episode', series_id, '' if rows else 'No episodes were supplied for this series.')
        return self.cached_page('episode', series_id=series_id)

    def playback(self, kind, ident):
        if kind not in ('vod', 'episode') or not _id(ident):
            raise ProviderMediaError('Choose a movie or episode to play.')
        config, who = self._config()
        with self.store.connect() as db:
            row = db.execute('SELECT * FROM provider_items WHERE account=? AND kind=? AND id=?', (who, kind, str(ident))).fetchone()
        if not row or row['extension'] not in EXTENSIONS:
            raise ProviderMediaError('Refresh this provider library before playing the selected title.')
        path = 'movie' if kind == 'vod' else 'series'
        url = '%s/%s/%s/%s/%s.%s' % (config['server'], path, quote(config['username'], safe=''),
              quote(config['password'], safe=''), ident, row['extension'])
        mime = {'m3u8': 'application/vnd.apple.mpegurl', 'ts': 'video/mp2t', 'mkv': 'video/x-matroska',
                'avi': 'video/x-msvideo', 'mpeg': 'video/mpeg', 'mpg': 'video/mpeg',
                'mov': 'video/quicktime', 'webm': 'video/webm'}.get(row['extension'], 'video/mp4')
        self._ensure_account(who)
        return {'url': url, 'kind': kind, 'id': str(ident), 'media_id': kind + ':' + str(ident), 'title': row['title'], 'mime_type': mime}

    def refresh_catchup(self):
        config, who = self._config(); client = self.client_factory(config); now = int(self.clock())
        raw = self._request(client, action='get_live_streams')
        if not isinstance(raw, list) or len(raw) > MAX_ITEMS:
            raise ProviderMediaError('This provider did not return supported catch-up availability.')
        rows = []
        for row in raw:
            if not isinstance(row, dict):
                continue
            ident = _id(row.get('stream_id')); days = _integer(row.get('tv_archive_duration'), maximum=365)
            if ident and str(row.get('tv_archive')) == '1' and days:
                rows.append((who, ident, days, now))
        # The archive path uses the provider's wall clock. Do not guess from the
        # television's timezone when the server provides no usable clock.
        auth = self._request(client)
        info = auth.get('server_info', {}) if isinstance(auth, dict) else {}
        zone = str(info.get('timezone') or '')[:100]; offset = None
        try:
            stamp = int(info['timestamp_now'])
            wall = dt.datetime.strptime(str(info['time_now']), '%Y-%m-%d %H:%M:%S').replace(tzinfo=dt.timezone.utc).timestamp()
            candidate = round((wall-stamp)/60)*60
            if abs(candidate) <= 14*3600 and abs(stamp-now) < 900:
                offset = candidate
        except (TypeError, ValueError, KeyError, OverflowError):
            pass
        try:
            from zoneinfo import ZoneInfo
            ZoneInfo(zone)
        except (ImportError, ValueError, KeyError):
            zone = ''
        self._ensure_account(who)
        with self.store.connect() as db:
            self._prune_accounts(db, who)
            db.execute('DELETE FROM provider_catchup WHERE account=?', (who,))
            db.executemany('INSERT OR REPLACE INTO provider_catchup VALUES(?,?,?,?)', rows)
            db.execute('INSERT OR REPLACE INTO provider_clock VALUES(?,?,?,?)', (who, zone, offset, now))
            self._state(db, who, 'catchup', '*', '' if rows else 'This provider does not advertise catch-up for its channels.')
        return {'available': bool(rows), 'channels': len(rows), 'clock_available': bool(zone or offset is not None)}

    def catchup_available(self, channel_id):
        with self.store.connect() as db:
            row = db.execute('SELECT days,updated FROM provider_catchup WHERE account=? AND id=?', (account(self.store), _id(channel_id))).fetchone()
        return dict(row) if row else None

    @staticmethod
    def _catchup_timezone(clock):
        message='The provider did not supply a usable catch-up clock. Live TV is still available.'
        if not clock or (not clock['zone'] and clock['offset'] is None):raise ProviderMediaError(message)
        try:
            if clock['zone']:
                from zoneinfo import ZoneInfo
                return ZoneInfo(clock['zone'])
            offset=clock['offset']
            if isinstance(offset,bool) or not isinstance(offset,(int,float)) or not math.isfinite(offset) or abs(offset)>14*3600:
                raise ValueError()
            return dt.timezone(dt.timedelta(seconds=offset))
        except (ImportError,KeyError,TypeError,ValueError,OverflowError,OSError):
            raise ProviderMediaError(message) from None

    def _catchup_window(self,channel_id,start,stop):
        """Shared cached eligibility; never constructs or requests a media URL."""
        config,who=self._config();channel_id=_id(channel_id)
        try:
            start,stop=float(start),float(stop)
            if not math.isfinite(start) or not math.isfinite(stop):raise ValueError()
        except (TypeError,ValueError,OverflowError):
            raise ProviderMediaError('The catch-up programme time is invalid.') from None
        now=self.clock()
        with self.store.connect() as db:
            row=db.execute('SELECT days,updated FROM provider_catchup WHERE account=? AND id=?',(who,channel_id)).fetchone()
            clock=db.execute('SELECT * FROM provider_clock WHERE account=?',(who,)).fetchone()
        if not row or now-row['updated']>86400:
            raise ProviderMediaError('Catch-up is not advertised for this channel. Refresh provider availability first.')
        if start>=now or stop<=start or now-start>row['days']*86400 or stop-start>24*3600:
            raise ProviderMediaError('This programme is outside the provider catch-up window.')
        timezone=self._catchup_timezone(clock)
        self._ensure_account(who)
        return config,channel_id,start,stop,now,timezone

    def catchup_status(self,channel_id,start,stop):
        """Cache-only TV availability with the exact playback eligibility rules."""
        try:
            _,_,_,stop,now,_=self._catchup_window(channel_id,start,stop)
        except ProviderMediaError as exc:
            return {'available':False,'action':'','message':str(exc),'reason':str(exc)}
        current=stop>now
        message=('Play the provider archive available so far. Watch live returns to the current broadcast.' if current else
                 'Play this programme from the provider archive. Availability depends on your subscription and archive window.')
        return {'available':True,'action':'Restart from beginning' if current else 'Watch catch-up',
                'message':message,'reason':message}

    def catchup_summary(self):
        """Summarize cached archive support without contacting the provider."""
        try:
            _,who=self._config();now=self.clock()
            with self.store.connect() as db:
                row=db.execute('SELECT COUNT(*) AS total,SUM(CASE WHEN updated>=? THEN 1 ELSE 0 END) AS fresh,MAX(updated) AS updated FROM provider_catchup WHERE account=?',(now-86400,who)).fetchone()
                clock=db.execute('SELECT * FROM provider_clock WHERE account=?',(who,)).fetchone()
            count=int(row['fresh'] or 0);clock_available=True
            try:self._catchup_timezone(clock)
            except ProviderMediaError:clock_available=False
            if not row['total']:message='Refresh provider archive availability. Catch-up appears only for channels your provider advertises.'
            elif not count:message='Saved archive availability has expired. Refresh it before choosing a programme.'
            elif not clock_available:message='The provider advertises archive channels but has not supplied a usable archive clock. Refresh availability or watch live.'
            else:message='Provider archive is available for %d %s. Each programme must fit its advertised archive window.'%(count,'channel' if count==1 else 'channels')
            return {'available':bool(count and clock_available),'channels':count,'clock_available':clock_available,
                    'updated':int(row['updated'] or 0),'message':message}
        except ProviderMediaError as exc:
            return {'available':False,'channels':0,'clock_available':False,'updated':0,'message':str(exc)}

    def catchup(self,channel_id,start,stop):
        config,channel_id,start,stop,now,timezone=self._catchup_window(channel_id,start,stop)
        wall=dt.datetime.fromtimestamp(start,timezone)
        minutes=max(1,math.ceil((min(stop,now)-start)/60))
        url='%s/timeshift/%s/%s/%s/%s/%s.ts'%(config['server'],quote(config['username'],safe=''),
            quote(config['password'],safe=''),minutes,wall.strftime('%Y-%m-%d:%H-%M'),channel_id)
        return {'url':url,'kind':'catchup','id':channel_id+':'+str(int(start)),
                'media_id':'catchup:'+channel_id+':'+str(int(start)),
                'title':'Catch-up','mime_type':'video/mp2t','channel_id':channel_id}
