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
        return sanitized
    except (KeyError,TypeError,ValueError,OverflowError):
        raise CloudError('The cloud recording manifest is invalid or incomplete.') from None


class CloudLibrary:
    def __init__(self, cloud):
        self.cloud=cloud;self.store=cloud.store
        self.lock=threading.Lock()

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
            # Prevent idle upload from immediately recreating a deliberately deleted cloud copy.
            db.execute("UPDATE cloud_uploads SET state='removed',verified=0,message='Cloud copy removed by user' WHERE recording=? AND account=?",(recording,account))
        self.store.set_meta('cloud_library_status','Cloud recording deleted · local copy kept')
