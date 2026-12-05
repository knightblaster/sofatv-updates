"""Recording inventory, resume state and conservative local storage management."""
import json
import math
from pathlib import Path
import re
import shutil
import time

from .recording import Timers, RecordingError, ACTIVE, RESERVE_BYTES, SEGMENT_SECONDS, probe_transport_duration, account_id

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
            columns={r[1] for r in db.execute('PRAGMA table_info(cloud_uploads)')}
            if 'account' in columns:
                account=self._cloud_account()
                if not account:return []
                return [dict(r) for r in db.execute('SELECT * FROM cloud_uploads WHERE recording=? AND account=?',(ident,account))]
            return [dict(r) for r in db.execute('SELECT * FROM cloud_uploads WHERE recording=?',(ident,))]

    def is_verified(self, ident):
        if self.cloud is not None:return self.cloud.is_verified(ident)
        jobs=[j for j in self._cloud_jobs(ident) if j['filename'].startswith('part-')]
        return bool(jobs) and all(j['state']=='uploaded' and j.get('verified')==1 for j in jobs)

    def _cloud_account(self):
        if self.cloud is not None:
            config=self.cloud.config()
        else:
            try:config=json.loads((self.store.directory/'pcloud.json').read_text())
            except (OSError,ValueError):config=None
        if not isinstance(config,dict):return None
        try:
            if config['host'] not in ('api.pcloud.com','eapi.pcloud.com') or int(config['userid'])<=0:return None
            return config['host']+':'+str(int(config['userid']))
        except (KeyError,ValueError,TypeError):return None

    def _inventory(self, db, view, search='', group_title=None):
        """One bounded, indexed projection instead of per-item database opens."""
        db.create_function('sofatv_fold',1,lambda value:' '.join(str(value or '').casefold().split()),deterministic=True)
        tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        groups={'upcoming':('scheduled',),'recording':('recording','interrupted','cancelling'),
                'recorded':('complete','partial','cancelled'),'continue':('complete','partial','cancelled'), 'failed':('failed','missed')}
        joins=' LEFT JOIN recording_library l ON l.id=r.id';params=[]
        series="''";is_series='0';group_key="'title:'||r.account||':'||sofatv_fold(r.title)"
        if 'recording_rules' in tables:
            joins+=" LEFT JOIN recording_rules q ON q.id=r.rule_id AND q.account=r.account AND q.kind='series'"
            series="COALESCE(q.title,'')";is_series='CASE WHEN q.id IS NOT NULL THEN 1 ELSE 0 END'
            group_key="CASE WHEN q.id IS NOT NULL THEN 'series:'||q.account||':'||q.id ELSE 'title:'||r.account||':'||sofatv_fold(r.title) END"
        episode="''"
        if 'programme_metadata' in tables:
            joins+=' LEFT JOIN channels c ON c.id=r.channel_id AND r.account=?'
            epg='c.epg_id'
            if 'channel_options' in tables:
                joins+=' LEFT JOIN channel_options co ON co.id=c.id AND co.account=r.account'
                epg="COALESCE(NULLIF(co.epg_id,''),c.epg_id)"
            joins+=' LEFT JOIN programme_metadata m ON m.channel='+epg+' AND m.start=r.event_start'
            params.append(account_id(self.store.config()));episode="COALESCE(m.episode_id,'')"
        upload_select='0 AS cloud_files,0 AS cloud_good,0 AS cloud_parts,0 AS cloud_bytes,0 AS uploaded_bytes,0 AS cloud_uploading,0 AS cloud_retry,0 AS cloud_queued'
        verified='0'
        if 'cloud_uploads' in tables:
            columns={r[1] for r in db.execute('PRAGMA table_info(cloud_uploads)')}
            account=self._cloud_account()
            # Legacy no-account fixtures can be inspected, but modern rows always
            # require the currently linked pCloud identity before claiming a backup.
            if 'account' not in columns or account:
                where=' WHERE account=?' if 'account' in columns else ''
                if where:params.append(account)
                size='size' if 'size' in columns else '0'
                joins+=""" LEFT JOIN (SELECT recording,COUNT(*) files,
                    SUM(CASE WHEN state='uploaded' AND verified=1 THEN 1 ELSE 0 END) good,
                    SUM(CASE WHEN filename LIKE 'part-%' THEN 1 ELSE 0 END) parts,
                    SUM("""+size+""") bytes,
                    SUM(CASE WHEN state='uploaded' AND verified=1 THEN """+size+""" ELSE 0 END) uploaded,
                    SUM(CASE WHEN state='uploading' THEN 1 ELSE 0 END) uploading,
                    SUM(CASE WHEN state='retry' THEN 1 ELSE 0 END) retry,
                    SUM(CASE WHEN state='queued' THEN 1 ELSE 0 END) queued
                    FROM cloud_uploads"""+where+" GROUP BY recording) u ON u.recording=r.id"
                upload_select=','.join('COALESCE(u.'+a+',0) AS '+b for a,b in (
                    ('files','cloud_files'),('good','cloud_good'),('parts','cloud_parts'),('bytes','cloud_bytes'),
                    ('uploaded','uploaded_bytes'),('uploading','cloud_uploading'),('retry','cloud_retry'),('queued','cloud_queued')))
                verified='(COALESCE(u.parts,0)>0 AND u.files=u.good)'
        fields="r.*,COALESCE(l.position,0) position,COALESCE(l.total,0) total,COALESCE(l.part,0) part,COALESCE(l.watched,0) watched,COALESCE(l.keep,0) keep,COALESCE(l.local_deleted,0) local_deleted"
        fields+=','+series+' AS series_title,'+episode+' AS episode_id,'+group_key+' AS group_key,'+is_series+' AS series,'+upload_select+','+verified+' AS cloud_verified'
        conditions=['(COALESCE(l.local_deleted,0)=0 OR '+verified+')']
        if view=='continue':conditions.extend(('COALESCE(l.position,0)>0','COALESCE(l.watched,0)=0'))
        states=groups.get(str(view).lower())
        if states:conditions.append('r.state IN ('+','.join('?' for _ in states)+')');params.extend(states)
        search=' '.join(str(search).casefold().split())
        if search:conditions.append("INSTR(sofatv_fold(r.title||' '||r.channel_name),?)>0");params.append(search)
        if group_title is not None:conditions.append(group_key+'=?');params.append(str(group_title))
        return 'SELECT '+fields+' FROM recordings r'+joins+' WHERE '+' AND '.join(conditions),params

    def groups(self, view='recorded', search='', offset=0, limit=200):
        """Globally grouped summaries; `key` can be passed to items(group_title=...)."""
        offset=max(0,int(offset));limit=max(1,min(500,int(limit)))
        order='ASC' if view in ('upcoming','recording') else 'DESC'
        with self.store.connect() as db:
            sql,args=self._inventory(db,view,search)
            sql="""SELECT group_key AS key,CASE WHEN MAX(series)=1 THEN MIN(series_title) ELSE MIN(title) END title,
                COUNT(*) count,MAX(series) series,MAX(start) last_start,SUM(watched) watched,
                SUM(CASE WHEN position>0 AND watched=0 THEN 1 ELSE 0 END) in_progress
                FROM ("""+sql+') GROUP BY group_key ORDER BY last_start '+order+' LIMIT ? OFFSET ?'
            return [dict(r) for r in db.execute(sql,args+[limit,offset])]

    def items(self, view='all', search='', offset=0, limit=200, group_title=None):
        offset=max(0,int(offset));limit=max(1,min(500,int(limit)))
        order='ASC' if view in ('upcoming','recording') else 'DESC'
        with self.store.connect() as db:
            sql,args=self._inventory(db,view,search,group_title)
            rows=[dict(r) for r in db.execute(sql+(' ORDER BY COALESCE(l.updated,0) DESC,r.start DESC' if view=='continue' else ' ORDER BY r.start '+order)+' LIMIT ? OFFSET ?',args+[limit,offset])]
        for row in rows:
            try:files=self.timers.files(row)
            except (RecordingError,OSError):files=[]
            row['watched']=bool(row['watched']);row['keep']=bool(row['keep']);row['cloud_verified']=bool(row['cloud_verified'])
            row['available']=bool(files);row['files']=[str(p) for p in files]
            verified=row['cloud_verified']
            row['cloud_progress']={'files':row['cloud_files'],'verified':row['cloud_good'],'bytes':row['cloud_bytes'],'uploaded_bytes':row['uploaded_bytes']}
            row['cloud_status']='verified' if verified and files else 'cloud-only' if verified else 'uploading' if row['cloud_uploading'] else 'retry' if row['cloud_retry'] else 'queued' if row['cloud_queued'] else 'local' if files else 'unavailable'
            row['storage']='Local + pCloud' if files and verified else 'pCloud only' if verified else 'Local' if files else 'Drive unavailable' if row['bytes'] else 'No video'
            row['duration']=max(0,row['event_stop']-row['event_start'])
        return rows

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
