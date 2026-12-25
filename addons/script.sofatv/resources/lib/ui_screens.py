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
from .ui_dialogs import select,confirm
from .ui_window import ControlCache,MODALS,home_action
from .tv_inputs import pick_datetime,pick_time,pick_days,pick_duration
from .ui_models import guide_start, guide_rows, cell_geometry, nearest_cell, GRID_ROWS, GRID_CELLS, GRID_SPAN, recording_subtitle, playback_request, local_art, ActionGate, playback_view, recording_badge, recording_progress, group_cached_recordings

ROOT=Path(xbmcvfs.translatePath(xbmcaddon.Addon().getAddonInfo('path')))


class _ScreenRefresh(xbmc.Monitor):
    """A detachable observer; its type never closes over a native window."""
    def __init__(self,window,notification='Other.SofaTV.Refresh',preserve_focus=False):
        super().__init__();self.window=window;self.notification=notification;self.preserve_focus=preserve_focus
    def onNotification(self,sender,method,data):
        window=self.window
        if method!=self.notification or window is None or not window.ready:return
        if self.notification=='Other.SofaTV.Playback':
            try:window.populate()
            except (RuntimeError,ValueError,TypeError):pass
        elif hasattr(window,'window_id') and xbmcgui.getCurrentWindowId()==window.window_id:
            if self.preserve_focus:window.populate(preserve_focus=True)
            else:window.populate()


class _ScheduleContext:
    """Only scheduling data, with no reference back to the Library window."""
    def __init__(self,store,channel):self.store=store;self.channel=channel
    def selected(self):return self.channel


def stamp(value):
    return time.strftime('%a %d %b, %H:%M',time.localtime(value))


def prompt(value,title,hidden=False):
    keyboard=xbmc.Keyboard(str(value),title,hidden);keyboard.doModal()
    return keyboard.getText() if keyboard.isConfirmed() else None


def notify(message):
    xbmcgui.Dialog().notification('SofaTV',message,time=5000)


def error(message):
    select('SofaTV',['Back'],description=str(message))


def rpc(method,params=None):
    value=json.loads(xbmc.executeJSONRPC(json.dumps({'jsonrpc':'2.0','id':1,'method':method,'params':params or {}})))
    return value.get('result')


