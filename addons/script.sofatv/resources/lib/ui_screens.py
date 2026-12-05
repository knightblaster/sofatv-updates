"""Native, remote-first guide, recording library and playback controls.

Only SQLite/cache reads occur on the GUI thread. Provider/cloud operations are
commands for the long-lived service, never blocking network calls here.
"""
import datetime as dt
import json
from pathlib import Path
import time

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

from .core import clean_text
from .recording import Timers, RecordingError, ACTIVE
from .dvr import Rules
from .library import Library
from .experience import Experience
from .cloud import Cloud, CloudError
from .cloud_library import CloudLibrary
from .ui_models import guide_start, guide_rows, cell_geometry, nearest_cell, GRID_ROWS, GRID_CELLS, GRID_SPAN, recording_subtitle, playback_request, local_art

ROOT=Path(xbmcvfs.translatePath(xbmcaddon.Addon().getAddonInfo('path')))


def stamp(value):
    return time.strftime('%a %d %b, %H:%M',time.localtime(value))


def prompt(value,title,hidden=False):
    keyboard=xbmc.Keyboard(str(value),title,hidden);keyboard.doModal()
    return keyboard.getText() if keyboard.isConfirmed() else None


def notify(message):
    xbmcgui.Dialog().notification('SofaTV',message,time=5000)


def error(message):
    xbmcgui.Dialog().ok('SofaTV',str(message))


def rpc(method,params=None):
    value=json.loads(xbmc.executeJSONRPC(json.dumps({'jsonrpc':'2.0','id':1,'method':method,'params':params or {}})))
    return value.get('result')


def choose_padding():
    chosen=xbmcgui.Dialog().select('Extra recording time',[
        'No padding','2 minutes before / 15 minutes after','Sports · 5 minutes before / 30 minutes after'],preselect=1)
    return ((0,0),(120,900),(300,1800))[chosen] if chosen>=0 else None


def schedule_programme(store,channel,programme):
    padding=choose_padding()
    if padding is None:return False
    try:
        timers=Timers(store)
        capacity=Library(store,timers).capacity(Experience(store).prefs().get('bitrate_mbps',10))
        estimate=(programme['stop']-programme['start']+sum(padding))*Experience(store).prefs().get('bitrate_mbps',10)*1000000/8
        if capacity.get('available') and estimate+capacity.get('pending_estimated_bytes',0)>capacity.get('usable_bytes',0):
            if not xbmcgui.Dialog().yesno('Recording space may be insufficient',
                'This event needs about %.1f GiB including padding, plus existing timers. The estimate depends on channel bitrate. Continue scheduling?'%(estimate/1024**3)):return False
        try:
            timers.schedule(channel,programme['title'],programme['start'],programme['stop'],store.config(),*padding)
        except RecordingError as exc:
            conflicts=getattr(exc,'conflicts',None)
            if not conflicts:raise
            names='[CR]'.join('• '+r['title']+' · '+stamp(r['event_start']) for r in conflicts)
            if not xbmcgui.Dialog().yesno('Recording conflict',str(exc)+'[CR][CR]'+names+'[CR][CR]Prefer this recording over lower-priority future timers? Active recordings are protected.'):
                return False
            timers.schedule(channel,programme['title'],programme['start'],programme['stop'],store.config(),*padding,priority=10,prefer=True)
        notify('Recording scheduled');return True
    except (RecordingError,OSError,ValueError) as exc:
        error(str(exc) if isinstance(exc,RecordingError) else 'Check the recording drive and the entered times.');return False


def add_rule(store,channel,programme=None,kind='series'):
    programme=programme or {}
    title=programme.get('title',channel['name'])
    padding=choose_padding()
    if padding is None:return
    keyword=''
    if kind=='keyword':
        keyword=prompt(title,'Team or words to record')
        if not keyword:return
        title=keyword
    new_only=False
    if kind=='series':
        selected=xbmcgui.Dialog().select('Episodes to record',['All matching episodes','New episodes only · needs guide episode data'])
        if selected<0:return
        new_only=selected==1
    only_channel=xbmcgui.Dialog().yesno('Limit the recording rule?',
        'Record matches only on '+channel['name']+'?[CR]Choose No to match all channels.')
    try:
        Rules(store,Timers(store)).add(kind,title,store.config(),channel_id=channel['id'] if only_channel else '',
                                      keyword=keyword,before=padding[0],after=padding[1],new_only=new_only)
        store.command('refresh-rules');notify('Recording rule saved. Upcoming matches appear in Recordings.')
    except (RecordingError,ValueError,OSError) as exc:
        error(str(exc) if isinstance(exc,RecordingError) else 'The recording rule could not be saved.')


