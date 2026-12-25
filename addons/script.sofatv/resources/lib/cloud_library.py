"""Cached whole-home pCloud inventory; network methods run only in the service.

Playback URLs are refreshed per request and never persisted. A recording manifest
may reference only verified files in its own dedicated SofaTV recording folder.
"""
import hashlib
import math
import json
from pathlib import Path
import re
import shutil
import threading
import time

from .cloud import CloudError, UploadPaused, ROOT_FOLDER, identity, file_digests, network_serialized

MANIFEST='sofatv-recording.json'
MAX_PARTS=20000


def validate_manifest(value, folder, contents):
    try:
        if not isinstance(value,dict) or value.get('schema')!=1 or not re.fullmatch('[a-f0-9]{32}',value['id']):raise ValueError()
        if int(value['folderid'])!=int(folder):raise ValueError()
        for key in ('title','channel_name'):
            if not isinstance(value[key],str) or len(value[key])>512 or any(ord(c)<32 for c in value[key]):raise ValueError()
        start,stop=int(value['event_start']),int(value['event_stop'])
        if start<0 or stop<=start or stop-start>48*3600:raise ValueError()
        if value.get('state') not in ('complete','partial','cancelled','failed'):raise ValueError()
        parts=value['parts']
        if not isinstance(parts,list) or not 1<=len(parts)<=MAX_PARTS:raise ValueError()
        files={int(item['fileid']):item for item in contents if not item.get('isfolder') and 'fileid' in item}
        seen=set();total=0
        for part in parts:
            name=part['filename'];ident=int(part['fileid']);size=int(part['size'])
            if not re.fullmatch(r'part-[0-9]{4,8}\.ts',name) or name in seen or size<=0 or size>2**43:raise ValueError()
            if not re.fullmatch('[a-f0-9]{40}',part['sha1']) or not re.fullmatch('[a-f0-9]{64}',part['sha256']):raise ValueError()
            if 'duration' in part and (not math.isfinite(float(part['duration'])) or not 0<float(part['duration'])<=48*3600):raise ValueError()
            remote=files[ident]
            if remote['name']!=name or int(remote['size'])!=size or int(remote.get('parentfolderid',folder))!=int(folder):raise ValueError()
            seen.add(name);total+=size
        if int(value['size'])!=total:raise ValueError()
        # Drop all unrecognized fields rather than copying paths, URLs or credentials.
        sanitized={key:value[key] for key in ('schema','id','title','channel_name','event_start','event_stop','state','folderid','size')}
        sanitized['parts']=[]
        for part in parts:
            clean={key:part[key] for key in ('filename','fileid','size','sha1','sha256')}
            fallback=max(.1,(stop-start)*int(part['size'])/max(1,total))
            clean['duration']=float(part.get('duration',fallback));clean['estimated']=part.get('estimated',True) is not False
            sanitized['parts'].append(clean)
        # A damaged optional preview is dropped without hiding playable video.
        preview=value.get('preview')
        if isinstance(preview,dict):
            try:
                fileid=int(preview['fileid']);size=int(preview['size']);remote=files[fileid]
                if preview.get('filename')!='preview.jpg' or not 1<=size<=512*1024 or not re.fullmatch('[a-f0-9]{40}',preview['sha1']) or not re.fullmatch('[a-f0-9]{64}',preview['sha256']):raise ValueError()
                if remote['name']!='preview.jpg' or int(remote['size'])!=size or int(remote.get('parentfolderid',folder))!=int(folder):raise ValueError()
                sanitized['preview']={k:preview[k] for k in ('filename','fileid','size','sha1','sha256')}
            except (KeyError,TypeError,ValueError):pass
        return sanitized
    except (KeyError,TypeError,ValueError,OverflowError):
        raise CloudError('The cloud recording manifest is invalid or incomplete.') from None