def choose_padding():
    chosen=select('Extra recording time',[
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
            if not confirm('Recording space may be insufficient',
                'This event needs about %.1f GiB including padding, plus existing timers. The estimate depends on channel bitrate. Continue scheduling?'%(estimate/1024**3)):return False
        if not confirm('Schedule recording?',programme['title']+'[CR]'+channel['name']+'[CR]'+stamp(programme['start'])+' – '+stamp(programme['stop'])+
                       '[CR]Padding: %s minutes before / %s after.'%(padding[0]//60,padding[1]//60)+
                       '[CR][CR]The Pi must stay powered with its recording drive attached. Recording may stop unrelated live viewing when the box has no spare provider connection.',yes_label='Schedule'):
            return False
        try:
            timers.schedule(channel,programme['title'],programme['start'],programme['stop'],store.config(),*padding)
        except RecordingError as exc:
            conflicts=getattr(exc,'conflicts',None)
            if not conflicts:raise
            names='[CR]'.join('• '+r['title']+' · '+stamp(r['event_start']) for r in conflicts)
            if not confirm('Recording conflict',str(exc)+'[CR][CR]'+names+'[CR][CR]Prefer this recording over lower-priority future timers? Active recordings are protected.'):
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
    if kind in ('keyword','team','league'):
        keyword=prompt(title,{'keyword':'Words to record','team':'Team name to record','league':'League name to record'}[kind])
        if not keyword:return
        title=keyword
    new_only=False
    if kind=='series':
        selected=select('Episodes to record',['All matching episodes','New episodes only · needs guide episode data'])
        if selected<0:return
        new_only=selected==1
    scope=select('Channels for this recording rule',[channel['name']+' only','All channels'],description='Back cancels without saving a rule.')
    if scope<0:return False
    only_channel=scope==0
    try:
        rules=Rules(store,Timers(store));config=store.config();channel_id=channel['id'] if only_channel else ''
        for existing in rules.list(config):
            if (existing['kind']==kind and existing['title'].casefold()==title.casefold() and existing['channel_id']==channel_id
                and existing['keyword']==keyword and existing['new_only']==new_only and existing['before']==padding[0] and existing['after']==padding[1]):
                notify('This recording rule is already saved');return True
        if not confirm('Save recording rule?',title+'[CR]'+('New episodes only' if new_only else 'All matching programmes')+
                       '[CR]'+(channel['name'] if only_channel else 'All channels')+
                       '[CR]Padding: %s minutes before / %s after.'%(padding[0]//60,padding[1]//60),yes_label='Save rule'):return False
        rules.add(kind,title,config,channel_id=channel_id,keyword=keyword,before=padding[0],after=padding[1],new_only=new_only)
        store.command('refresh-rules');notify('Recording rule saved. Upcoming matches appear in Recordings.');return True
    except (RecordingError,ValueError,OSError) as exc:
        error(str(exc) if isinstance(exc,RecordingError) else 'The recording rule could not be saved.')


class ProgrammeDetails(ControlCache,xbmcgui.WindowXMLDialog):
    def __init__(self,*args,store,channel,programme=None,**kwargs):
        super().__init__(*args,**kwargs);self.store=store;self.channel=channel;self.programme=programme;self.gate=ActionGate(.15)
    def onInit(self):
        self.clearControlCache()
        self.ready=True;self.window_id=xbmcgui.getCurrentWindowDialogId()
        p=self.programme or {}
        self.getControl(501).setLabel(p.get('title',self.channel['name']))
        self.getControl(502).setLabel(self.channel['name']+(' · '+stamp(p['start'])+' – '+time.strftime('%H:%M',time.localtime(p['stop'])) if p else ' · Live television'))
        full_title=p.get('title',self.channel['name'])
        description=p.get('description') or 'No description was supplied by the provider.'
        self.getControl(503).setText((full_title+'[CR][CR]' if len(full_title)>65 else '')+description)
        artwork=local_art(p.get('icon',''))
        self.getControl(504).setVisible(bool(artwork))
        self.getControl(503).setWidth(1010 if artwork else 1388)
        if artwork:self.getControl(504).setImage(artwork)
        self.getControl(510).setLabel('Watch options' if p else 'Watch live')
        self.getControl(511).setLabel('Record event' if p else 'Record now')
        available=not p or p['stop']>time.time()
        self.getControl(511).setEnabled(available);self.getControl(512).setEnabled(bool(p and available))
        self.setFocusId(510)
        MODALS.initialized(self)
    @home_action
    def onClick(self,ident):
        if not getattr(self,'ready',False):return
        if getattr(self,'_populating',False) or not self.gate.accept(ident):return
        self.gate.busy=True
        try:self.dispatch_click(ident)
        finally:self.gate.busy=False
    def dispatch_click(self,ident):
        if ident==510:
            self.watch_options()
        elif ident==511:
            if self.programme:
                if schedule_programme(self.store,self.channel,self.programme):self.close()
            elif confirm('Record this channel now?',self.channel['name']+'[CR]The recording uses the configured USB drive and provider allowance.',yes_label='Record now'):
                self.close();self.store.command('record-now',self.channel['id']);notify('Starting a recording')
        elif ident==512:
            if add_rule(self.store,self.channel,self.programme):self.close()
        elif ident==513:
            chosen=select('Recording rule',['Team','League','Title or description keyword'])
            if chosen>=0 and add_rule(self.store,self.channel,self.programme,('team','league','keyword')[chosen]):self.close()
        elif ident==515:
            Experience(self.store).set_watchlist('channel',self.channel['id'],title=self.channel['name']);notify('Channel added to your watchlist')
        elif ident==514:self.close()
    def watch_options(self):
        if not self.programme:
            self.close();self.store.command('play',self.channel['id']);return
        from .provider_media import ProviderMedia
        status=ProviderMedia(self.store).catchup_status(self.channel['id'],self.programme['start'],self.programme['stop'])
        available=status.get('available') is True
        label=status.get('action') if available else 'Restart / catch-up unavailable'
        selected=select('Watch options',['Watch live',label,'Refresh archive availability'],
            details=['Tune this channel at its current live position.',status.get('message',''),
                     'Ask the provider for its advertised archive window and clock. This runs in the background.'],
            description=self.programme.get('title',self.channel['name'])+'[CR]Archive support depends on your provider. Back returns without starting playback.')
        if selected==0:
            self.close();self.store.command('play',self.channel['id'])
        elif selected==1:
            # The service checks the current provider, clock, window and profile
            # again; the GUI only supplies the selected guide event identity.
            if not available:error(status.get('message') or 'This programme is not available in the provider archive.');return
            try:Experience(self.store).assert_playable('channel',self.channel['id'])
            except ValueError as exc:error(str(exc));return
            payload={'channel_id':str(self.channel['id']),'start':int(self.programme['start']),'stop':int(self.programme['stop'])}
            self.close();self.store.command('play-catchup',json.dumps(payload))
        elif selected==2:
            self.store.command('refresh-provider-library',json.dumps({'kind':'catchup'}));notify('Refreshing archive availability in the background')
    @home_action
    def onAction(self,action):
        if not getattr(self,'ready',False):return
        if action.getId() in (10,92):self.close()
    def close(self):
        if getattr(self,'_closing',False):return
        self._closing=True;self.ready=False;super().close()


def show_programme(store,channel,programme=None):
    window=ProgrammeDetails('SofaTVDetails.xml',str(ROOT),'Default','1080i',store=store,channel=channel,programme=programme)
    token=MODALS.enter(window)
    try:window.doModal()
    finally:
        window.ready=False
        del window
        MODALS.leave(token)


class GuideWindow(ControlCache,xbmcgui.WindowXML):
    def __init__(self,*args,store,channel_id=None,**kwargs):
        super().__init__(*args,**kwargs);self.store=store;self.experience=Experience(store)
        self.start=guide_start();self.offset=0;self.category=None;self.favourites=False
        self.rows=[];self.channels=[];self.focused_row=0;self.focused_cell=0;self.anchor=int(time.time())
        self.channel_id=channel_id;self.ready=False;self.gate=ActionGate(.15);self._populating=False
    def onInit(self):
        self.clearControlCache()
        self.ready=True;self.window_id=xbmcgui.getCurrentWindowId()
        if self.channel_id:
            all_channels=self.experience.channels(limit=100000)
            index=next((i for i,c in enumerate(all_channels) if c['id']==self.channel_id),0)
            self.offset=(index//GRID_ROWS)*GRID_ROWS;self.focused_row=index%GRID_ROWS
        self.populate()
        MODALS.initialized(self)
    def close(self):
        if getattr(self,'_closing',False):return
        self._closing=True;self.ready=False
        super().close()
    def populate(self,preserve_focus=False):
        if not self.ready or self._populating:return
        self._populating=True
        try:return self._populate(preserve_focus)
        finally:self._populating=False
    def _populate(self,preserve_focus=False):
        old_focus=self.getFocusId() if preserve_focus else None
        self.channels=self.experience.channels(self.category,self.favourites,offset=self.offset,limit=GRID_ROWS+1)
        self.more=len(self.channels)>GRID_ROWS;self.channels=self.channels[:GRID_ROWS]
        timers=Timers(self.store)
        with self.store.connect() as db:
            timer_rows=[dict(row) for row in db.execute('SELECT * FROM recordings WHERE start<? AND stop>?',(self.start+GRID_SPAN,self.start))]
        self.rows=guide_rows(self.store,self.channels,self.start,timer_rows,connections=timers.options()['connections'])
        self.getControl(301).setLabel(time.strftime('%A %d %B',time.localtime(self.start)))
        self.getControl(302).setLabel('Arrows browse channels and time · OK watch / record · Back returns')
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
        if preserve_focus and old_focus in (3000,3001,3002,3010,3011,3020):self.setFocusId(old_focus)
        elif preserve_focus and old_focus is not None and 400<=old_focus<400+len(self.rows):self.setFocusId(old_focus)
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
        self.getControl(330).setLabel('Recording now' if cell['badge']=='REC' else 'Recording scheduled' if cell['badge']=='SCHEDULED' else 'Timer budget busy · review conflicts before recording' if cell['badge']=='BUSY' else 'No guide data' if cell['programme'] is None else '')
        p=cell['programme'] or {}
        self.getControl(303).setLabel(cell['title'])
        self.getControl(304).setText(channel['name']+' · '+stamp(p.get('start',cell['start']))+'[CR]'+(p.get('description') or 'No description was supplied. Choose OK for live viewing and recording options.'))
    def onFocus(self,ident):
        if not self.ready:return
        for row in range(len(self.rows)):
            channel=self.rows[row]['channel'];focused=ident==400+row
            self.getControl(470+row).setLabel(('[COLOR FF101A20]' if focused else '')+channel['name']+('[/COLOR]' if focused else ''))
            self.getControl(450+row).setLabel(('[COLOR FF101A20]' if focused else '')+str(channel['num']).zfill(2)+('[/COLOR]' if focused else ''))
        if 1000<=ident<1000+GRID_ROWS*GRID_CELLS:
            self.focused_row=(ident-1000)//GRID_CELLS;self.focused_cell=(ident-1000)%GRID_CELLS
            if self.focused_row<len(self.rows) and self.focused_cell<len(self.rows[self.focused_row]['cells']):
                self.details()
    @home_action
    def onClick(self,ident):
        if not self.ready:return
        if getattr(self,'_populating',False) or not self.gate.accept(ident):return
        if 1000<=ident<1000+GRID_ROWS*GRID_CELLS:
            channel,cell=self.selected()
            if cell['badge']=='MORE':self.start=guide_start(cell['start']);self.anchor=self.start;self.populate()
            else:show_programme(self.store,channel,cell['programme']);self.populate()
        elif 400<=ident<400+GRID_ROWS:
            self.close();self.store.command('play',self.channels[ident-400]['id'])
        elif ident==3000:
            self.start-=GRID_SPAN;self.anchor=self.start;self.populate()
        elif ident==3001:
            self.start=guide_start();self.anchor=int(time.time());self.populate()
        elif ident==3002:
            self.start+=GRID_SPAN;self.anchor=self.start;self.populate()
        elif ident==3010:
            days=[time.time()+i*86400 for i in range(14)]
            selected=select('Jump to day',[stamp(t).split(',')[0] for t in days])
            if selected>=0:
                local=time.localtime(days[selected]);self.start=int(time.mktime((local.tm_year,local.tm_mon,local.tm_mday,18,0,0,0,0,-1)));self.anchor=self.start;self.populate()
        elif ident==3011:
            groups=[{'id':None,'name':'All channels'}]+self.experience.categories()
            selected=select('Guide group',[g['name'] for g in groups]+['Favourites'])
            if selected>=0:
                self.favourites=selected==len(groups);self.category=groups[selected]['id'] if selected<len(groups) else None;self.offset=0;self.populate()
        elif ident==3020:self.close()
    @home_action
    def onAction(self,action):
        if not self.ready:return
        if getattr(self,'_populating',False):return
        ident=action.getId();focus=self.getFocusId()
        if ident in (10,92):self.close();return
        if ident in (5,6):
            if ident==5:self.offset=max(0,self.offset-GRID_ROWS)
            elif self.more:self.offset+=GRID_ROWS
            self.populate();return
        if 1000<=focus<1000+GRID_ROWS*GRID_CELLS and self.rows:
            row=self.focused_row;col=self.focused_cell
            cell=self.rows[row]['cells'][col]
            if ident in (1,2):
                step=-1 if ident==1 else 1;col+=step
                if 0<=col<len(self.rows[row]['cells']):
                    self.focused_cell=col;target=self.rows[row]['cells'][col];self.anchor=(target['start']+target['stop'])//2;self.focus_cell()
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
    monitor=_ScreenRefresh(window,preserve_focus=True)
    token=MODALS.enter(window)
    try:window.doModal()
    finally:
        window.ready=False;monitor.window=None
        del monitor
        del window
        MODALS.leave(token)


class RecordingLibrary(ControlCache,xbmcgui.WindowXML):
    VIEWS=('recorded','upcoming','recording','failed','cloud')
    def __init__(self,*args,store,channel=None,owner=None,view='recorded',**kwargs):
        super().__init__(*args,**kwargs);self.store=store;self.channel=channel;self.owner=owner
        self.view=view if view in self.VIEWS else 'recorded';self.query='';self.rows=[];self.offset=0;self.more=False
        self.grouping=True;self.group_key=None;self.group_title='';self.parent_selection=None;self.gate=ActionGate(.15);self._populating=False;self.ready=False
        self.timers=Timers(store);self.cloud=Cloud(store,self.timers);self.library=Library(store,self.timers,self.cloud)
        self.remote=CloudLibrary(self.cloud);self.experience=Experience(store)
        self.grouping=not self.experience.profiles.restricted(self.experience.profile())
    def onInit(self):
        self.clearControlCache()
        self.ready=True;self.window_id=xbmcgui.getCurrentWindowId();self.populate();self.setFocusId(900 if self.rows else self.empty_focus())
        MODALS.initialized(self)
    def close(self):
        if getattr(self,'_closing',False):return
        self._closing=True;self.ready=False
        super().close()
    @staticmethod
    def row_key(row):return ('group:'+str(row['key'])) if row.get('_kind')=='group' else str(row['id'])
    def populate(self,wanted=None,reset=False):
        if not self.ready or self._populating:return
        self._populating=True
        try:return self._populate(wanted,reset)
        finally:self._populating=False
    def _populate(self,wanted=None,reset=False):
        control=self.getControl(900);old_pos=self.paintPositions({900:len(self.rows)}).get(900,-1)
        old=self.rows[old_pos] if 0<=old_pos<len(self.rows) else None
        old_key=wanted or (self.row_key(old) if old else None)
        if reset:old_key=wanted;old_pos=0
        grouped=self.grouping and self.view in ('recorded','cloud') and not self.group_key
        if self.view=='cloud':
            if grouped:
                source=[dict(row,_kind='group',key=row['name'],title=row['name'],series=False) for row in self.remote.collections(search=self.query,offset=self.offset,limit=51)]
            elif self.group_key:source=self.remote.page_states(self.remote.collection(self.group_key,offset=self.offset,limit=51))
            else:source=self.remote.page(search=self.query,offset=self.offset,limit=51)
        elif grouped:
            source=[dict(row,_kind='group') for row in self.library.groups(self.view,search=self.query,offset=self.offset,limit=51)]
        else:source=self.library.items(self.view,search=self.query,offset=self.offset,limit=51,group_title=self.group_key)
        self.more=len(source)>50;self.rows=source[:50]
        self.rows=[row for row in self.rows if row.get('_kind')=='group' or self.experience.allow_play('cloud' if self.view=='cloud' else 'recording',row['id'])]
        self.getControl(710).setEnabled(self.offset>0);self.getControl(711).setEnabled(self.more)
        self.getControl(712).setLabel('Group programmes: '+('On' if self.grouping else 'Off'))
        self.getControl(712).setEnabled(self.view in ('recorded','cloud'))
        self.getControl(713).setVisible(bool(self.group_key));self.getControl(713).setLabel('← All programmes')
        self.getControl(603).setLabel('Refresh pCloud' if self.view=='cloud' and self.cloud.options()['connected'] else 'pCloud setup')
        items=[]
        for row in self.rows:
            if row.get('_kind')=='group':
                label=row['title'];sub='%s recording%s · %s'%(row['count'],'' if row['count']==1 else 's','Series' if row.get('series') else 'Programme group')
                item=xbmcgui.ListItem(label=label,label2=sub);item.setProperty('kind','group')
                item.setProperty('storage','Open to view recordings');item.setProperty('progress','0')
            else:
                if self.view=='cloud':row.update(self.experience.media_progress('cloud',row['id']))
                progress=recording_progress(row);badge=recording_badge(row)
                item=xbmcgui.ListItem(label=row['title'],label2=recording_subtitle(row,row))
                item.setProperty('kind','recording');item.setProperty('storage',badge);item.setProperty('progress',str(progress['percent']))
            artwork=local_art(row.get('thumbnail'))
            if artwork:item.setArt({'thumb':artwork})
            items.append(item)
        self.setListItems(900,items)
        if items:self.selectListItem(900,next((i for i,row in enumerate(self.rows) if self.row_key(row)==old_key),max(0,min(old_pos,len(items)-1))))
        heading=self.group_title if self.group_key else 'Your recordings' if not self.query else 'Search: '+self.query
        self.getControl(301).setLabel(heading)
        self.getControl(302).setLabel('%s–%s%s · %s%s'%(self.offset+1 if self.rows else 0,self.offset+len(self.rows),'+' if self.more else '',
            self.view.capitalize(),(' · programme groups' if grouped else '')))
        if not items:
            message=('No cached pCloud recordings here.[CR]Choose Refresh pCloud when connected. Existing local video stays on USB.' if self.view=='cloud' else
                     'No upcoming recordings.[CR]Choose Manual timer, or return to Guide to select an event.' if self.view=='upcoming' else
                     'No recordings in this view.[CR]Use Guide or Manual timer to schedule something to watch later.')
            self.getControl(309).setText(message)
        else:self.getControl(309).setText('')
        self.details()
        if not items:
            try:
                if self.getFocusId() in (900,600,607,608,609):self.setFocusId(self.empty_focus())
            except RuntimeError:pass
    def empty_focus(self):return 603 if self.view=='cloud' else 604 if self.query else 606
    def selected(self,paint=False):
        pos=self.paintPositions({900:len(self.rows)}).get(900,-1) if paint else self.selectedPosition(900)
        return self.rows[pos] if 0<=pos<len(self.rows) else None
    def details(self):
        row=self.selected(paint=True);group=bool(row and row.get('_kind')=='group')
        self.getControl(600).setEnabled(bool(row));self.getControl(607).setEnabled(bool(row))
        self.getControl(608).setEnabled(bool(row and not group));self.getControl(609).setEnabled(bool(row and not group))
        self.getControl(303).setLabel(row['title'] if row else 'Ready when you are')
        self.getControl(305).setLabel('');self.getControl(306).setLabel('');self.getControl(307).setPercent(0)
        self.getControl(307).setVisible(False);self.getControl(308).setVisible(False)
        artwork=local_art(row.get('thumbnail')) if row else ''
        self.getControl(310).setVisible(bool(artwork));self.getControl(304).setHeight(180 if artwork else 385)
        if artwork:self.getControl(310).setImage(artwork)
        if not row:
            self.getControl(304).setText('Record to USB first.[CR][CR]Verified pCloud copies upload when idle. The Pi and recording drive must stay powered.');return
        if group:
            self.getControl(304).setText((clean_text(row['title'],512)+'[CR][CR]' if len(row['title'])>30 else '')+'%s recording%s in this %s.[CR][CR]Open to choose an episode or event. Storage and backup status are shown for each recording.'%
                (row['count'],'' if row['count']==1 else 's','series' if row.get('series') else 'programme group'))
            self.getControl(305).setLabel('Programme group');self.getControl(607).setLabel('Open');return
        progress=recording_progress(row);badge=recording_badge(row);cloud_progress=row.get('cloud_progress',{})
        if self.view=='cloud':progress=recording_progress(dict(row,**self.experience.media_progress('cloud',row['id'])))
        lines=([clean_text(row['title'],512)] if len(row['title'])>30 else [])+[recording_subtitle(row,row),row.get('message','')]
        if row.get('episode_id'):lines.append('Episode ID: '+clean_text(row['episode_id'],512))
        if cloud_progress.get('files'):lines.append('pCloud: %s/%s files verified'%(cloud_progress.get('verified',0),cloud_progress['files']))
        if row.get('state') in ('recording','interrupted','cancelling'):lines.append('Capture continues while the Pi and drive stay powered.')
        elif row.get('state')=='scheduled':lines.append('Scheduled for '+stamp(row['event_start'])+'. Keep the Pi and recording drive powered for capture to begin.')
        self.getControl(304).setText('[CR][CR]'.join(x for x in lines if x))
        self.getControl(305).setLabel(badge);self.getControl(306).setLabel(progress['label']);self.getControl(307).setPercent(progress['percent'])
        track=bool((row.get('total') or row.get('duration')) and (row.get('available') or row.get('cloud_verified') or self.view=='cloud'))
        self.getControl(308).setVisible(track);self.getControl(307).setVisible(track and progress['percent']>0)
        active=row.get('state') in ACTIVE;scheduled=row.get('state')=='scheduled';cloud=self.view=='cloud'
        self.getControl(607).setLabel('Scheduled' if scheduled else 'Watch recording' if active else 'Resume' if row.get('position') else 'Play')
        playable=cloud or bool(row.get('available') or row.get('cloud_verified'))
        self.getControl(607).setEnabled(playable and not scheduled)
        self.getControl(608).setLabel('Download' if cloud else 'Edit timer' if scheduled else 'Extend 30 min' if active else 'Keep: '+('On' if row.get('keep') else 'Off') if playable else 'Choose drive')
        self.getControl(609).setLabel('Cancel timer' if active else 'Delete cloud' if cloud else 'Protected' if row.get('keep') else 'Delete USB')
        self.getControl(609).setEnabled(active or cloud or bool(row.get('available') and not row.get('keep')))
    def onFocus(self,ident):
        if not self.ready:return
        if ident==900:self.details()
    @home_action
    def onAction(self,action):
        if not self.ready:return
        if getattr(self,'_populating',False):return
        if action.getId() in (10,92):
            if self.group_key:self.back_group()
            else:self.close()
        else:self.details()
    @home_action
    def onClick(self,ident):
        if not self.ready:return
        if getattr(self,'_populating',False) or not self.gate.accept(ident):return
        self.gate.busy=True
        try:self.dispatch_click(ident)
        except (RecordingError,CloudError,ValueError,OSError) as exc:
            error(str(exc) if isinstance(exc,(RecordingError,CloudError)) else 'Check the selected settings or recording drive.')
        finally:self.gate.busy=False
    def open_group(self,row):
        self.parent_selection=(self.offset,self.row_key(row));self.group_key=row['key'];self.group_title=row['title'];self.offset=0
        self.populate(reset=True);self.setFocusId(900 if self.rows else 713)
    def back_group(self):
        saved=self.parent_selection or (0,None);self.group_key=None;self.group_title='';self.parent_selection=None;self.offset=saved[0]
        self.populate(wanted=saved[1]);self.setFocusId(900 if self.rows else self.empty_focus())
    def dispatch_click(self,ident):
        if ident in (710,711):
            self.offset=max(0,self.offset+(-50 if ident==710 else 50));self.populate(reset=True);self.setFocusId(900 if self.rows else self.empty_focus())
        elif 700<=ident<705:
            self.view=self.VIEWS[ident-700];self.offset=0;self.group_key=None;self.group_title='';self.parent_selection=None
            self.populate(reset=True);self.setFocusId(900 if self.rows else self.empty_focus())
        elif ident in (900,607):self.play_selected()
        elif ident==600:
            self.actions()
            if self.ready:self.populate()
        elif ident==608:self.secondary();self.populate()
        elif ident==609:self.delete_selected();self.populate()
        elif ident==712:
            self.grouping=not self.grouping;self.group_key=None;self.group_title='';self.offset=0;self.populate(reset=True);self.setFocusId(900 if self.rows else self.empty_focus())
        elif ident==713:self.back_group()
        elif ident==601:self.storage();self.populate()
        elif ident==602:self.rules();self.populate()
        elif ident==603:
            if self.view=='cloud' and self.cloud.options()['connected']:
                self.store.command('refresh-cloud-library');notify('Refreshing the cloud library in the background');return
            from .recording_ui import show_cloud
            if self.owner:self.close();show_cloud(self.owner)
            else:error('Open Settings → pCloud connection from the main SofaTV screen to link this box.')
        elif ident==604:
            query=prompt(self.query,'Search your recordings')
            if query is not None:self.query=query;self.offset=0;self.group_key=None;self.group_title='';self.populate(reset=True)
        elif ident==605:
            if self.group_key:self.back_group()
            else:self.close()
        elif ident==606:
            from .recording_ui import schedule
            schedule(_ScheduleContext(self.store,self.channel),guide=False);self.populate()
    def play_selected(self,resume=True):
        row=self.selected()
        if not row:return
        if row.get('_kind')=='group':self.open_group(row);return
        cloud=self.view=='cloud' or (row.get('cloud_verified') and not row.get('available'))
        if row.get('state')=='scheduled':error('This event is scheduled for '+stamp(row['event_start'])+'. Video appears after capture starts.');return
        if not cloud and not row.get('available'):
            error('Reconnect the recording drive, or choose a verified copy in pCloud.');return
        self.close();self.store.command('play-cloud' if cloud else 'play-recording',json.dumps({'id':row['id'],'resume':bool(resume)}))
    def secondary(self):
        row=self.selected()
        if not row or row.get('_kind')=='group':return
        if self.view=='cloud':self.store.command('download-cloud',json.dumps({'id':row['id']}));notify('Verified download queued')
        elif row['state']=='scheduled':self.edit(row)
        elif row['state'] in ACTIVE:self.timers.extend(row['id'],1800);notify('Recording extended by 30 minutes')
        elif row.get('available') or row.get('cloud_verified'):self.library.set_keep(row['id'],not row.get('keep'))
        else:self.storage()
    def delete_selected(self):
        row=self.selected()
        if not row or row.get('_kind')=='group':return
        if xbmcgui.Window(10000).getProperty('sofatv.current-recording')==str(row['id']):error('Stop playback before deleting this recording.');return
        context=row['title']+'[CR]'+row.get('channel_name','')+' · '+stamp(row['event_start'])
        if row['state'] in ACTIVE:
            if confirm('Cancel recording?',context+'[CR][CR]This stops the timer. Video already captured is kept.',yes_label='Cancel recording'):self.timers.cancel(row['id'])
        elif self.view=='cloud':
            if confirm('Delete pCloud copy?','This removes the shared cloud copy. Local USB files are kept.[CR][CR]'+context,yes_label='Delete cloud copy'):
                self.store.command('delete-cloud',json.dumps({'id':row['id'],'confirmed':True}));notify('Cloud deletion queued')
        elif confirm('Delete USB copy?',('A checksum-verified cloud copy exists.' if row.get('cloud_verified') else 'No verified cloud copy. This may be the only copy.')+
                     '[CR]Only USB video is deleted. Existing cloud copies stay.[CR][CR]'+context,yes_label='Delete USB copy'):
            self.library.delete(row['id'])
    def actions(self):
        row=self.selected()
        if not row:return
        if row.get('_kind')=='group':self.open_group(row);return
        active=row['state'] in ACTIVE;cloud=self.view=='cloud'
        choices=['Resume / watch','Play from beginning',
                 'Download to USB' if cloud else 'Edit timer' if row['state']=='scheduled' else 'Extend by 30 minutes' if active else 'Toggle Keep forever',
                 'Delete pCloud copy' if cloud else 'Cancel recording' if active else 'Delete USB copy']
        if not active and not cloud:choices.append('Mark unwatched' if row.get('watched') else 'Mark watched')
        if row.get('cloud_status') in ('retry','uploading','local'):choices.append('Retry pending cloud uploads')
        if not active:choices.append('Add to watchlist')
        selected=select(row['title'],choices,description=recording_badge(row)+'[CR]'+recording_progress(row)['label'])
        if selected==0:self.play_selected()
        elif selected==1:self.play_selected(resume=False)
        elif selected==2:self.secondary()
        elif selected==3:self.delete_selected()
        elif selected>=0 and choices[selected].startswith('Mark '):self.library.set_watched(row['id'],not row.get('watched'))
        elif selected>=0 and choices[selected]=='Add to watchlist':self.experience.set_watchlist('cloud' if cloud else 'recording',row['id'],title=row['title']);notify('Added to your watchlist')
        elif selected>=0 and choices[selected]=='Retry pending cloud uploads':self.cloud.retry_now();notify('Uploads retry when the box is idle')
    def edit(self,row):
        first=pick_datetime('Recording starts',row['event_start'])
        if first is None:return
        last=pick_datetime('Recording ends',max(first+60,row['event_stop']))
        if last is None:return
        chosen=select('Review timer',[row['title'],'Change recording title','Save timer'],preselect=2,
                      description=stamp(first)+' – '+stamp(last)+'[CR]Existing padding is kept. Back cancels all changes.')
        if chosen<0:return
        title=row['title']
        if chosen==1:
            title=prompt(title,'Recording title')
            if title is None:return
        elif chosen!=2:return
        if confirm('Save timer?',title+'[CR]'+stamp(first)+' – '+stamp(last),yes_label='Save timer'):
            try:self.timers.edit(row['id'],title=title,start=first,stop=last);notify('Timer updated')
            except RecordingError as exc:
                conflicts=getattr(exc,'conflicts',None)
                if not conflicts:raise
                names='[CR]'.join(r['title']+' · '+stamp(r['event_start']) for r in conflicts)
                if confirm('Timer conflict',str(exc)+'[CR]'+names+'[CR]Prefer this timer over lower-priority future timers? Active recordings stay protected.',yes_label='Prefer this timer'):
                    self.timers.edit(row['id'],title=title,start=first,stop=last,priority=10,prefer=True)
    def storage(self):
        from .recording_ui import recording_settings
        recording_settings(self.store)
    def rules(self):
        rules=Rules(self.store,self.timers);rows=rules.list(self.store.config())
        chosen=select('Recording rules',[('ON · ' if r['enabled'] else 'OFF · ')+r['title']+' · '+r['kind'] for r in rows]+['Add weekly timer'],
                      description='Rules continue beyond the downloaded guide. Existing recordings stay when a rule is removed.')
        if chosen==len(rows):
            from .recording_ui import choose_channel
            channel=self.channel or choose_channel(self.store)
            if not channel:return
            days=pick_days()
            if days is None:return
            hour=pick_time('Weekly recording starts',dt.datetime.now().replace(hour=20,minute=0))
            if hour is None:return
            duration=pick_duration()
            if duration is None:return
            padding=choose_padding()
            if padding is None:return
            minute=hour.hour*60+hour.minute
            for row in rows:
                if (row['kind']=='weekly' and row['channel_id']==channel['id'] and row['weekdays']==days and row['minute']==minute
                    and row['duration']==duration and row['before']==padding[0] and row['after']==padding[1]):
                    notify('This weekly rule is already saved');return
            day_labels=['Mon','Tue','Wed','Thu','Fri','Sat','Sun']
            if not confirm('Save weekly timer?',channel['name']+'[CR]'+', '.join(day_labels[d] for d in days)+' · '+hour.strftime('%H:%M')+
                           '[CR]Duration: %g hours'%(duration/3600),yes_label='Save weekly timer'):return
            rules.add('weekly',channel['name'],self.store.config(),channel_id=channel['id'],weekdays=days,minute=minute,
                      duration=duration,before=padding[0],after=padding[1])
            self.store.command('refresh-rules');notify('Weekly timer saved')
        elif 0<=chosen<len(rows):
            row=rows[chosen];action=select(row['title'],['Status / matching information','Disable' if row['enabled'] else 'Enable','Delete rule'])
            if action==0:error(row.get('message') or 'The rule checks new guide data automatically. Matching future airings appear in Upcoming recordings.')
            elif action==1:rules.set_enabled(row['id'],not row['enabled']);self.store.command('refresh-rules')
            elif action==2 and confirm('Delete rule?',row['title']+'[CR]Existing recording entries are kept.',yes_label='Delete rule'):rules.remove(row['id'])

def show_library(store,channel=None,owner=None,view='recorded'):
    window=RecordingLibrary('SofaTVLibrary.xml',str(ROOT),'Default','1080i',store=store,channel=channel,owner=owner,view=view)
    monitor=_ScreenRefresh(window)
    token=MODALS.enter(window)
    try:window.doModal()
    except (RecordingError,CloudError,OSError,ValueError) as exc:error(str(exc) if isinstance(exc,(RecordingError,CloudError)) else 'Check your drive and the selected settings.')
    finally:
        window.ready=False;monitor.window=None
        del monitor
        del window
        MODALS.leave(token)


class PlaybackControls(ControlCache,xbmcgui.WindowXMLDialog):
    def __init__(self,*args,store,**kwargs):
        super().__init__(*args,**kwargs);self.store=store;self.gate=ActionGate(.15);self.ready=False
    def onInit(self):
        self.clearControlCache()
        self.ready=True;self.window_id=xbmcgui.getCurrentWindowDialogId();self.populate();self.setFocusId(201)
        MODALS.initialized(self)
    def close(self):
        # Retire callbacks before Kodi tears down this custom C++ window.
        # A nested More action may close us before dispatch_click returns.
        if getattr(self,'_closing',False):return
        self._closing=True;self.ready=False
        xbmcgui.Window(10000).clearProperty('sofatv.playback-overlay')
        super().close()
        self.native_closed_ns=time.monotonic_ns()
    def populate(self):
        if not self.ready:return
        home=xbmcgui.Window(10000);channel=self.store.channel(home.getProperty('sofatv.current-channel'))
        native_title=clean_text(xbmc.getInfoLabel('VideoPlayer.Title'),512) if not channel else ''
        if native_title.startswith(('http://','https://','/','special://')):native_title=''
        name=channel['name'] if channel else native_title or 'Your recording';programmes=self.store.programmes(channel['epg_id'],limit=2) if channel else []
        try:snapshot=json.loads(home.getProperty('sofatv.playback-timeline') or '{}')
        except (ValueError,TypeError):snapshot={}
        view=playback_view(snapshot)
        self.getControl(301).setLabel(name)
        self.getControl(302).setLabel(programmes[0]['title'] if programmes else 'Cloud recording' if view['mode']=='cloud' else 'Saved recording' if view['mode']=='recorded' else self.store.meta('playback_status','Playback controls'))
        self.getControl(303).setText(view['detail'])
        self.getControl(304).setLabel(view['label'])
        self.getControl(305).setLabel(('Captured: '+view['captured']) if view['mode']=='live' else view['elapsed'])
        self.getControl(306).setLabel('Rewind opens replay' if view['mode']=='live' else ('−'+view['remaining']) if view['remaining']!='—' else '')
        self.getControl(307).setPercent(view['percent']);self.getControl(307).setVisible(view['timeline_visible'] and view['percent']>0)
        self.getControl(308).setVisible(view['timeline_visible'])
        self.getControl(201).setLabel('Resume' if view['paused'] else 'Pause')
        self.getControl(202).setEnabled(view['mode'] in ('live','replay'))
        self.getControl(203).setEnabled(bool(channel))
        # Direct live pause can start the configured local buffer. Seek buttons
        # likewise remain meaningful even before Kodi has a seekable snapshot.
        can_seek=view['seekable'] or view['mode'] in ('live','replay')
        self.getControl(209).setEnabled(can_seek);self.getControl(210).setEnabled(can_seek)
    @home_action
    def onClick(self,ident):
        if not self.ready:return
        if getattr(self,'_populating',False) or not self.gate.accept(ident):return
        self.gate.busy=True
        try:self.dispatch_click(ident)
        finally:self.gate.busy=False
    def dispatch_click(self,ident):
        if ident==201:self.close();self.store.command('timeshift-pause')
        elif ident==202:self.close();self.store.command('go-live')
        elif ident==203:
            channel=xbmcgui.Window(10000).getProperty('sofatv.current-channel')
            value=self.store.channel(channel) if channel else None
            if value and confirm('Record this channel now?',value['name']+'[CR]Capture saves to your selected recording drive.',yes_label='Record now'):
                self.close();self.store.command('record-now',channel);notify('Starting recording')
            elif not value:error('Record Now is available while watching live TV. Choose a channel in Guide to schedule another recording.')
        elif ident in (209,210):self.close();self.store.command('timeshift-seek',str(-10 if ident==209 else 10))
        elif ident==213:
            self.more()
            if self.ready:self.populate()
        elif ident==212:self.close()
    def more(self):
        chosen=select('Playback options',['Audio','Subtitles','Picture shape','Previous channel','Browse channels','Stop playback'],
                      description='Choose audio, subtitles or picture settings. Back returns to the video controls.')
        if chosen==0:self.track_menu(True)
        elif chosen==1:self.track_menu(False)
        elif chosen==2:
            selected=select('Picture shape',['Normal','Original','Stretch 16:9'])
            if selected>=0:rpc(*playback_request('viewmode',('normal','original','stretch16x9')[selected]))
        elif chosen==3:self.close();self.store.command('previous-channel')
        elif chosen==4:self.close();xbmc.executebuiltin('RunScript(script.sofatv)')
        elif chosen==5:self.close();self.store.command('stop')
    def track_menu(self,audio):
        selected=select('Audio' if audio else 'Subtitles',['Choose track','Synchronization / delay'])
        if selected==0:self.tracks(audio)
        elif selected==1:self.delay(audio)
    def delay(self,audio):
        if audio:
            selected=select('Audio synchronization',[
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
            selected=select('Subtitle synchronization',['Subtitles earlier','Subtitles later','Open delay slider'])
            if selected<0:return
            method,params=playback_request('subtitle_delay',('minus','plus','slider')[selected]);self.close();rpc(method,params)
    def tracks(self,audio):
        properties=rpc('Player.GetProperties',{'playerid':1,'properties':['audiostreams','subtitles']}) or {}
        streams=properties.get('audiostreams' if audio else 'subtitles',[])
        names=[(s.get('language') or 'Undetermined')+' · '+(s.get('name') or s.get('codec') or str(s.get('index',i))) for i,s in enumerate(streams)]
        if not audio:names=['Off']+names
        if not names:error('No alternate tracks are available for this stream.');return
        selected=select('Audio track' if audio else 'Subtitles',names)
        if selected<0:return
        if audio:rpc(*playback_request('audio_stream',streams[selected]['index']))
        else:rpc(*playback_request('subtitle','off' if selected==0 else streams[selected-1]['index']))
    @home_action
    def onAction(self,action):
        if not self.ready:return
        if action.getId() in (10,92):self.close()


def show_controls(store):
    window=PlaybackControls('SofaTVControls.xml',str(ROOT),'Default','1080i',store=store)
    monitor=_ScreenRefresh(window,notification='Other.SofaTV.Playback');home=xbmcgui.Window(10000)
    token=MODALS.enter(window);closed_ns=None
    try:home.setProperty('sofatv.playback-overlay','true');window.doModal()
    finally:
        closed_ns=getattr(window,'native_closed_ns',None)
        window.ready=False;monitor.window=None
        home.clearProperty('sofatv.playback-overlay')
        del monitor
        del window
        MODALS.leave(token)
    return closed_ns
