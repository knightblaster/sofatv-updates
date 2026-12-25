"""Household profiles and conservative, queryable content restrictions.

The default profile retains the original account namespace. Provider credentials
never form part of a profile export, and restricted profiles cannot switch to a
less restricted profile without the household PIN.
"""
import fcntl
import hashlib
import json
import re
import secrets
import time
from .core import clean_text

DEFAULT = 'default'
MAX_PROFILES = 12


def account_key(store):
    config = store.config()
    if not config:
        return ''
    return hashlib.sha256(json.dumps([config[k] for k in ('server', 'username', 'password')], ensure_ascii=False).encode()).hexdigest()


def restrictions(value=None):
    value = value or {}
    if not isinstance(value, dict) or set(value) - {'blocked_channels', 'blocked_categories', 'allowed_categories', 'max_rating', 'block_unrated'}:
        raise ValueError('Invalid content restrictions')
    result = {}
    for key in ('blocked_channels', 'blocked_categories', 'allowed_categories'):
        items = value.get(key, [])
        if not isinstance(items, list) or len(items) > 2000 or any(not isinstance(x, str) or len(x) > 128 for x in items):
            raise ValueError('Invalid content restrictions')
        result[key] = sorted(set(items))
    rating = value.get('max_rating', 18)
    if type(rating) is not int or not 0 <= rating <= 21:
        raise ValueError('Choose a maximum age from 0 to 21')
    result['max_rating'] = rating
    if type(value.get('block_unrated', False)) is not bool:
        raise ValueError('Invalid content restrictions')
    result['block_unrated'] = value.get('block_unrated', False)
    return result