class ProgrammeDetails(xbmcgui.WindowXMLDialog):
    def __init__(self,*args,store,channel,programme=None,**kwargs):
        super().__init__(*args,**kwargs);self.store=store;self.channel=channel;self.programme=programme
    def onInit(self):
        p=self.programme or {}
        self.getControl(501).setLabel(p.get('title',self.channel['name']))
        self.getControl(502).setLabel(self.channel['name']+(' · '+stamp(p['start'])+' – '+time.strftime('%H:%M',time.localtime(p['stop'])) if p else ' · Live television'))
        self.getControl(503).setText(p.get('description') or 'No description was supplied by the provider.')
        artwork=local_art(p.get('icon',''))
        self.getControl(504).setVisible(bool(artwork))
        self.getControl(503).setWidth(1010 if artwork else 1388)
        if artwork:self.getControl(504).setImage(artwork)
        self.getControl(511).setLabel('Record programme' if p else 'Record now')
        available=not p or p['stop']>time.time()
        self.getControl(511).setEnabled(available);self.getControl(512).setEnabled(bool(p and available))
        self.setFocusId(510)
    def onClick(self,ident):
        if ident==510:
            self.store.command('play',self.channel['id']);self.close()
        elif ident==511:
            if self.programme:schedule_programme(self.store,self.channel,self.programme)
            else:self.store.command('record-now',self.channel['id']);notify('Starting a recording')
            self.close()
        elif ident==512:
            add_rule(self.store,self.channel,self.programme);self.close()
        elif ident==513:
            add_rule(self.store,self.channel,self.programme,'keyword');self.close()
        elif ident==514:self.close()
    def onAction(self,action):
        if action.getId() in (10,92):self.close()


def show_programme(store,channel,programme=None):
    window=ProgrammeDetails('SofaTVDetails.xml',str(ROOT),'Default','1080i',store=store,channel=channel,programme=programme)
    window.doModal();del window


