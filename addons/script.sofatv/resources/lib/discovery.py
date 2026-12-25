"""Bounded, offline-only discovery index. Never starts provider/cloud requests."""
import fcntl
import json
import sqlite3
import time
from .profiles import account_key


class Discovery:
    def __init__(self, store):
        self.store=store
        self.ensure()

    INDEX_VERSION = 2
    SPECS = (
        ('discovery_programmes','programmes','{}title','{}description'),
        ('discovery_recordings','recordings','{}title','{}channel_name'),
        ('discovery_provider','provider_items','{}title','{}plot'),
        ('discovery_cloud','cloud_library_summary',"json_extract({}data,'$.title')","json_extract({}data,'$.channel_name')"),
    )

    @classmethod
    def _schema(cls, db):
        # A bounded read of schema names is also the cold-start readiness check.
        # No lock file, write transaction or FTS DDL is needed after migration.
        names={'discovery_schema','discovery_no_fts'}
        for index,source,_,_ in cls.SPECS:
            names.update((index,source,index+'_ai',index+'_ad',index+'_au'))
        rows=db.execute('SELECT name,type,sql FROM sqlite_master WHERE name IN ('+','.join('?' for _ in names)+')',tuple(sorted(names))).fetchall()
        objects={row['name']:dict(row) for row in rows}
        manifests={}
        if 'discovery_schema' in objects:
            manifests={row['name']:(row['version'],row['source']) for row in db.execute('SELECT name,version,source FROM discovery_schema')}
        return objects,manifests

    @classmethod
    def _index_ready(cls, spec, objects, manifests):
        index,source,_,_=spec
        table=objects.get(index,{})
        return (manifests.get(index)==(cls.INDEX_VERSION,source)
                and table.get('type')=='table' and 'USING fts5' in table.get('sql','')
                and all(objects.get(index+suffix,{}).get('type')=='trigger' for suffix in ('_ai','_ad','_au')))

    @classmethod
    def _ready(cls, objects, manifests):
        if 'discovery_no_fts' in objects:
            return manifests.get('__fallback__')==(cls.INDEX_VERSION,sqlite3.sqlite_version)
        required=[spec for spec in cls.SPECS if spec[1] in objects]
        return bool(required) and all(cls._index_ready(spec,objects,manifests) for spec in required)

    @staticmethod
    def _unsupported(error):
        message=str(error).lower()
        return ('no such module: fts5' in message or 'no such tokenizer: trigram' in message
                or 'unknown tokenizer: trigram' in message)

    def ensure(self):
        with self.store.connect() as db:
            if self._ready(*self._schema(db)):
                return
        # Service and UI run in separate Python interpreters, sometimes separate
        # processes. A Python mutex cannot serialize their schema migrations.
        with (self.store.directory/'.discovery-schema.lock').open('a+b') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            with self.store.connect() as db:
                # Recheck after flock; another interpreter may have completed it.
                objects,manifests=self._schema(db)
                if self._ready(objects,manifests):
                    return
                db.execute('BEGIN IMMEDIATE')
                # Readiness, source tables and all migrations share one snapshot.
                objects,manifests=self._schema(db)
                db.execute('CREATE TABLE IF NOT EXISTS discovery_schema(name TEXT PRIMARY KEY,version INTEGER NOT NULL,source TEXT NOT NULL)')
                db.execute('SAVEPOINT discovery_fts')
                try:
                    for spec in self.SPECS:
                        index,source,_,_=spec
                        if source not in objects or self._index_ready(spec,objects,manifests):
                            continue
                        self._build_index(db,spec)
                        # This marker is written only after triggers AND backfill;
                        # a crash rolls back the marker and every preceding DDL.
                        db.execute('INSERT OR REPLACE INTO discovery_schema VALUES(?,?,?)',(index,self.INDEX_VERSION,source))
                except sqlite3.OperationalError as exc:
                    if not self._unsupported(exc):
                        raise
                    db.execute('ROLLBACK TO SAVEPOINT discovery_fts')
                    db.execute('RELEASE SAVEPOINT discovery_fts')
                    # A real capability failure uses the bounded SQL fallback.
                    # Busy/corrupt/malformed schemas are never misclassified here.
                    db.execute('CREATE TABLE IF NOT EXISTS discovery_no_fts(id INTEGER PRIMARY KEY)')
                    db.execute('INSERT OR REPLACE INTO discovery_schema VALUES(?,?,?)',('__fallback__',self.INDEX_VERSION,sqlite3.sqlite_version))
                else:
                    db.execute('RELEASE SAVEPOINT discovery_fts')
                    db.execute('DROP TABLE IF EXISTS discovery_no_fts')
                    db.execute("DELETE FROM discovery_schema WHERE name='__fallback__'")
            # Store.connect commits while the flock is still held. No other
            # interpreter can observe a migration as ready before that commit.

    def _build_index(self, db, spec):
        index,source,title,description=spec
        # Legacy code could commit a virtual table before triggers/backfill.
        # Rebuild such partial schemas instead of trusting table existence.
        for suffix in ('_ai','_ad','_au'):
            db.execute('DROP TRIGGER IF EXISTS '+index+suffix)
        db.execute('DROP TABLE IF EXISTS '+index)
        db.execute('CREATE VIRTUAL TABLE '+index+" USING fts5(title,description,tokenize='trigram')")
        selected=title.format('')+',substr('+description.format('')+',1,4096)'
        inserted=title.format('new.')+',substr('+description.format('new.')+',1,4096)'
        guard=' WHERE json_valid(data)' if source=='cloud_library_summary' else ''
        new_guard=' WHERE json_valid(new.data)' if source=='cloud_library_summary' else ''
        # execute(), rather than executescript(), preserves the outer atomic
        # transaction across CREATE TRIGGER statements and the initial backfill.
        db.execute('CREATE TRIGGER '+index+'_ai AFTER INSERT ON '+source+' BEGIN INSERT OR REPLACE INTO '+index+'(rowid,title,description) SELECT new.rowid,'+inserted+new_guard+'; END')
        db.execute('CREATE TRIGGER '+index+'_ad AFTER DELETE ON '+source+' BEGIN DELETE FROM '+index+' WHERE rowid=old.rowid; END')
        db.execute('CREATE TRIGGER '+index+'_au AFTER UPDATE ON '+source+' BEGIN DELETE FROM '+index+' WHERE rowid=old.rowid; INSERT OR REPLACE INTO '+index+'(rowid,title,description) SELECT new.rowid,'+inserted+new_guard+'; END')
        db.execute('INSERT INTO '+index+'(rowid,title,description) SELECT rowid,'+selected+' FROM '+source+guard)

    def search(self, experience, query, limit=100):
        query=str(query).strip()[:200];limit=max(1,min(200,int(limit)))
        result={'channels':[],'programmes':[],'recordings':[],'cloud':[],'provider':[],'truncated':False}
        if not query:return result
        result['channels']=experience.channels(search=query,limit=limit)
        sql,args=experience._query();pattern=experience._escape(query);match='"'+query.replace('"','""')+'"'
        with self.store.connect() as db:
            # Cap short-query/fallback CPU work independent of the guide size.
            remaining=[2000000]
            def budget():
                remaining[0]-=1000
                return int(remaining[0]<0)
            db.set_progress_handler(budget,1000)
            try:
                tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if len(query)>=3 and 'discovery_no_fts' not in tables and 'discovery_programmes' in tables:
                    match='"'+query.replace('"','""')+'"'
                    result['programmes']=[dict(r) for r in db.execute('SELECT p.*,x.id AS channel_id,x.name AS channel_name FROM ('+sql+') x CROSS JOIN programmes p WHERE p.channel=x.epg_id AND p.rowid IN (SELECT rowid FROM discovery_programmes WHERE discovery_programmes MATCH ?) AND p.stop>? ORDER BY p.start LIMIT ?',args+[match,int(time.time()),limit])]
                else:
                    result['programmes']=[dict(r) for r in db.execute('SELECT p.*,x.id AS channel_id,x.name AS channel_name FROM ('+sql+') x CROSS JOIN programmes p WHERE p.channel=x.epg_id AND p.stop>? AND (p.title LIKE ? ESCAPE \'\\\' OR p.description LIKE ? ESCAPE \'\\\') ORDER BY p.start LIMIT ?',args+[int(time.time()),pattern,pattern,limit])]
                if 'recordings' in tables:
                    if len(query)>=3 and 'discovery_no_fts' not in tables and 'discovery_recordings' in tables:
                        rows=[dict(r) for r in db.execute('SELECT id,title,channel_id,channel_name,event_start,event_stop,state FROM recordings WHERE account=? AND rowid IN (SELECT rowid FROM discovery_recordings WHERE discovery_recordings MATCH ?) ORDER BY event_start DESC LIMIT ?',(account_key(self.store),match,limit*2))]
                    else:rows=[dict(r) for r in db.execute("SELECT id,title,channel_id,channel_name,event_start,event_stop,state FROM recordings WHERE account=? AND title LIKE ? ESCAPE '\\' ORDER BY event_start DESC LIMIT ?",(account_key(self.store),pattern,limit*2))]
                    result['recordings']=[r for r in rows if experience.allow_play('recording',r['id'])][:limit]
                if 'cloud_library_summary' in tables and experience._cloud_account():
                    if len(query)>=3 and 'discovery_no_fts' not in tables and 'discovery_cloud' in tables:
                        rows=db.execute('SELECT recording,data,refreshed FROM cloud_library_summary WHERE account=? AND rowid IN (SELECT rowid FROM discovery_cloud WHERE discovery_cloud MATCH ?) ORDER BY refreshed DESC LIMIT ?',(experience._cloud_account(),match,limit*2)).fetchall()
                    elif 'cloud_library_index' in tables:
                        rows=db.execute("SELECT s.recording,s.data,s.refreshed FROM cloud_library_index i JOIN cloud_library_summary s ON s.recording=i.recording AND s.account=i.account WHERE i.account=? AND (i.title LIKE ? ESCAPE '\\' OR i.channel LIKE ? ESCAPE '\\') ORDER BY i.event_start DESC LIMIT ?",(experience._cloud_account(),pattern,pattern,limit*2)).fetchall()
                    else:
                        rows=db.execute("SELECT recording,data,refreshed FROM cloud_library_summary WHERE account=? AND json_valid(data) AND (json_extract(data,'$.title') LIKE ? ESCAPE '\\' OR json_extract(data,'$.channel_name') LIKE ? ESCAPE '\\') ORDER BY refreshed DESC LIMIT ?",(experience._cloud_account(),pattern,pattern,limit*2)).fetchall()
                    for row in rows:
                        if not experience.allow_play('cloud',row['recording']):continue
                        try:
                            item=json.loads(row['data'])
                            result['cloud'].append({k:item[k] for k in ('id','title','channel_name','event_start','event_stop','state') if k in item})
                        except (ValueError,TypeError):continue
                        if len(result['cloud'])>=limit:break
                if 'provider_items' in tables:
                    if len(query)>=3 and 'discovery_no_fts' not in tables and 'discovery_provider' in tables:
                        rows=[dict(r) for r in db.execute('SELECT kind,id,title,category,plot,year FROM provider_items WHERE account=? AND rowid IN (SELECT rowid FROM discovery_provider WHERE discovery_provider MATCH ?) ORDER BY title COLLATE NOCASE LIMIT ?',(account_key(self.store),match,limit*2))]
                    else:rows=[dict(r) for r in db.execute("SELECT kind,id,title,category,plot,year FROM provider_items WHERE account=? AND (title LIKE ? ESCAPE '\\' OR plot LIKE ? ESCAPE '\\') ORDER BY title COLLATE NOCASE LIMIT ?",(account_key(self.store),pattern,pattern,limit*2))]
                    for item in rows:
                        item['media_id']=item['kind']+':'+item['id'];item['container']=item['kind']=='series'
                        if experience.allow_play('provider',item['media_id']):result['provider'].append(item)
                        if len(result['provider'])>=limit:break
            except sqlite3.OperationalError as exc:
                # An interrupted scan returns completed result groups and asks the
                # user to narrow the query; it never blocks the phone/TV loop.
                if 'interrupt' in str(exc).lower():result['truncated']=True
                else:raise
            finally:db.set_progress_handler(None,0)
        return result