class Profiles:
    TABLES = ('household_profiles','profile_favourites','profile_migrations','content_labels')
    SCHEMA = (
        'CREATE TABLE IF NOT EXISTS household_profiles(id TEXT PRIMARY KEY,name TEXT NOT NULL,restrictions TEXT NOT NULL,created INTEGER,updated INTEGER)',
        'CREATE TABLE IF NOT EXISTS profile_favourites(account TEXT,profile TEXT,id TEXT,PRIMARY KEY(account,profile,id))',
        'CREATE TABLE IF NOT EXISTS profile_migrations(account TEXT PRIMARY KEY)',
        'CREATE TABLE IF NOT EXISTS content_labels(account TEXT,kind TEXT,id TEXT,rating INTEGER,adult INTEGER DEFAULT 0,PRIMARY KEY(account,kind,id))',
    )

    def __init__(self, store):
        self.store = store
        who=account_key(store)
        with store.connect() as db:
            if self._ready(db,who):
                return
        # The default row and legacy favourites are initialized once, rather
        # than INSERT OR IGNORE taking a write lock on every TV window opening.
        with (store.directory/'.profiles-schema.lock').open('a+b') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            with store.connect() as db:
                if self._ready(db,who):
                    return
                db.execute('BEGIN IMMEDIATE')
                for statement in self.SCHEMA:
                    db.execute(statement)
                now=int(time.time())
                db.execute('INSERT OR IGNORE INTO household_profiles VALUES(?,?,?,?,?)',
                           (DEFAULT,'Everyone',json.dumps(restrictions()),now,now))
                if not db.execute('SELECT 1 FROM profile_migrations WHERE account=?',(who,)).fetchone():
                    db.execute('INSERT OR IGNORE INTO profile_favourites SELECT ?,?,id FROM favourites',(who,DEFAULT))
                    db.execute('INSERT INTO profile_migrations VALUES(?)',(who,))
            # Store.connect commits migration data before releasing the flock.

    @classmethod
    def _ready(cls,db,who):
        count=db.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name IN ("+','.join('?' for _ in cls.TABLES)+')',cls.TABLES).fetchone()[0]
        if count!=len(cls.TABLES):
            return False
        row=db.execute('SELECT EXISTS(SELECT 1 FROM household_profiles WHERE id=?) AND EXISTS(SELECT 1 FROM profile_migrations WHERE account=?)',(DEFAULT,who)).fetchone()
        return bool(row[0])

    def _changed(self):
        stamp=time.time_ns()
        with self.store.connect() as db:
            db.executemany('INSERT OR REPLACE INTO meta VALUES(?,?)',(('revision',str(stamp)),('household_revision',str(stamp))))

    def list(self):
        with self.store.connect() as db:
            rows = db.execute('SELECT * FROM household_profiles ORDER BY created,id').fetchall()
        return [dict(dict(row), restrictions=json.loads(row['restrictions'])) for row in rows]

    def get(self, ident=None):
        ident = str(ident or self.store.meta('active_profile', DEFAULT))
        with self.store.connect() as db:
            row = db.execute('SELECT * FROM household_profiles WHERE id=?', (ident,)).fetchone()
        if not row:
            raise ValueError('Profile no longer exists')
        return dict(dict(row), restrictions=restrictions(json.loads(row['restrictions'])))

    def active(self):
        try:
            return self.get()
        except ValueError:
            return self.get(DEFAULT)

    def scope(self, ident=None):
        profile = self.get(ident) if ident else self.active()
        who = account_key(self.store)
        return who if profile['id'] == DEFAULT else who + ':' + profile['id']

    @staticmethod
    def restricted(profile):
        rule = profile['restrictions']
        return bool(rule['blocked_channels'] or rule['blocked_categories'] or rule['allowed_categories'] or rule['max_rating'] < 18 or rule['block_unrated'])

    def _authorize(self, pin):
        from .experience import Experience
        experience = Experience(self.store)
        if experience.pin_enabled() and not experience.check_pin(pin):
            raise ValueError('Enter the household PIN to change profiles')
        if self.restricted(self.active()) and not experience.pin_enabled():
            raise ValueError('Set a household PIN before changing a restricted profile')

    def _require_pin_for(self, rule):
        if self.restricted({'restrictions':rule}) and not (self.store.directory/'parental-pin.json').is_file():
            raise ValueError('Set a household PIN before enabling content restrictions')

    def create(self, name, restrictions=None, pin=''):
        self._authorize(pin)
        name = clean_text(name, 60).strip()
        if not name:
            raise ValueError('Enter a profile name')
        rule = globals()['restrictions'](restrictions)
        self._require_pin_for(rule)
        ident = secrets.token_hex(8)
        with self.store.connect() as db:
            if db.execute('SELECT COUNT(*) FROM household_profiles').fetchone()[0] >= MAX_PROFILES:
                raise ValueError('A household can have up to twelve profiles')
            now = int(time.time())
            db.execute('INSERT INTO household_profiles VALUES(?,?,?,?,?)', (ident, name, json.dumps(rule), now, now))
        self._changed()
        return self.get(ident)

    def update(self, ident, name=None, restrictions=None, pin=''):
        self._authorize(pin)
        value = self.get(ident)
        if name is not None:
            value['name'] = clean_text(name, 60).strip()
            if not value['name']:
                raise ValueError('Enter a profile name')
        if restrictions is not None:
            value['restrictions'] = globals()['restrictions'](restrictions)
        self._require_pin_for(value['restrictions'])
        with self.store.connect() as db:
            db.execute('UPDATE household_profiles SET name=?,restrictions=?,updated=? WHERE id=?',
                       (value['name'], json.dumps(value['restrictions']), int(time.time()), value['id']))
        self._changed()
        return self.get(ident)

    def activate(self, ident, pin=''):
        target = self.get(ident)
        self._require_pin_for(target['restrictions'])
        current=self.active()
        if current['id']==target['id']:
            return target
        # A restricted profile cannot escape by selecting another restricted profile.
        if self.restricted(current):
            self._authorize(pin)
        # Existing playback must stop when its viewer changes. The player keeps
        # its original profile pinned until the asynchronous Stop completes.
        self.store.set_meta('active_profile',target['id'])
        self.store.set_meta('revision',time.time_ns())
        self.store.command('stop')
        return target

    def toggle_favourite(self, ident, profile_id=None):
        profile = self.get(profile_id) if profile_id else self.active()
        who = account_key(self.store)
        with self.store.connect() as db:
            args = (who, profile['id'], str(ident))
            exists = db.execute('SELECT 1 FROM profile_favourites WHERE account=? AND profile=? AND id=?', args).fetchone()
            if exists:
                db.execute('DELETE FROM profile_favourites WHERE account=? AND profile=? AND id=?', args)
            else:
                db.execute('INSERT INTO profile_favourites VALUES(?,?,?)', args)
            # Preserve backup compatibility with the original default-profile table.
            if profile['id'] == DEFAULT:
                db.execute('DELETE FROM favourites WHERE id=?', (str(ident),))
                if not exists:
                    db.execute('INSERT INTO favourites VALUES(?)', (str(ident),))
        self._changed()
        return not bool(exists)

    def channel_clause(self, profile_id=None, alias='c'):
        rule = (self.get(profile_id) if profile_id else self.active())['restrictions']
        clauses, args = [], []
        for key, field, negative in (('blocked_channels', 'id', True), ('blocked_categories', 'category', True), ('allowed_categories', 'category', False)):
            values = rule[key]
            if values:
                clauses.append(alias + '.' + field + (' NOT IN (' if negative else ' IN (') + ','.join('?' for _ in values) + ')')
                args.extend(values)
        clauses.append('NOT EXISTS (SELECT 1 FROM content_labels pl WHERE pl.account=? AND pl.kind=\'channel\' AND pl.id=' + alias + '.id AND ((pl.adult=1 AND ?<18) OR pl.rating>?))')
        args.extend((account_key(self.store), rule['max_rating'], rule['max_rating']))
        if rule['block_unrated']:
            clauses.append('EXISTS (SELECT 1 FROM content_labels pl WHERE pl.account=? AND pl.kind=\'channel\' AND pl.id=' + alias + '.id AND pl.rating IS NOT NULL)')
            args.append(account_key(self.store))
        return clauses, args

    def set_label(self, kind, ident, rating=None, adult=False, pin=''):
        self._authorize(pin)
        if kind not in ('channel', 'recording', 'cloud', 'provider') or (rating is not None and (type(rating) is not int or not 0 <= rating <= 21)):
            raise ValueError('Invalid content classification')
        with self.store.connect() as db:
            db.execute('INSERT OR REPLACE INTO content_labels VALUES(?,?,?,?,?)', (account_key(self.store), kind, str(ident), rating, int(bool(adult))))
        self._changed()