class GuideWindow(xbmcgui.WindowXML):
    def __init__(self,*args,store,channel_id=None,**kwargs):
        super().__init__(*args,**kwargs);self.store=store;self.experience=Experience(store)
        self.start=guide_start();self.offset=0;self.category=None;self.favourites=False
        self.rows=[];self.channels=[];self.focused_row=0;self.focused_cell=0;self.anchor=int(time.time())
        self.channel_id=channel_id;self.ready=False
    def onInit(self):
        self.ready=True;self.window_id=xbmcgui.getCurrentWindowId()
        if self.channel_id:
            all_channels=self.experience.channels(limit=100000)
            index=next((i for i,c in enumerate(all_channels) if c['id']==self.channel_id),0)
            self.offset=(index//GRID_ROWS)*GRID_ROWS;self.focused_row=index%GRID_ROWS
        self.populate()
    def populate(self, preserve_focus=False):
        old_focus=self.getFocusId() if preserve_focus else None
        self.channels=self.experience.channels(self.category,self.favourites,offset=self.offset,limit=GRID_ROWS+1)
        self.more=len(self.channels)>GRID_ROWS;self.channels=self.channels[:GRID_ROWS]
        self.rows=guide_rows(self.store,self.channels,self.start,Timers(self.store).list())
        self.getControl(301).setLabel(time.strftime('%A %d %B',time.localtime(self.start)))
        self.getControl(302).setLabel('Arrows browse · OK watch / record · Page keys change channels')
        for i in range(6):self.getControl(320+i).setLabel(time.strftime('%H:%M',time.localtime(self.start+i*1800)))
        for row in range(GRID_ROWS):
            name=self.getControl(400+row);name.setVisible(row<len(self.rows))
            if row<len(self.rows):
                channel=self.rows[row]['channel'];name.setLabel('')
                art=local_art(channel.get('icon',''))
                text=self.getControl(470+row);text.setLabel(channel['name']);text.setPosition(150 if art else 136,316+row*74);text.setWidth(204 if art else 218);text.setVisible(True)
                number=self.getControl(450+row);number.setLabel(str(channel['num']).zfill(2));number.setVisible(not bool(art))
                logo=self.getControl(460+row);logo.setVisible(bool(art))
                if art:logo.setImage(art)
            else:
                self.getControl(450+row).setVisible(False);self.getControl(460+row).setVisible(False);self.getControl(470+row).setVisible(False)
            for col in range(GRID_CELLS):
                button=self.getControl(1000+row*GRID_CELLS+col)
                cells=self.rows[row]['cells'] if row<len(self.rows) else []
                button.setVisible(col<len(cells))
                if col<len(cells):
                    cell=cells[col];x,width=cell_geometry(cell,self.start)
                    button.setPosition(x,316+row*74);button.setWidth(width)
                    text=(cell['badge']+' · ' if cell['badge'] and cell['badge']!='MORE' else '')+cell['title']
                    button.setLabel(text)
        now=time.time();line=self.getControl(350);line.setVisible(self.start<=now<self.start+GRID_SPAN)
        line.setPosition(380+int((now-self.start)*1468/GRID_SPAN),300)
        if not self.rows:
            self.getControl(303).setLabel('No channels in this view');self.getControl(304).setText('Choose a different group or refresh the channel list in Settings.');self.setFocusId(3020);return
        self.focused_row=min(self.focused_row,len(self.rows)-1)
        self.focused_cell=nearest_cell(self.rows[self.focused_row]['cells'],self.anchor)
        if preserve_focus and old_focus and old_focus>=3000:self.setFocusId(old_focus)
        else:self.focus_cell()
    def focus_cell(self):
        if self.rows:
            self.setFocusId(1000+self.focused_row*GRID_CELLS+self.focused_cell);self.details()
    def selected(self):
        if not self.rows:return None,None
        return self.rows[self.focused_row]['channel'],self.rows[self.focused_row]['cells'][self.focused_cell]
    def details(self):
        channel,cell=self.selected()
        if not cell:return
        p=cell['programme'] or {}
        self.getControl(303).setLabel(cell['title'])
        self.getControl(304).setText(channel['name']+' · '+stamp(p.get('start',cell['start']))+'[CR]'+(p.get('description') or 'No description was supplied. Choose OK for live viewing and recording options.'))
    def onFocus(self,ident):
        for row in range(len(self.rows)):
            channel=self.rows[row]['channel'];focused=ident==400+row
            self.getControl(470+row).setLabel(('[COLOR FF101A20]' if focused else '')+channel['name']+('[/COLOR]' if focused else ''))
            self.getControl(450+row).setLabel(('[COLOR FF101A20]' if focused else '')+str(channel['num']).zfill(2)+('[/COLOR]' if focused else ''))
        if 1000<=ident<1000+GRID_ROWS*GRID_CELLS:
            self.focused_row=(ident-1000)//GRID_CELLS;self.focused_cell=(ident-1000)%GRID_CELLS
            if self.focused_row<len(self.rows) and self.focused_cell<len(self.rows[self.focused_row]['cells']):
                cell=self.rows[self.focused_row]['cells'][self.focused_cell];self.anchor=(cell['start']+cell['stop'])//2;self.details()
    def onClick(self,ident):
        if 1000<=ident<1000+GRID_ROWS*GRID_CELLS:
            channel,cell=self.selected()
            if cell['badge']=='MORE':self.start=guide_start(cell['start']);self.anchor=self.start;self.populate()
            else:show_programme(self.store,channel,cell['programme']);self.populate()
        elif 400<=ident<400+GRID_ROWS:
            self.store.command('play',self.channels[ident-400]['id']);self.close()
        elif ident==3000:
            self.start-=GRID_SPAN;self.anchor=self.start;self.populate()
        elif ident==3001:
            self.start=guide_start();self.anchor=int(time.time());self.populate()
        elif ident==3002:
            self.start+=GRID_SPAN;self.anchor=self.start;self.populate()
        elif ident==3010:
            days=[time.time()+i*86400 for i in range(14)]
            selected=xbmcgui.Dialog().select('Jump to day',[stamp(t).split(',')[0] for t in days])
            if selected>=0:
                local=time.localtime(days[selected]);self.start=int(time.mktime((local.tm_year,local.tm_mon,local.tm_mday,18,0,0,0,0,-1)));self.anchor=self.start;self.populate()
        elif ident==3011:
            groups=[{'id':None,'name':'All channels'}]+self.experience.categories()
            selected=xbmcgui.Dialog().select('Guide group',[g['name'] for g in groups]+['Favourites'])
            if selected>=0:
                self.favourites=selected==len(groups);self.category=groups[selected]['id'] if selected<len(groups) else None;self.offset=0;self.populate()
        elif ident==3020:self.close()
    def onAction(self,action):
        ident=action.getId();focus=self.getFocusId()
        if ident in (10,92):self.close();return
        if ident in (5,6):
            if ident==5:self.offset=max(0,self.offset-GRID_ROWS)
            elif self.more:self.offset+=GRID_ROWS
            self.populate();return
        if 1000<=focus<1000+GRID_ROWS*GRID_CELLS and self.rows:
            row=self.focused_row;col=self.focused_cell
            cell=self.rows[row]['cells'][col];self.anchor=(cell['start']+cell['stop'])//2
            if ident in (1,2):
                step=-1 if ident==1 else 1;col+=step
                if 0<=col<len(self.rows[row]['cells']):self.focused_cell=col;self.focus_cell()
                else:self.start+=step*GRID_SPAN;self.anchor=self.start+(GRID_SPAN-1 if step<0 else 0);self.populate()
            elif ident in (3,4):
                step=-1 if ident==3 else 1;row+=step
                if 0<=row<len(self.rows):
                    self.focused_row=row;self.focused_cell=nearest_cell(self.rows[row]['cells'],self.anchor);self.focus_cell()
                elif step<0 and self.offset:
                    self.offset=max(0,self.offset-GRID_ROWS);self.focused_row=GRID_ROWS-1;self.populate()
                elif step>0 and self.more:
                    self.offset+=GRID_ROWS;self.focused_row=0;self.populate()
                else:self.setFocusId(3001)


def show_guide(store,channel_id=None):
    window=GuideWindow('SofaTVGuide.xml',str(ROOT),'Default','1080i',store=store,channel_id=channel_id)
    class Refresh(xbmc.Monitor):
        def onNotification(self,sender,method,data):
            if method=='Other.SofaTV.Refresh' and window.ready and xbmcgui.getCurrentWindowId()==window.window_id:window.populate(preserve_focus=True)
    monitor=Refresh();window.doModal();del window


class RecordingLibrary(xbmcgui.WindowXML):
    VIEWS=('recorded','upcoming','recording','failed','cloud')
    def __init__(self,*args,store,channel=None,owner=None,**kwargs):
        super().__init__(*args,**kwargs);self.store=store;self.channel=channel;self.owner=owner;self.view='recorded';self.query='';self.rows=[];self.offset=0;self.more=False
        self.timers=Timers(store);self.cloud=Cloud(store,self.timers);self.library=Library(store,self.timers,self.cloud);self.remote=CloudLibrary(self.cloud)
    def onInit(self):self.window_id=xbmcgui.getCurrentWindowId();self.populate();self.setFocusId(900 if self.rows else 600)
    def populate(self):
        rows=self.remote.items(search=self.query)[self.offset:self.offset+201] if self.view=='cloud' else self.library.items(self.view,search=self.query,offset=self.offset,limit=201)
        self.more=len(rows)>200;self.rows=rows[:200]
        self.getControl(710).setEnabled(self.offset>0);self.getControl(711).setEnabled(self.more)
        self.getControl(603).setLabel('Refresh pCloud' if self.view=='cloud' and self.cloud.options()['connected'] else 'pCloud setup')
        control=self.getControl(900);old=control.getSelectedPosition();control.reset();items=[]
        for row in self.rows:
            progress=self.library.progress(row['id']) if self.view!='cloud' else {}
            sub=recording_subtitle(row,progress)
            state=self.cloud.status(row['id'])
            if isinstance(state,dict):state=state.get('state','')
            item=xbmcgui.ListItem(label=row['title'],label2=sub)
            item.setProperty('status',str(state).replace('-',' ').upper());items.append(item)
        control.addItems(items)
        if items:control.selectItem(max(0,min(old,len(items)-1)))
        self.getControl(301).setLabel('Your recordings' if not self.query else 'Search: '+self.query)
        self.getControl(302).setLabel('%s–%s%s · %s'%(self.offset+1 if self.rows else 0,self.offset+len(self.rows),'+' if self.more else '',self.view.capitalize()))
        self.getControl(309).setText('No recordings in this view.[CR]Choose Guide to schedule a programme, or Manual timer for a future event.' if not items else '')
        self.details()
    def selected(self):
        pos=self.getControl(900).getSelectedPosition()
        return self.rows[pos] if 0<=pos<len(self.rows) else None
    def details(self):
        row=self.selected()
        self.getControl(303).setLabel(row['title'] if row else 'Ready when you are')
        if not row:self.getControl(304).setText('Schedule a programme from the guide.[CR][CR]Recordings save to USB first, then verified pCloud copies upload when idle.');return
        progress=self.library.progress(row['id'])
        cloud_progress=self.cloud.progress(row['id']);uploaded=cloud_progress['verified']
        lines=[recording_subtitle(row,progress),row.get('message','')]
        if progress.get('position'):lines.append('Resume at %s minutes'%(int(progress['position'])//60))
        if progress.get('keep'):lines.append('Keep forever')
        if cloud_progress['files']:lines.append('pCloud: %s/%s files verified'%(uploaded,cloud_progress['files']))
        self.getControl(304).setText('[CR][CR]'.join(x for x in lines if x))
    def onFocus(self,ident):
        if ident==900:self.details()
    def onAction(self,action):
        if action.getId() in (10,92):self.close()
        else:self.details()
    def onClick(self,ident):
        try:self.dispatch_click(ident)
        except (RecordingError,CloudError,ValueError,OSError) as exc:
            error(str(exc) if isinstance(exc,(RecordingError,CloudError)) else 'Check the selected settings or recording drive.')

    def dispatch_click(self,ident):
        if ident in (710,711):
            self.offset=max(0,self.offset+(-200 if ident==710 else 200));self.populate();self.setFocusId(900 if self.rows else 600)
        elif 700<=ident<705:
            self.view=self.VIEWS[ident-700];self.offset=0;self.populate();self.setFocusId(900 if self.rows else 600)
        elif ident in (900,600):self.actions();self.populate()
        elif ident==601:self.storage();self.populate()
        elif ident==602:self.rules();self.populate()
        elif ident==603:
            if self.view=='cloud' and self.cloud.options()['connected']:
                self.store.command('refresh-cloud-library');notify('Refreshing the cloud library in the background');return
            from .recording_ui import show_cloud
            if self.owner:
                self.close();show_cloud(self.owner)
            else:
                error('Open Settings → pCloud connection from the main SofaTV screen to link this box.')
        elif ident==604:
            query=prompt(self.query,'Search your recordings')
            if query is not None:self.query=query;self.offset=0;self.populate()
        elif ident==605:self.close()
        elif ident==606:
            if not self.channel:error('Choose a channel in Live TV before adding a manual timer.')
            else:
                from .recording_ui import schedule
                class Context:
                    store=self.store
                    def selected(inner):return self.channel
                schedule(Context(),guide=False);self.populate()
    def actions(self):
        row=self.selected()
        if not row:return
        if self.view=='cloud':
            chosen=xbmcgui.Dialog().select(row['title'],['Play from pCloud','Download to recording drive','Refresh cloud library','Delete cloud copy'])
            if chosen in (0,1):self.store.command('play-cloud' if chosen==0 else 'download-cloud',json.dumps({'id':row['id']}));self.close()
            elif chosen==2:self.store.command('refresh-cloud-library');notify('Refreshing pCloud in the background')
            elif chosen==3 and xbmcgui.Dialog().yesno('Delete cloud recording?',row['title']+'[CR]This removes the pCloud copy. Local files are kept.'):
                if xbmcgui.Window(10000).getProperty('sofatv.current-recording')==str(row['id']):error('Stop playback before deleting this recording.');return
                self.store.command('delete-cloud',json.dumps({'id':row['id'],'confirmed':True}));notify('Cloud deletion queued')
            return
        if row['state'] in ACTIVE:
            choices=['Watch from the beginning','Extend by 30 minutes','Edit timer','Cancel recording']
            if row['state']!='recording':choices[0]='Recording details'
            chosen=xbmcgui.Dialog().select(row['title'],choices)
            if chosen==0:
                if row['state']=='recording':self.store.command('play-recording',json.dumps({'id':row['id'],'resume':False}));self.close()
                else:error(stamp(row['event_start'])+'[CR]'+row['channel_name']+'[CR]'+row.get('message',''))
            elif chosen==1:self.timers.extend(row['id'],1800)
            elif chosen==2:self.edit(row)
            elif chosen==3 and xbmcgui.Dialog().yesno('Cancel recording?',row['title']+'[CR]Any recorded video is kept.'):self.timers.cancel(row['id'])
        else:
            progress=self.library.progress(row['id'])
            chosen=xbmcgui.Dialog().select(row['title'],['Resume recording','Play from beginning','Keep forever: '+('On' if progress.get('keep') else 'Off'),'Delete local copy'])
            if chosen in (0,1):self.store.command('play-recording',json.dumps({'id':row['id'],'resume':chosen==0}));self.close()
            elif chosen==2:self.library.set_keep(row['id'],not progress.get('keep'))
            elif chosen==3 and xbmcgui.Dialog().yesno('Delete local recording?',row['title']+'[CR]Local video is removed. Existing pCloud copies are kept.[CR]'+('A verified pCloud backup exists.' if self.library.is_verified(row['id']) else 'No verified pCloud backup. This may be the only copy.')):
                if xbmcgui.Window(10000).getProperty('sofatv.current-recording')==str(row['id']):error('Stop playback before deleting this recording.');return
                self.library.delete(row['id'])
    def edit(self,row):
        title=prompt(row['title'],'Recording title')
        if title is None:return
        first=prompt(time.strftime('%Y-%m-%d %H:%M',time.localtime(row['event_start'])),'Start · YYYY-MM-DD HH:MM')
        last=prompt(time.strftime('%Y-%m-%d %H:%M',time.localtime(row['event_stop'])),'End · YYYY-MM-DD HH:MM')
        if first is None or last is None:return
        try:
            start=int(dt.datetime.strptime(first,'%Y-%m-%d %H:%M').astimezone().timestamp());stop=int(dt.datetime.strptime(last,'%Y-%m-%d %H:%M').astimezone().timestamp())
            self.timers.edit(row['id'],title=title,start=start,stop=stop)
        except (ValueError,RecordingError) as exc:error(str(exc) if isinstance(exc,RecordingError) else 'Use YYYY-MM-DD HH:MM for both times.')
    def storage(self):
        from .recording_ui import recording_settings
        recording_settings(self.store)
    def rules(self):
        rules=Rules(self.store,self.timers);rows=rules.list()
        chosen=xbmcgui.Dialog().select('Recording rules',[('ON · ' if r['enabled'] else 'OFF · ')+r['title']+' · '+r['kind'] for r in rows]+['Add weekly timer'])
        if chosen==len(rows):
            if not self.channel:error('Select a channel in Live TV first.');return
            days=xbmcgui.Dialog().multiselect('Days of the week',['Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday'])
            if not days:return
            hour=prompt('20:00','Start time · HH:MM');minutes=prompt('120','Duration in minutes')
            if hour is None or minutes is None:return
            try:
                parsed=dt.datetime.strptime(hour,'%H:%M');duration=int(minutes)*60
                rules.add('weekly',self.channel['name'],self.store.config(),channel_id=self.channel['id'],weekdays=days,minute=parsed.hour*60+parsed.minute,duration=duration)
                self.store.command('refresh-rules')
            except (ValueError,RecordingError) as exc:error(str(exc) if isinstance(exc,RecordingError) else 'Check the time and duration.')
        elif 0<=chosen<len(rows):
            row=rows[chosen];action=xbmcgui.Dialog().select(row['title'],['Status / matching information','Disable' if row['enabled'] else 'Enable','Delete rule'])
            if action==0:error(row.get('message') or 'The rule checks new guide data automatically. Matching future airings appear in Upcoming recordings.')
            elif action==1:rules.set_enabled(row['id'],not row['enabled']);self.store.command('refresh-rules')
            elif action==2 and xbmcgui.Dialog().yesno('Delete rule?',row['title']+'[CR]Existing recording entries are kept.'):rules.remove(row['id'])


def show_library(store,channel=None,owner=None):
    window=RecordingLibrary('SofaTVLibrary.xml',str(ROOT),'Default','1080i',store=store,channel=channel,owner=owner)
    class Refresh(xbmc.Monitor):
        def onNotification(self,sender,method,data):
            if method=='Other.SofaTV.Refresh' and hasattr(window,'window_id') and xbmcgui.getCurrentWindowId()==window.window_id:window.populate()
    monitor=Refresh()
    try:window.doModal()
    except (RecordingError,CloudError,OSError,ValueError) as exc:error(str(exc) if isinstance(exc,(RecordingError,CloudError)) else 'Check your drive and the selected settings.')
    finally:del window


class PlaybackControls(xbmcgui.WindowXMLDialog):
    def __init__(self,*args,store,**kwargs):super().__init__(*args,**kwargs);self.store=store
    def onInit(self):
        home=xbmcgui.Window(10000)
        channel=self.store.channel(home.getProperty('sofatv.current-channel'))
        name=channel['name'] if channel else 'Your recording'
        programmes=self.store.programmes(channel['epg_id'],limit=2) if channel else []
        self.getControl(301).setLabel(name)
        self.getControl(302).setLabel(programmes[0]['title'] if programmes else self.store.meta('playback_status','Playback controls'))
        buffer_status=home.getProperty('sofatv.buffer-status')
        self.getControl(303).setText(('Next: '+programmes[1]['title'] if len(programmes)>1 else '')+'[CR]'+(buffer_status or 'Pause / rewind uses the available local buffer. Go Live returns to the latest video.'))
        self.setFocusId(201)
    def onClick(self,ident):
        if ident==201:self.store.command('timeshift-pause');self.close()
        elif ident==202:self.store.command('go-live');self.close()
        elif ident==203:
            channel=xbmcgui.Window(10000).getProperty('sofatv.current-channel')
            if channel:self.store.command('record-now',channel);notify('Starting recording')
            else:error('Record Now is available while watching live TV. Choose a channel in Guide to schedule another recording.')
            self.close()
        elif ident==204:self.store.command('previous-channel');self.close()
        elif ident in (205,206):self.track_menu(ident==205)
        elif ident==207:self.close();xbmc.executebuiltin('RunScript(script.sofatv)')
        elif ident==208:self.store.command('stop');self.close()
        elif ident in (209,210):self.store.command('timeshift-seek',str(-10 if ident==209 else 10));self.close()
        elif ident==211:
            selected=xbmcgui.Dialog().select('Picture shape',['Normal','Original','Stretch 16:9'])
            if selected>=0:rpc(*playback_request('viewmode',('normal','original','stretch16x9')[selected]))
        elif ident==212:self.close()
    def track_menu(self,audio):
        selected=xbmcgui.Dialog().select('Audio' if audio else 'Subtitles',[
            'Choose track','Synchronization / delay'])
        if selected==0:self.tracks(audio)
        elif selected==1:self.delay(audio)
    def delay(self,audio):
        if audio:
            selected=xbmcgui.Dialog().select('Audio synchronization',[
                'Decrease audio delay (25 ms)','Increase audio delay (25 ms)','Reset delay','Enter delay in seconds'])
            if selected<0:return
            value=('decrement','increment',0,None)[selected]
            if selected==3:
                value=prompt('0.000','Audio delay · seconds, -10 to 10')
                if value is None:return
            try:
                result=rpc(*playback_request('audio_delay',value))
                if isinstance(result,dict):notify('Audio delay: %.3f seconds'%result.get('offset',0))
                elif result is None:error('Audio synchronization is unavailable for this player.')
            except ValueError:error('Enter a number between -10 and 10 seconds.')
        else:
            selected=xbmcgui.Dialog().select('Subtitle synchronization',[
                'Subtitles earlier','Subtitles later','Open delay slider'])
            if selected<0:return
            method,params=playback_request('subtitle_delay',('minus','plus','slider')[selected])
            self.close();rpc(method,params)
    def tracks(self,audio):
        properties=rpc('Player.GetProperties',{'playerid':1,'properties':['audiostreams','subtitles']}) or {}
        streams=properties.get('audiostreams' if audio else 'subtitles',[])
        names=[(s.get('language') or 'Undetermined')+' · '+(s.get('name') or s.get('codec') or str(s.get('index',i))) for i,s in enumerate(streams)]
        if not audio:names=['Off']+names
        if not names:error('No alternate tracks are available for this stream.');return
        selected=xbmcgui.Dialog().select('Audio track' if audio else 'Subtitles',names)
        if selected<0:return
        if audio:rpc(*playback_request('audio_stream',streams[selected]['index']))
        else:rpc(*playback_request('subtitle','off' if selected==0 else streams[selected-1]['index']))
    def onAction(self,action):
        if action.getId() in (10,92):self.close()


def show_controls(store):
    window=PlaybackControls('SofaTVControls.xml',str(ROOT),'Default','1080i',store=store)
    window.doModal();del window