class CloudLibrary:
    def __init__(self, cloud):
        self.cloud=cloud;self.store=cloud.store
        self.lock=threading.Lock()
        from .recording_art import RecordingArtwork
        self.art=RecordingArtwork(self.store,self.cloud.timers);self.preview_failed={}
        # Keep the four-column legacy summary contract, with a separate indexed
        # catalogue maintained by triggers for both upload and discovery writers.
        with self.store.connect() as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS cloud_library_index(
                recording TEXT,account TEXT,title TEXT,channel TEXT,event_start INTEGER,
                PRIMARY KEY(recording,account));
                CREATE INDEX IF NOT EXISTS cloud_index_time ON cloud_library_index(account,event_start DESC,recording);
                CREATE INDEX IF NOT EXISTS cloud_index_title ON cloud_library_index(account,title COLLATE NOCASE);
                CREATE TRIGGER IF NOT EXISTS cloud_summary_insert AFTER INSERT ON cloud_library_summary BEGIN
                  INSERT OR REPLACE INTO cloud_library_index VALUES(new.recording,new.account,
                    json_extract(new.data,'$.title'),json_extract(new.data,'$.channel_name'),json_extract(new.data,'$.event_start'));
                END;
                CREATE TRIGGER IF NOT EXISTS cloud_summary_update AFTER UPDATE ON cloud_library_summary BEGIN
                  INSERT OR REPLACE INTO cloud_library_index VALUES(new.recording,new.account,
                    json_extract(new.data,'$.title'),json_extract(new.data,'$.channel_name'),json_extract(new.data,'$.event_start'));
                END;
                CREATE TRIGGER IF NOT EXISTS cloud_summary_delete AFTER DELETE ON cloud_library_summary BEGIN
                  DELETE FROM cloud_library_index WHERE recording=old.recording AND account=old.account;
                END;
                INSERT OR IGNORE INTO cloud_library_index SELECT recording,account,
                  json_extract(data,'$.title'),json_extract(data,'$.channel_name'),json_extract(data,'$.event_start')
                  FROM cloud_library_summary WHERE json_valid(data);''')

    def _where(self, search='', collection=None):
        config=self.cloud.config()
        if not config:return None,[]
        sql='i.account=?';args=[identity(config)]
        if search:
            text=str(search).strip()[:200]
            text='%'+text.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%'
            sql+=" AND (i.title LIKE ? ESCAPE '\\' OR i.channel LIKE ? ESCAPE '\\')";args.extend((text,text))
        if collection is not None:sql+=' AND i.channel=?';args.append(str(collection)[:512])
        return sql,args

    def count(self, search='', collection=None):
        where,args=self._where(search,collection)
        if where is None:return 0
        with self.store.connect() as db:return db.execute('SELECT COUNT(*) FROM cloud_library_index i WHERE '+where,args).fetchone()[0]

    def page(self, search='', offset=0, limit=50, collection=None, local_state=True):
        """All cached recordings remain reachable, loading at most 100 per page."""
        where,args=self._where(search,collection)
        if where is None:return []
        limit=max(1,min(100,int(limit)));offset=max(0,int(offset))
        with self.store.connect() as db:
            rows=db.execute('''SELECT s.data,s.refreshed FROM cloud_library_index i
                JOIN cloud_library_summary s ON s.account=i.account AND s.recording=i.recording WHERE '''+where+
                ' ORDER BY i.event_start DESC,i.recording LIMIT ? OFFSET ?',args+[limit,offset]).fetchall()
            result=[]
            for row in rows:
                try:
                    value=json.loads(row['data']);value['recording_state']=value['state'];value['state']='cached'
                    value['refreshed']=row['refreshed'];result.append(value)
                except (ValueError,KeyError,TypeError):continue
            if not local_state:self._thumbnails(result,identity(self.cloud.config()),db)
        return self.page_states(result) if local_state else result

    def _thumbnails(self,items,account,db=None):
        ids=[r['id'] for r in items];cached=self.art.batch_local(ids,account,db=db)
        local=self.art.batch_local(ids,db=db)
        for row in items:row['thumbnail']=cached.get(row['id'],local.get(row['id'],''))
        return items

    @network_serialized
    def warm_preview(self,recording,allowed=lambda:True):
        """Idle worker only: validate folder identity, image and both digests."""
        config=self.cloud.config()
        if not config or not allowed():return ''
        account=identity(config);cached=self.art.local(recording,account)
        if cached:return cached
        if self.preview_failed.get(str(recording),0)>time.monotonic():return ''
        try:
            client,item,_=self._recording(recording)
            preview=item.get('preview')
            if not preview or not allowed():return ''
            data=client.fetch_bytes(int(preview['fileid']),512*1024)
            if not allowed() or self.cloud.config()!=config:return ''
            return self.art.put(recording,data,account,preview)
        except Exception:
            if len(self.preview_failed)>=512:self.preview_failed.clear()
            self.preview_failed[str(recording)]=time.monotonic()+900
            return ''

    def warm_previews(self,allowed=lambda:True,limit=1):
        config=self.cloud.config()
        if not config or not allowed():return 0
        account=identity(config);warmed=attempted=0
        with self.store.connect() as db:
            rows=db.execute("SELECT recording FROM cloud_library_summary WHERE account=? AND json_valid(data) AND json_type(data,'$.preview')='object' ORDER BY refreshed DESC LIMIT 100",(account,)).fetchall()
        for row in rows:
            if not allowed() or attempted>=max(0,min(4,int(limit))):break
            if self.art.local(row['recording'],account) or self.preview_failed.get(row['recording'],0)>time.monotonic():continue
            attempted+=1
            if self.warm_preview(row['recording'],allowed):warmed+=1
        return warmed

    def collections(self, search='', offset=0, limit=100):
        where,args=self._where(search)
        if where is None:return []
        with self.store.connect() as db:
            return [dict(row) for row in db.execute('SELECT i.channel AS name,COUNT(*) AS count FROM cloud_library_index i WHERE '+where+' GROUP BY i.channel ORDER BY i.channel COLLATE NOCASE LIMIT ? OFFSET ?',args+[max(1,min(100,int(limit))),max(0,int(offset))])]

    def collection(self, name, offset=0, limit=50):return self.page(collection=name,offset=offset,limit=limit)

    def _state(self, item, states):
        try:
            row=self.cloud.timers.get(item['id']);local=bool(row and self.cloud.timers.files(row))
        except Exception:local=False
        state=states.get(item['id'])
        if not local:return 'cloud-only'
        if state and state['parts'] and state['total']==state['good']:return 'verified'
        if state and state['uploading']:return 'uploading'
        if state and state['retry']:return 'retry'
        return 'local'

    def page_states(self, items):
        """Enrich one visible page, with two batch reads and no cloud requests."""
        items=[dict(item) for item in items[:500]]
        config=self.cloud.config()
        if not config:return []
        ids=[item['id'] for item in items]
        if not ids:return []
        placeholders=','.join('?' for _ in ids);account=identity(config)
        with self.store.connect() as db:
            local={row['id']:dict(row) for row in db.execute('SELECT * FROM recordings WHERE id IN ('+placeholders+')',ids)}
            states={row['recording']:dict(row) for row in db.execute("""SELECT recording,COUNT(*) total,
                SUM(CASE WHEN state='uploaded' AND verified=1 THEN 1 ELSE 0 END) good,
                SUM(CASE WHEN filename LIKE 'part-%' THEN 1 ELSE 0 END) parts,
                MAX(state='uploading') uploading,MAX(state='retry') retry
                FROM cloud_uploads WHERE account=? AND recording IN ("""+placeholders+') GROUP BY recording',[account]+ids)}
            self._thumbnails(items,account,db)
        for item in items:
            try:available=bool(item['id'] in local and self.cloud.timers.files(local[item['id']]))
            except Exception:available=False
            state=states.get(item['id'])
            item['state']='cloud-only' if not available else 'verified' if state and state['parts'] and state['total']==state['good'] else 'uploading' if state and state['uploading'] else 'retry' if state and state['retry'] else 'local'
            item['available']=available
        return items

    def items(self, search='', limit=500, local_state=True):
        """Bounded cached summaries. Group headers need no USB probes at all."""
        config=self.cloud.config()
        if not config:return []
        account=identity(config)
        with self.store.connect() as db:
            rows=db.execute('SELECT data,refreshed FROM cloud_library_summary WHERE account=? ORDER BY refreshed DESC LIMIT ?',
                            (account,max(1,min(2000,int(limit))))).fetchall()
        results=[]
        for row in rows:
            try:
                item=json.loads(row['data'])
                if search and search.casefold() not in (item['title']+' '+item['channel_name']).casefold():continue
                item['recording_state']=item['state'];item['state']='cached'
                item['refreshed']=row['refreshed'];results.append(item)
            except (ValueError,KeyError,TypeError):continue
        results=sorted(results,key=lambda item:item['event_start'],reverse=True)
        # The legacy caller contract permits up to 2000 results; enrich in bounded
        # pages to stay below SQLite's parameter budget on the target runtime.
        if local_state:
            results=[item for offset in range(0,len(results),500) for item in self.page_states(results[offset:offset+500])]
        return results

    def get(self, recording):
        config=self.cloud.config()
        if not config:return None
        with self.store.connect() as db:
            row=db.execute('SELECT data,refreshed FROM cloud_library WHERE recording=? AND account=?',(recording,identity(config))).fetchone()
        if not row:return None
        try:
            item=json.loads(row['data']);item['recording_state']=item['state']
            item['state']=self.cloud.status(recording);item['refreshed']=row['refreshed']
            item['parts_count']=len(item['parts']);item['duration']=sum(float(part.get('duration',0)) for part in item['parts'])
            self._thumbnails([item],identity(config))
            return item
        except (ValueError,KeyError,TypeError):return None

    @network_serialized
    def refresh(self, allowed=lambda:True):
        """Discover all boxes' verified manifests. Partial/offline scans keep cache."""
        if not self.lock.acquire(blocking=False):return False
        try:
            config=self.cloud.config()
            if not config:raise CloudError('Connect pCloud first.')
            account=identity(config);client=self.cloud.client_factory(config)
            if not allowed():raise UploadPaused('Cloud library refresh paused while the TV is busy.')
            root=client.folder(0,ROOT_FOLDER)
            if not allowed():raise UploadPaused('Cloud library refresh paused while the TV is busy.')
            folders=client.list_folder(root)
            seen=set();count=0
            for folder in folders:
                if not allowed():raise UploadPaused('Cloud library refresh paused while the TV is busy.')
                if not folder.get('isfolder'):continue
                try:
                    folderid=int(folder['folderid']);contents=client.list_folder(folderid)
                    meta=next((item for item in contents if item.get('name')==MANIFEST and not item.get('isfolder')),None)
                    if not meta:
                        # A confirmed absent marker removes only this folder's stale cache.
                        with self.store.connect() as db:
                            stale=db.execute('SELECT recording FROM cloud_library WHERE account=? AND folderid=?',(account,folderid)).fetchall()
                            db.execute('DELETE FROM cloud_library WHERE account=? AND folderid=?',(account,folderid))
                            for old in stale:db.execute('DELETE FROM cloud_library_summary WHERE recording=? AND account=?',(old['recording'],account))
                        continue  # Legacy 0.3 folders become visible after checksum upgrade.
                    raw=client.fetch_bytes(int(meta['fileid']),8*1024*1024)
                    item=validate_manifest(json.loads(raw),folderid,contents)
                    # Do not let an account change populate a different account's view.
                    current=self.cloud.config()
                    if not current or identity(current)!=account:raise UploadPaused('Cloud account changed during refresh.')
                    with self.store.connect() as db:
                        db.execute('INSERT OR REPLACE INTO cloud_library VALUES(?,?,?,?,?,?)',
                            (item['id'],account,folderid,int(meta['fileid']),json.dumps(item),int(time.time())))
                        summary={key:value for key,value in item.items() if key!='parts'}
                        summary['parts_count']=len(item['parts']);summary['duration']=sum(part['duration'] for part in item['parts'])
                        db.execute('INSERT OR REPLACE INTO cloud_library_summary VALUES(?,?,?,?)',(item['id'],account,json.dumps(summary),int(time.time())))
                    seen.add(item['id']);count+=1
                except UploadPaused:raise
                except (ValueError,KeyError,TypeError,CloudError):
                    # A damaged/legacy folder is isolated; never overwrite a good cached record.
                    continue
            present={int(folder['folderid']) for folder in folders if folder.get('isfolder') and 'folderid' in folder}
            with self.store.connect() as db:
                old=db.execute('SELECT recording,folderid FROM cloud_library WHERE account=?',(account,)).fetchall()
                for cached in old:
                    if cached['folderid'] not in present:
                        db.execute('DELETE FROM cloud_library WHERE recording=? AND account=?',(cached['recording'],account))
                        db.execute('DELETE FROM cloud_library_summary WHERE recording=? AND account=?',(cached['recording'],account))
            self.store.set_meta('cloud_library_status','Cloud library refreshed · %d recordings'%count)
            return count
        except UploadPaused:raise
        except CloudError:raise
        except Exception:
            raise CloudError('Cloud library unavailable. The saved library is still available.') from None
        finally:self.lock.release()

    @network_serialized
    def _recording(self, recording):
        config=self.cloud.config();item=self.get(recording)
        if not config or not item:raise CloudError('The cloud recording is unavailable. Refresh the library.')
        client=self.cloud.client_factory(config)
        contents=client.list_folder(item['folderid'])
        # Validate current file IDs and sizes before issuing playback/download/delete requests.
        manifest=dict(item,state=item['recording_state'])
        return client,validate_manifest(manifest,item['folderid'],contents),contents

    @network_serialized
    def playback(self, recording):
        client,item,_=self._recording(recording)
        return [client.file_link(part['fileid'])['url'] for part in item['parts']]

    @network_serialized
    def download(self, recording, destination, allowed=lambda:True):
        """Download complete verified parts; completed parts are checkpoints on retry."""
        client,item,_=self._recording(recording)
        destination=Path(destination).resolve()
        if not destination.is_dir():raise CloudError('Choose an existing USB download folder.')
        target=destination/('SofaTV-'+recording)
        if target.is_symlink():raise CloudError('The download folder is invalid.')
        target.mkdir(exist_ok=True,mode=0o700)
        needed=sum(part['size'] for part in item['parts'] if not (target/part['filename']).is_file())
        if shutil.disk_usage(destination).free<needed+512*1024*1024:
            raise CloudError('Not enough USB space for the cloud recording and a 512 MiB reserve.')
        paths=[]
        for part in item['parts']:
            if not allowed():raise UploadPaused('Cloud download paused while the TV is busy.')
            path=target/part['filename']
            if path.exists():
                existing=file_digests(path,allowed)
                if all(existing[key]==part[key] for key in ('size','sha1','sha256')):
                    paths.append(path);continue
            paths.append(client.download_file(part['fileid'],path,part,allowed))
        from .core import atomic_json
        atomic_json(target/'programme.json',{key:item[key] for key in ('title','channel_name','event_start','event_stop')})
        self.store.set_meta('cloud_library_status','Downloaded verified recording · cloud copy kept')
        return paths

    @network_serialized
    def delete(self, recording, confirmed=False):
        """Explicit cloud-only delete. It never follows arbitrary manifest file IDs."""
        if confirmed is not True:raise CloudError('Confirm cloud deletion first. Local recordings are kept.')
        client,item,contents=self._recording(recording)
        config=self.cloud.config();account=identity(config)
        # Delete the publication marker first so another box cannot discover a partly deleted recording.
        marker=next((entry for entry in contents if entry.get('name')==MANIFEST and not entry.get('isfolder')),None)
        if marker:client.call('deletefile',fileid=int(marker['fileid']))
        for part in item['parts']:client.call('deletefile',fileid=int(part['fileid']))
        if item.get('preview'):client.call('deletefile',fileid=int(item['preview']['fileid']))
        programme=next((entry for entry in contents if entry.get('name')=='programme.json' and not entry.get('isfolder')),None)
        if programme:client.call('deletefile',fileid=int(programme['fileid']))
        # Empty folder deletion refuses unknown files instead of recursively removing them.
        try:client.call('deletefolder',folderid=int(item['folderid']))
        except CloudError:pass
        with self.store.connect() as db:
            db.execute('DELETE FROM cloud_library WHERE recording=? AND account=?',(recording,account))
            db.execute('DELETE FROM cloud_library_summary WHERE recording=? AND account=?',(recording,account))
            db.execute('DELETE FROM cloud_manifests WHERE recording=? AND account=?',(recording,account))
            db.execute('DELETE FROM cloud_locations WHERE recording=? AND account=?',(recording,account))
            db.execute('DELETE FROM cloud_previews WHERE recording=? AND account=?',(recording,account))
            # Prevent idle upload from immediately recreating a deliberately deleted cloud copy.
            db.execute("UPDATE cloud_uploads SET state='removed',verified=0,message='Cloud copy removed by user' WHERE recording=? AND account=?",(recording,account))
        self.store.set_meta('cloud_library_status','Cloud recording deleted · local copy kept')
