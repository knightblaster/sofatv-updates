"""Persistent series, keyword and local-time weekly recording rules.

Rules live beyond the current provider guide. Metadata-dependent matching stays
pending when the provider does not identify episodes or new/repeated airings.
"""
import datetime as dt
import hashlib
import json
import secrets
import time

from .core import clean_text
from .recording import Timers, RecordingError, ConflictError, account_id


def normalized(value):
    return ' '.join(str(value or '').casefold().split())


class Rules:
    def __init__(self, store, timers=None):
        self.store=store;self.timers=timers or Timers(store)
        with store.connect() as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS recording_rules(
                id TEXT PRIMARY KEY,account TEXT,kind TEXT,title TEXT,options TEXT,
                enabled INTEGER DEFAULT 1,created INTEGER,message TEXT DEFAULT '');
                CREATE TABLE IF NOT EXISTS rule_airings(
                rule_id TEXT,airing TEXT,timer_id TEXT,PRIMARY KEY(rule_id,airing));''')

    def add(self, kind, title, config, channel_id='', keyword='', weekdays=None,
            minute=0, duration=3600, before=120, after=900, priority=0, new_only=False):
        if not config:raise RecordingError('Set up the provider account first.')
        if kind not in ('series','keyword','weekly','team','league'):raise RecordingError('Choose series, keyword, sports or weekly recording.')
        title=clean_text(title,160);keyword=clean_text(keyword,160)
        if not title:raise RecordingError('Enter a recording rule name.')
        weekdays=sorted(set(int(x) for x in (weekdays if weekdays is not None else range(7))))
        minute,duration,before,after,priority=map(int,(minute,duration,before,after,priority))
        if not (0<=minute<1440 and 1<=duration<=48*3600 and 0<=before<=10800 and 0<=after<=10800
                and weekdays and all(0<=x<=6 for x in weekdays)):
            raise RecordingError('Check the rule days, local time, duration and padding.')
        if kind=='weekly' and not channel_id:raise RecordingError('Choose a channel for a weekly timer.')
        if kind in ('keyword','team','league') and not keyword:keyword=title if kind in ('team','league') else ''
        if kind in ('keyword','team','league') and not keyword:raise RecordingError('Enter a programme title, team or league.')
        if channel_id and not self.store.channel(channel_id):raise RecordingError('That channel is no longer available.')
        options={'channel_id':str(channel_id),'keyword':keyword,'weekdays':weekdays,'minute':minute,
                 'duration':duration,'before':before,'after':after,'priority':max(-100,min(100,priority)),
                 'new_only':bool(new_only)}
        ident=secrets.token_hex(16)
        with self.store.connect() as db:
            db.execute('INSERT INTO recording_rules(id,account,kind,title,options,created) VALUES(?,?,?,?,?,?)',
                       (ident,account_id(config),kind,title,json.dumps(options),int(time.time())))
        return ident

    def list(self, config=None):
        with self.store.connect() as db:
            rows=[dict(r) for r in db.execute('SELECT * FROM recording_rules ORDER BY created,id')]
        result=[]
        for row in rows:
            if config is not None and row['account']!=account_id(config):continue
            row['options']=json.loads(row['options']);row.update(row['options']);row['enabled']=bool(row['enabled'])
            result.append(row)
        return sorted(result,key=lambda r:(-r['priority'],r['created'],r['id']))

    def set_enabled(self, ident, enabled):
        with self.store.connect() as db:
            db.execute('UPDATE recording_rules SET enabled=?,message=? WHERE id=?',
                       (int(bool(enabled)),'Enabled' if enabled else 'Paused; existing timers were kept',ident))

    def remove(self, ident, cancel_timers=False):
        with self.store.connect() as db:
            db.execute('DELETE FROM recording_rules WHERE id=?',(ident,))
            db.execute('DELETE FROM rule_airings WHERE rule_id=?',(ident,))
            if cancel_timers:
                db.execute("UPDATE recordings SET state='cancelled',message='Recording rule removed' WHERE rule_id=? AND state='scheduled' AND bytes=0",(ident,))

    def _programmes(self, now, horizon, rule=None):
        with self.store.connect() as db:
            metadata=bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='programme_metadata'").fetchone())
            select='m.episode_id,m.is_new,m.category' if metadata else "NULL AS episode_id,NULL AS is_new,'' AS category"
            join=' LEFT JOIN programme_metadata m ON m.channel=p.channel AND m.start=p.start' if metadata else ''
            where='p.stop>? AND p.start<?';args=[now,horizon]
            if rule:
                db.create_function('sofatv_fold',1,normalized,deterministic=True)
                if rule['channel_id']:where+=' AND c.id=?';args.append(rule['channel_id'])
                if rule['kind']=='series':where+=' AND sofatv_fold(p.title)=?';args.append(normalized(rule['title']))
                elif rule['kind'] in ('keyword','team','league'):
                    where+=' AND INSTR(sofatv_fold(p.title||\' \'||p.description),?)>0';args.append(normalized(rule['keyword']))
            rows=db.execute('SELECT p.*,'+select+''',c.id AS channel_id,c.name AS channel_name,c.epg_id,c.num
                FROM programmes p JOIN channels c ON c.epg_id=p.channel'''+join+'''
                WHERE '''+where+' ORDER BY p.start,c.num LIMIT 10000',args).fetchall()
        return [dict(r) for r in rows]

    def _weekly(self, rule, now, days):
        date=dt.datetime.fromtimestamp(now).date()
        channel=self.store.channel(rule['channel_id'])
        if not channel:return []
        result=[]
        for number in range(days+1):
            day=date+dt.timedelta(days=number)
            if day.weekday() not in rule['weekdays']:continue
            start=int(dt.datetime.combine(day,dt.time(rule['minute']//60,rule['minute']%60)).astimezone().timestamp())
            stop=start+rule['duration']
            if stop<=now:continue
            result.append({'channel_id':channel['id'],'channel_name':channel['name'],'epg_id':channel['epg_id'],
                           'title':rule['title'],'start':start,'stop':stop,'episode_id':None,'is_new':None})
        return result

    def expand(self, config, now=None, days=14):
        now=int(time.time()) if now is None else int(now);days=max(1,min(31,int(days)))
        result={'scheduled':0,'conflicts':0,'skipped':0,'metadata_pending':0,'errors':0,'rescheduled':0}
        if not config:return result
        for rule in self.list(config):
            if not rule['enabled']:continue
            candidates=self._weekly(rule,now,days) if rule['kind']=='weekly' else self._programmes(now,now+days*86400,rule)
            matched=0;pending=False;conflicted=False;last_error=''
            for p in candidates:
                if rule['channel_id'] and p['channel_id']!=rule['channel_id']:continue
                if rule['kind']=='series' and normalized(p['title'])!=normalized(rule['title']):continue
                if rule['kind'] in ('keyword','team','league'):
                    haystack=normalized(p['title']+' '+p.get('description',''))
                    needle=normalized(rule['keyword'])
                    if needle not in haystack:continue
                    if rule['kind'] in ('team','league'):
                        import re
                        if not re.search(r'(?<!\w)'+re.escape(needle)+r'(?!\w)',haystack):continue
                if rule['new_only']:
                    if p.get('is_new') is None or not p.get('episode_id'):
                        pending=True;continue
                    if not p['is_new']:continue
                matched+=1
                airing=str(p['channel_id'])+':'+str(p['start'])+':'+str(p['stop'])
                content='episode:'+hashlib.sha256(json.dumps([normalized(p['title']),str(p['episode_id'])]).encode()).hexdigest() if p.get('episode_id') else ''
                with self.store.connect() as db:
                    previous=db.execute('SELECT timer_id FROM rule_airings WHERE rule_id=? AND airing=?',(rule['id'],airing)).fetchone()
                    duplicate=db.execute("SELECT id,state,rule_id,event_start,event_stop FROM recordings WHERE account=? AND content_key=? AND state NOT IN ('cancelled','failed','missed') LIMIT 1",
                                         (rule['account'],content)).fetchone() if content else None
                if previous:result['skipped']+=1;continue
                if duplicate:
                    if (duplicate['rule_id']==rule['id'] and duplicate['state'] in ('recording','interrupted') and
                        rule['kind'] in ('team','league') and p['stop']>duplicate['event_stop']):
                        # Extend only a provider-identified airing, never a guess
                        # based on a repeated title or an unrelated later match.
                        try:self.timers.extend(duplicate['id'],p['stop']-duplicate['event_stop'])
                        except ConflictError:result['conflicts']+=1;conflicted=True
                        except RecordingError as exc:result['errors']+=1;last_error=str(exc)
                        else:
                            with self.store.connect() as db:
                                db.execute('INSERT OR IGNORE INTO rule_airings VALUES(?,?,?)',(rule['id'],airing,duplicate['id']))
                            result['rescheduled']+=1
                        continue
                    if (duplicate['rule_id']==rule['id'] and duplicate['state']=='scheduled' and
                        (duplicate['event_start']!=p['start'] or duplicate['event_stop']!=p['stop'])):
                        try:self.timers.edit(duplicate['id'],start=p['start'],stop=p['stop'],before=rule['before'],after=rule['after'])
                        except ConflictError:result['conflicts']+=1;conflicted=True
                        except RecordingError as exc:result['errors']+=1;last_error=str(exc)
                        else:
                            with self.store.connect() as db:db.execute('INSERT OR IGNORE INTO rule_airings VALUES(?,?,?)',(rule['id'],airing,duplicate['id']))
                            result['rescheduled']+=1
                    else:result['skipped']+=1
                    continue
                channel={'id':p['channel_id'],'name':p['channel_name']}
                try:
                    ident=self.timers.schedule(channel,p['title'],p['start'],p['stop'],config,
                        before=rule['before'],after=rule['after'],priority=rule['priority'],
                        rule_id=rule['id'],content_key=content,now=now)
                except ConflictError:
                    result['conflicts']+=1;conflicted=True;continue
                except RecordingError as exc:
                    # A timer created manually or concurrently already covers this airing.
                    with self.store.connect() as db:
                        existing=db.execute('SELECT id FROM recordings WHERE account=? AND channel_id=? AND event_start=? AND event_stop=?',
                            (rule['account'],p['channel_id'],p['start'],p['stop'])).fetchone()
                    if not existing:
                        last_error=str(exc);result['errors']+=1;continue
                    ident=existing['id'];result['skipped']+=1
                else:result['scheduled']+=1
                with self.store.connect() as db:
                    db.execute('INSERT OR IGNORE INTO rule_airings VALUES(?,?,?)',(rule['id'],airing,ident))
            message=('Some matching events conflict; review Upcoming recordings.' if conflicted else
                     last_error if last_error else
                     'New-only is waiting for provider episode/new-airing metadata.' if pending else
                     'Matching airings scheduled; rule continues beyond the current guide.' if matched else
                     'Waiting for matching programmes in the provider guide. Sports require matching guide text; use padding or Extend when live event status is unavailable.' if rule['kind'] in ('team','league') else
                     'Waiting for matching programmes in the provider guide.')
            if pending:result['metadata_pending']+=1
            with self.store.connect() as db:db.execute('UPDATE recording_rules SET message=? WHERE id=?',(message,rule['id']))
        return result
