"""Recording inventory, resume state and conservative local storage management."""
import json
import math
from pathlib import Path
import re
import shutil
import time

from .recording import Timers, RecordingError, ACTIVE, RESERVE_BYTES, SEGMENT_SECONDS, probe_transport_duration

FINAL=('complete','partial','cancelled','failed','missed')


class Library:
    def __init__(self, store, timers=None, cloud=None):
        self.store=store;self.timers=timers or Timers(store);self.cloud=cloud
        with store.connect() as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS recording_library(
                id TEXT PRIMARY KEY,position REAL DEFAULT 0,total REAL DEFAULT 0,
                part INTEGER DEFAULT 0,watched INTEGER DEFAULT 0,keep INTEGER DEFAULT 0,
                local_deleted INTEGER DEFAULT 0,updated INTEGER DEFAULT 0);''')

    def progress(self, ident):
        with self.store.connect() as db:
            row=db.execute('SELECT * FROM recording_library WHERE id=?',(ident,)).fetchone()
        value=dict(row) if row else {'id':ident,'position':0,'total':0,'part':0,'watched':0,'keep':0,'local_deleted':0,'updated':0}
        value['watched']=bool(value['watched']);value['keep']=bool(value['keep'])
        return value

    def _ensure(self, db, ident):
        if not self.timers.get(ident):raise RecordingError('This recording entry no longer exists.')
        db.execute('INSERT OR IGNORE INTO recording_library(id) VALUES(?)',(ident,))

    def set_progress(self, ident, position, total=0, part=0, watched=None):
        position,total=float(position),float(total);part=int(part)
        if not all(math.isfinite(x) and x>=0 for x in (position,total)) or part<0:
            raise RecordingError('The recording playback position is invalid.')
        if total:position=min(position,total)
        if watched is None:
            row=self.timers.get(ident)
            try:files=self.timers.files(row) if row else []
            except RecordingError:files=[]
            watched=bool(total and position>=total*.95 and row and row['state'] in FINAL)
        with self.store.connect() as db:
            self._ensure(db,ident)
            db.execute('UPDATE recording_library SET position=?,total=?,part=?,watched=?,updated=? WHERE id=?',
                       (position,total,part,int(bool(watched)),int(time.time()),ident))
        return self.progress(ident)

    def set_watched(self, ident, watched):
        with self.store.connect() as db:
            self._ensure(db,ident);db.execute('UPDATE recording_library SET watched=?,updated=? WHERE id=?',
                                            (int(bool(watched)),int(time.time()),ident))

    def set_keep(self, ident, keep):
        with self.store.connect() as db:
            self._ensure(db,ident);db.execute('UPDATE recording_library SET keep=?,updated=? WHERE id=?',
                                            (int(bool(keep)),int(time.time()),ident))

    def _cloud_jobs(self, ident):
        with self.store.connect() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cloud_uploads'").fetchone():return []
            return [dict(r) for r in db.execute('SELECT * FROM cloud_uploads WHERE recording=?',(ident,))]

    def is_verified(self, ident):
        if self.cloud is not None:return self.cloud.is_verified(ident)
        jobs=[j for j in self._cloud_jobs(ident) if j['filename'].startswith('part-')]
        return bool(jobs) and all(j['state']=='uploaded' and j.get('verified')==1 for j in jobs)

    def items(self, view='all', search='', offset=0, limit=200):
        groups={'upcoming':('scheduled',),'recording':('recording','interrupted','cancelling'),
                'recorded':('complete','partial','cancelled'), 'failed':('failed','missed')}
        view=str(view).lower();states=groups.get(view);query=str(search).casefold().strip()
        offset=max(0,int(offset));limit=max(1,min(500,int(limit)));where=[];args=[]
        if states:
            where.append('r.state IN ('+','.join('?' for _ in states)+')');args.extend(states)
        if query:
            where.append("LOWER(r.title||' '||r.channel_name) LIKE ? ESCAPE '\\'")
            args.append('%'+query.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%')
        order='ASC' if view in ('upcoming','recording') else 'DESC'
        with self.store.connect() as db:
            sql='SELECT r.* FROM recordings r'+(' WHERE '+' AND '.join(where) if where else '')+' ORDER BY r.start '+order+' LIMIT ? OFFSET ?'
            rows=[dict(r) for r in db.execute(sql,args+[limit,offset])]
        result=[]
        for row in rows:
            if query and query not in (row['title']+' '+row['channel_name']).casefold():continue
            progress=self.progress(row['id']);verified=self.is_verified(row['id'])
            if progress['local_deleted'] and not verified:continue
            try:files=self.timers.files(row)
            except (RecordingError,OSError):files=[]
            row.update(progress);row['available']=bool(files);row['files']=[str(p) for p in files]
            row['cloud_verified']=verified
            row['storage']='Local + pCloud' if files and verified else 'pCloud only' if verified else 'Local' if files else 'Drive unavailable' if row['bytes'] else 'No video'
            row['duration']=max(0,row['event_stop']-row['event_start'])
            result.append(row)
        if view in ('upcoming','recording'):return sorted(result,key=lambda r:r['start'])
        return sorted(result,key=lambda r:r['start'],reverse=True)

    def delete(self, ident, allow_kept=False):
        row=self.timers.get(ident)
        if not row:raise RecordingError('This recording entry no longer exists.')
        if self.store.meta('playing_recording')==ident:raise RecordingError('Stop playback before deleting this recording.')
        if row['state'] in ACTIVE:raise RecordingError('Cancel or finish this recording before deleting its files.')
        if self.progress(ident)['keep'] and not allow_kept:raise RecordingError('Remove Keep forever before deleting this recording.')
        if any(j['state']=='uploading' for j in self._cloud_jobs(ident)):
            raise RecordingError('Pause pCloud uploads before deleting this recording.')
        if not re.fullmatch(r'[a-f0-9]{32}',ident):raise RecordingError('This recording identifier is invalid.')
        base=self.timers.check_volume(row['folder'],row['volume'],reserve=False)
        directory=base/('SofaTV-'+ident)
        if directory.is_symlink():raise RecordingError('The recording folder is not a regular local folder.')
        try:
            if directory.exists():shutil.rmtree(directory)
        except OSError:raise RecordingError('The recording drive could not delete these files.') from None
        with self.store.connect() as db:
            self._ensure(db,ident)
            db.execute('UPDATE recording_library SET local_deleted=1,updated=? WHERE id=?',(int(time.time()),ident))
        return {'local_deleted':True,'cloud_copy_kept':self.is_verified(ident)}

    def segment_entries(self, ident):
        row=self.timers.get(ident)
        if not row:return []
        try:files=[p for p in self.timers.files(row) if not p.is_symlink() and p.is_file() and p.stat().st_size]
        except (RecordingError,OSError):return []
        if not files:return []
        try:
            saved=json.loads((files[0].parent/'parts.json').read_text()).get('parts',[])
            saved={p['filename']:p for p in saved if isinstance(p,dict) and re.fullmatch(r'part-[0-9]+\.ts',p.get('filename',''))}
        except (OSError,ValueError,KeyError,TypeError):saved={}
        active=row['state'] in ACTIVE
        total=sum(p.stat().st_size for p in files);result=[]
        for path in files:
            meta=saved.get(path.name)
            if active and (not meta or meta.get('closed') is not True):continue
            try:duration=float(meta['duration']) if meta else None
            except (ValueError,TypeError,KeyError):duration=None
            estimated=bool(meta.get('estimated',False)) if meta else True
            if duration is None or not math.isfinite(duration) or duration<=0:
                duration=probe_transport_duration(path)
                if duration:estimated=False
                else:
                    duration=max(.001,(row['event_stop']-row['event_start'])*path.stat().st_size/max(1,total));estimated=True
            result.append({'filename':path.name,'duration':duration,'closed':True,'estimated':estimated})
        return result

    def chase_manifest(self, ident, force_end=False):
        row=self.timers.get(ident)
        if not row:raise RecordingError('This recording entry no longer exists.')
        entries=self.segment_entries(ident)
        target=max([SEGMENT_SECONDS]+[math.ceil(p['duration']) for p in entries])
        lines=['#EXTM3U','#EXT-X-VERSION:3','#EXT-X-TARGETDURATION:'+str(target),
               '#EXT-X-MEDIA-SEQUENCE:0','#EXT-X-PLAYLIST-TYPE:'+('VOD' if force_end else 'EVENT')]
        for index,entry in enumerate(entries):
            if index:lines.append('#EXT-X-DISCONTINUITY')
            lines.extend(('#EXTINF:%.6f,'%entry['duration'],entry['filename']))
        if force_end or row['state'] not in ACTIVE:lines.append('#EXT-X-ENDLIST')
        return '\n'.join(lines)+'\n'

    def capacity(self, bitrate_mbps=10, now=None):
        now=int(time.time()) if now is None else int(now)
        try:
            bitrate=max(.1,min(1000,float(bitrate_mbps)))
            if not math.isfinite(bitrate):raise ValueError()
        except (TypeError,ValueError):raise RecordingError('Enter a valid estimated bitrate.') from None
        options=self.timers.options()
        if not options['folder']:return {'available':False,'message':'Choose a USB recording folder first.'}
        try:
            path=self.timers.check_volume(options['folder'],options['volume'],reserve=False)
            usage=shutil.disk_usage(path)
        except (RecordingError,OSError):return {'available':False,'message':'Reconnect the selected recording drive.'}
        usable=max(0,usage.free-RESERVE_BYTES);bytes_per_second=bitrate*1000000/8
        pending=sum(max(0,r['stop']-max(now,r['start'])) for r in self.timers.list(ACTIVE))
        estimated=int(pending*bytes_per_second)
        return {'available':True,'total_bytes':usage.total,'free_bytes':usage.free,'reserve_bytes':RESERVE_BYTES,
                'usable_bytes':usable,'estimated_hours':usable/bytes_per_second/3600,
                'pending_estimated_bytes':estimated,'enough_for_pending':estimated<=usable,
                'bitrate_mbps':bitrate,'message':'Capacity is an estimate; actual channel bitrate varies.'}

    def cleanup(self, max_age_days=30, cloud_verified_only=True, watched_only=True, now=None):
        # This operation is opt-in. No background caller enables retention by default.
        days=int(max_age_days)
        if not 1<=days<=3650:raise RecordingError('Choose a retention period between one day and ten years.')
        now=int(time.time()) if now is None else int(now);removed=[];skipped=[]
        for row in self.timers.list(FINAL):
            if row['event_stop']>now-days*86400:continue
            progress=self.progress(row['id'])
            if progress['keep'] or progress['local_deleted'] or (watched_only and not progress['watched']):continue
            if cloud_verified_only and not self.is_verified(row['id']):continue
            try:self.delete(row['id'])
            except RecordingError:skipped.append(row['id'])
            else:removed.append(row['id'])
        return {'deleted':removed,'skipped':skipped}
