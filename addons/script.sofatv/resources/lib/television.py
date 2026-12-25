"""The remote-first SofaTV interface. All provider I/O belongs to service.py."""
import json
import os
import sys
import threading
import time
from pathlib import Path

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

ROOT=Path(xbmcvfs.translatePath(xbmcaddon.Addon().getAddonInfo('path')))
sys.path.insert(0,str(ROOT))
from resources.lib.core import Store, clean_text, validate_config, atomic_json
from resources.lib.recording_ui import show_recordings, show_updates, show_cloud, recording_settings
from resources.lib.recording import Timers, RecordingError
from resources.lib.library import Library
from resources.lib.experience import Experience
from resources.lib.ota import Updates
from resources.lib.network import open_network_settings
from resources.lib.ui_models import local_art,home_layout,HOME_ROW_TITLES,HOME_SHORTCUTS,discovery_rows
from resources.lib.ui_dialogs import choose, confirm
from resources.lib.cloud import Cloud
from resources.lib.status_view import recovery_cards
from resources.lib.ui_screens import show_guide, show_library, show_programme, show_controls, PlaybackControls, prompt, error, rpc
from resources.lib.shortcuts import UI_COMMANDS,REMOTE_UI_COMMANDS
from resources.lib.ui_window import ControlCache,MODALS,HomeReturn,home_action


def open_store():
    return Store(xbmcvfs.translatePath('special://profile/addon_data/script.sofatv'))


def label_time(timestamp):return time.strftime('%H:%M',time.localtime(timestamp))


class Television(ControlCache,xbmcgui.WindowXML):
    def __init__(self,*args,**kwargs):
        resume_state=kwargs.pop('resume_state',None)
        super().__init__(*args,**kwargs)
        self._lifecycle=threading.RLock();self._closing=False;self.pending_font=None;self.resume_state=resume_state
        self.generation=str(time.monotonic_ns())
        self.returning_home=False
        self._home_action_depth=0;self._home_request=None;self._home_native_pending=False;self._guide_return=None
        self.store=open_store();self.experience=Experience(self.store)
        self.group=None;self.only_favourites=False;self.search='';self.offset=0
        self.rows=[];self.groups=[];self.view='home';self.revision='';self.ready=False
        self.home=xbmcgui.Window(10000);self.dashboard={};self.dashboard_focus=1101;self.last_click=None;self.select_pair=None;self.settings_position=(resume_state or {}).get('settings_position',0);self.populating=False

    def onInit(self):
        # Native onInit can pump Monitor callbacks while controls are being
        # created. Serialize it with actions and defer a reentrant refresh.
        with self._lifecycle:
            if getattr(self,'_initializing',False):return
            self._initializing=True;self._pending_refresh=False
            self.home.setProperty('sofatv.ui.initializing',getattr(self,'generation',''))
            self.home.clearProperty('sofatv.ui.ready')
            try:
                self.clearControlCache()
                self.ready=True;self.window_id=xbmcgui.getCurrentWindowId();self.home.setProperty('sofatv.window',str(self.window_id))
                self.home.setProperty('sofatv.ui.generation',getattr(self,'generation',''))
                self.apply_preferences();self.populate_groups();self.populate_channels()
                if self._pending_refresh:
                    self._pending_refresh=False;self.populate_groups();self.populate_channels()
                invoking=self._guide_return_focus()
                self.setFocusId(invoking if invoking is not None else (405 if self.resume_state else self.home_focus()))
                if not getattr(self,'returning_home',False):self.home.setProperty('sofatv.ui.ready','true')
            except BaseException:
                self.ready=False;self._cancel_home_completion()
                raise
            finally:
                self._initializing=False;self.home.clearProperty('sofatv.ui.initializing')
            # Activation is asynchronous. Only this actual native initialization
            # can finish a Home return that had to activate the root window.
            if getattr(self,'_home_native_pending',False):
                self._home_native_pending=False;self._complete_home()

    def _show_guide(self,channel_id=None):
        # Keep only scalars for this owned call. A Guide may stay open for hours;
        # its exact lexical frame, rather than a timeout, bounds the return scope.
        request=None
        with self._lifecycle:
            scope=(self.generation,MODALS.home_epoch,self.window_id,self.view)
            if (self.ready and not any(getattr(self,key,False) for key in ('_closing','_initializing','returning_home','pending_font','resume_state'))
                    and not getattr(self,'_home_request',None) and self.store.config() and not self.getProperty('sofatv.setup')
                    and xbmcgui.getCurrentWindowId()==self.window_id and xbmcgui.getCurrentWindowDialogId() in (0,9999)):
                try:ident=self.getFocusId()
                except (RuntimeError,SystemError):ident=None
                if (type(ident) is int and (ident in (100,200) or 400<=ident<=421 or 1100<=ident<=1103)
                        and xbmcgui.getCurrentWindowId()==scope[2] and xbmcgui.getCurrentWindowDialogId() in (0,9999)
                        and scope==(self.generation,MODALS.home_epoch,self.window_id,self.view) and self.ready
                        and not any(getattr(self,key,False) for key in ('_closing','_initializing','returning_home','pending_font','resume_state'))
                        and not getattr(self,'_home_request',None)):
                    request=scope+(ident,)
                    self._guide_return=request
        try:show_guide(self.store,channel_id)
        finally:
            with self._lifecycle:
                if getattr(self,'_guide_return',None) is request:self._guide_return=None

    def _guide_return_focus(self):
        request=getattr(self,'_guide_return',None);self._guide_return=None
        if not isinstance(request,tuple) or len(request)!=5:return None
        generation,epoch,native,view,ident=request
        if (generation!=self.generation or type(epoch) is not int or epoch!=MODALS.home_epoch
                or type(native) is not int or native!=self.window_id or view!=self.view
                or type(ident) is not int or not (ident in (100,200) or 400<=ident<=421 or 1100<=ident<=1103)
                or not self.ready or any(getattr(self,key,False) for key in ('_closing','returning_home','pending_font','resume_state'))
                or getattr(self,'_home_request',None) or not self.store.config() or self.getProperty('sofatv.setup')
                or self.home.getProperty('sofatv.ui.generation')!=generation
                or self.home.getProperty('sofatv.window')!=str(native)
                or xbmcgui.getCurrentWindowId()!=native or xbmcgui.getCurrentWindowDialogId() not in (0,9999)
                or not xbmc.getCondVisibility('Control.IsVisible('+str(ident)+')')
                or not xbmc.getCondVisibility('Control.IsEnabled('+str(ident)+')')):return None
        # Recheck native foreground after the visibility queries, then scalar
        # scope after those native reads: either may dispatch a queued callback.
        if xbmcgui.getCurrentWindowId()!=native or xbmcgui.getCurrentWindowDialogId() not in (0,9999):return None
        if (generation!=self.generation or epoch!=MODALS.home_epoch or native!=self.window_id or view!=self.view
                or not self.ready or any(getattr(self,key,False) for key in ('_closing','returning_home','pending_font','resume_state'))
                or getattr(self,'_home_request',None)):return None
        return ident

    def _enter_home_action(self):
        with self._lifecycle:
            depth=getattr(self,'_home_action_depth',0)
            if depth>=16:raise RuntimeError('Too many nested SofaTV actions')
            self._home_action_depth=depth+1

    def _leave_home_action(self,failed=False):
        with self._lifecycle:
            self._home_action_depth=max(0,getattr(self,'_home_action_depth',0)-1)
            if failed:self._cancel_home_completion()
            if not self._home_action_depth:MODALS.complete()

    def _home_request_valid(self):
        request=getattr(self,'_home_request',None)
        return (isinstance(request,tuple) and len(request)==2 and request[0]==self.generation
            and type(request[1]) is int and 0<=time.monotonic_ns()-request[1]<=5_000_000_000
            and self.ready and not self._closing
            and self.home.getProperty('sofatv.ui.generation')==self.generation
            and self.home.getProperty('sofatv.window')==str(self.window_id))

    def _cancel_home_completion(self):
        self._home_request=None;self._home_native_pending=False;self.returning_home=False;self._guide_return=None
        MODALS.cancel(getattr(self,'generation',''))
        if self.home.getProperty('sofatv.ui.generation')==getattr(self,'generation',None):
            self.home.clearProperty('sofatv.ui.home_complete')
            if self.ready and not self._closing and not getattr(self,'_initializing',False):self.home.setProperty('sofatv.ui.ready','true')

    def _complete_home(self):
        if getattr(self,'_home_request',None) is None:return False
        if not self._home_request_valid():self._cancel_home_completion();return False
        if (not self.returning_home or self._home_native_pending or self._initializing or self._home_action_depth
                or MODALS.stack or MODALS.pending or MODALS.opening_home or MODALS.closing):return False
        focused=self.getFocusId()
        if (xbmcgui.getCurrentWindowId()!=self.window_id or xbmcgui.getCurrentWindowDialogId() not in (0,9999)
                or self.view!='home' or focused!=self.home_focus()):return False
        if focused in (1100,1101,1102,1103):self.dashboard_focus=focused
        generation,sent=self._home_request;epoch=MODALS.home_epoch;selection_scope=self._selectionScope()
        # Models rebuilt while Home was pending intentionally rejected action
        # selection. Repaint only that matching model before acknowledging Home;
        # keep returning_home set so actions remain blocked throughout painting.
        self._enter_home_action()
        self._home_completion_paint=(generation,sent,epoch,self.window_id)
        try:self.update_details()
        except BaseException:
            self._cancel_home_completion();raise
        finally:
            self._home_completion_paint=None
            self._leave_home_action()
        if self._home_request!=(generation,sent) or self.generation!=generation:return False
        if not self._home_request_valid():self._cancel_home_completion();return False
        self.home.setProperty('sofatv.ui.ready','true')
        if (self._home_native_pending or self._initializing or self._home_action_depth
                or MODALS.stack or MODALS.pending or MODALS.opening_home or MODALS.closing
                or self.view!='home' or self.getFocusId()!=self.home_focus()
                or xbmcgui.getCurrentWindowId()!=self.window_id or xbmcgui.getCurrentWindowDialogId() not in (0,9999)):return False
        if (self.home.getProperty('sofatv.ui.generation')!=generation
                or self.home.getProperty('sofatv.window')!=str(self.window_id)):return False
        # GUI calls above may pump a newer Home, retirement or owner replacement.
        if (self._home_request!=(generation,sent) or self.generation!=generation or MODALS.home_epoch!=epoch
                or not self.ready or self._closing or not self.returning_home or self._selectionScope()!=selection_scope):return False
        self._home_request=None;self.returning_home=False
        # This is last: no focus/model/native work may follow the receipt.
        self.home.setProperty('sofatv.ui.home_complete',generation+'|'+str(sent))
        return True

    def home_focus(self):
        if self.store.config():return 1101 if self.store.count() else 405
        address=xbmc.getIPAddress()
        return 406 if address and address not in ('0.0.0.0','127.0.0.1','::1') else 411

    def close(self):
        # Font reload invalidates Kodi controls. Retire before the native close,
        # including callbacks already queued by the GUI or the refresh monitor.
        with self._lifecycle:
            if self._closing:return
            self._closing=True;self.ready=False
            self._cancel_home_completion()
            self.home.clearProperty('sofatv.ui.initializing')
            MODALS.cancel(getattr(self,'generation',''))
            self.home.clearProperty('sofatv.window');self.home.clearProperty('sofatv.ui.ready')
            self.home.clearProperty('sofatv.ui.generation')
            super().close()

    def apply_preferences(self):
        prefs=self.experience.prefs()
        self.home.setProperty('sofatv.high_contrast','true' if prefs.get('high_contrast') else '')

    def populate_groups(self):
        if not self.ready:return
        self.groups=[{'id':None,'name':'All channels'},{'id':'__favourites','name':'Favourites'}]+self.experience.categories()
        control=self.getControl(200);self.setListItems(200,[xbmcgui.ListItem(label=g['name']) for g in self.groups])
        self.selectListItem(200,next((i for i,g in enumerate(self.groups) if g['id']==self.group),0))

    def dashboard_item(self,row):
        kind=row.get('kind','channel')
        if kind in ('recording','timer','cloud','vod','series','episode','provider'):
            title=row['title'];subtitle=row.get('channel_name','')
            if kind=='timer':subtitle=time.strftime('%a %H:%M',time.localtime(row['event_start']))+' · '+subtitle
            elif kind=='recording':subtitle='Resume · '+subtitle
            else:subtitle={'cloud':'Cloud recording','vod':'Provider movie','series':'Provider series','episode':'Provider episode','provider':'Provider title'}[kind]
            number='REC' if kind=='timer' else 'PLAY'
        elif kind=='empty':title=row['name'];subtitle=row['subtitle'];number='+'
        else:
            programme=getattr(self,'dashboard_programmes',{}).get(str(row.get('epg_id','')))
            title=row['name'];subtitle=(('Next: ' if programme['start']>time.time() else '')+programme['title']) if programme else 'Live television · no guide supplied'
            number=str(row['num']).zfill(2)
        item=xbmcgui.ListItem(label=title,label2=subtitle);item.setProperty('number',number)
        art=local_art(row.get('thumbnail')) or local_art(row.get('icon'))
        if art:item.setArt({'icon':art,'thumb':art})
        return item

    def populate_dashboard(self):
        library=Library(self.store,Timers(self.store));layout=home_layout(self.experience.prefs())
        continuing=[dict(r,kind='recording') for r in library.items('continue',limit=20) if self.experience.allow_play('recording',r['id'])]
        favourites=self.experience.channels(favourite=True,limit=24)
        preferred=favourites or self.experience.recent(limit=24)
        live=self.experience.channels(limit=24)
        upcoming=[dict(r,kind='timer') for r in library.items('upcoming',limit=20) if self.experience.allow_play('recording',r['id'])]
        saved=[]
        if 'watchlist' in layout['rows']:
            for row in self.experience.watchlist()[:24]:
                row=dict(row)
                if row['kind']=='channel':
                    channel=self.experience.channel(row['id'])
                    if channel:saved.append(dict(channel,kind='channel'))
                else:saved.append(row)
        source={'continue':continuing,'favourites':[dict(r,kind='channel') for r in preferred],
                'live':[dict(r,kind='channel') for r in live],'upcoming':upcoming,'watchlist':saved}
        # One guide query for the entire home canvas, rather than a read per tile.
        ids=list({str(r.get('epg_id')) for rows in source.values() for r in rows if r.get('epg_id')})
        self.dashboard_programmes={}
        if ids:
            with self.store.connect() as db:
                for p in db.execute('SELECT * FROM programmes WHERE channel IN ('+','.join('?' for _ in ids)+') AND stop>? AND start<? ORDER BY start LIMIT 2000',ids+[int(time.time()),int(time.time())+86400]):
                    if p['channel'] not in self.dashboard_programmes:self.dashboard_programmes[p['channel']]=dict(p)
        empty={'continue':('Nothing to resume yet','Your recordings will appear here.','library'),
               'favourites':('Choose your favourites','Watch a channel, then add it to favourites.','live'),
               'live':('Your channels are on the way','Refresh channels or check your provider.','refresh'),
               'upcoming':('Plan your next watch','Choose a programme in Guide to record.','guide'),
               'watchlist':('Save your next watch','Open Details, then add to your watchlist.','watchlist')}
        previous=self.dashboard;positions=self.paintPositions({ident:len(previous.get(ident,[])) for ident in (1100,1101,1102,1103)});self.dashboard={}
        for slot,key in enumerate(layout['rows']):
            ident=1100+slot;rows=source[key]
            title=HOME_ROW_TITLES[key]
            if key=='favourites' and not favourites:title='Recently watched'
            self.getControl(1200+slot).setLabel(title)
            if not rows:
                name,subtitle,action=empty[key];rows=[{'id':'empty-'+str(ident),'kind':'empty','name':name,'subtitle':subtitle,'action':action}]
            self.dashboard[ident]=rows;control=self.getControl(ident);position=positions.get(ident,-1)
            old=previous.get(ident,[]);selected=old[position]['id'] if 0<=position<len(old) else None
            position=next((i for i,row in enumerate(rows) if row['id']==selected),max(0,min(position,len(rows)-1)))
            self.setListItems(ident,[self.dashboard_item(row) for row in rows]);self.selectListItem(ident,position)
        self.shortcut_actions=dict(zip((412,401,403,409,404),layout['shortcuts']))
        for ident,key in self.shortcut_actions.items():self.getControl(ident).setLabel(HOME_SHORTCUTS[key])
        from resources.lib.profiles import Profiles
        profile=Profiles(self.store).active()
        self.getControl(1250).setLabel('Welcome home, '+profile['name'] if profile['id']!='default' else 'Welcome home')
        self.getControl(1251).setLabel('Your channels and recordings, together.  ·  Your TV to arrange your home')
        self.update_details()

    def populate_channels(self):
        if not self.ready or getattr(self,'populating',False):return
        self.populating=True
        try:self._populate_channels()
        finally:self.populating=False

    def _populate_channels(self):
        old=self.selected_row();was_setup=bool(self.getProperty('sofatv.setup'))
        self.revision=self.store.meta('revision');configured=bool(self.store.config())
        self.setProperty('sofatv.section',self.view)
        self.setProperty('sofatv.setup','' if configured else 'true')
        self.has_more=False
        if self.view=='home':
            self.populate_dashboard();return
        if self.view=='search':
            result=self.experience.search(self.search,limit=120) if self.search else {}
            if self.search:
                values=result.get('provider',[])
                for kind in ('vod','series','episode'):result[kind]=[r for r in values if r.get('kind')==kind]
            self.rows=[]
            for row in discovery_rows(result):
                if row['kind']=='programme':
                    channel=self.experience.channel(row.get('channel_id',''))
                    if channel:self.rows.append(dict(channel,kind='programme',programme=row,result_key=row['result_key']))
                elif row['kind']=='channel' or self.experience.allow_play('provider' if row['kind'] in ('vod','series','episode') else row['kind'],row.get('media_id',row['id'])):self.rows.append(row)
            title='Search: '+self.search if self.search else 'Search';subtitle='Channels · programmes · USB & cloud recordings · movies · series'+(' · Narrow your search for more' if result.get('truncated') else '')
        else:
            channels=self.experience.channels(self.group,self.only_favourites,self.search,self.offset,251)
            self.has_more=len(channels)>250;self.rows=[dict(c,kind='channel') for c in channels[:250]]
            title='Favourites' if self.only_favourites else 'Live TV';subtitle='%s channels · Your list, your way.'%self.store.count()
        items=[]
        for row in self.rows:
            kind=row.get('kind','channel')
            if kind in ('recording','cloud','vod','series','episode'):
                label=row['title'];sub={'recording':'USB recording','cloud':'Cloud recording','vod':'Provider movie','series':'Provider series','episode':'Provider episode','provider':'Provider title'}[kind]+' · '+row.get('channel_name','');number='PLAY';star=''
            else:
                p=row.get('programme')
                if not p:
                    programmes=self.store.programmes(row.get('epg_id',''),limit=1);p=programmes[0] if programmes else None
                label=row['name'];sub=(('Next: ' if p['start']>time.time() else '')+p['title']) if p else 'Live television'
                if kind=='programme':label=p['title'];sub=row['name']+' · '+time.strftime('%a %H:%M',time.localtime(p['start']))
                number=str(row['num']).zfill(2);star='★' if row.get('favourite') else ''
            item=xbmcgui.ListItem(label=label,label2=sub)
            if local_art(row.get('icon')):item.setArt({'icon':row['icon'],'thumb':row['icon']})
            item.setProperty('number',number);item.setProperty('star',star);items.append(item)
        if self.view=='live' and self.offset:items.append(xbmcgui.ListItem(label='← Previous channels'))
        if self.has_more:items.append(xbmcgui.ListItem(label='More channels →'))
        control=self.getControl(100);self.setListItems(100,items)
        if old:self.selectListItem(100,next((i for i,r in enumerate(self.rows) if r['id']==old['id'] and r.get('kind')==old.get('kind')),0))
        self.getControl(301).setLabel(title);self.getControl(302).setLabel(subtitle)
        self.getControl(309).setText('Search for a team, programme or channel.' if self.view=='search' and not self.search else
            'No recent channels yet.[CR]Choose All channels on the left, or open Live TV.' if self.view=='home' and self.group in (None,'recent') and configured and not items else
            'Nothing here yet.[CR]Watch a channel, add a favourite, or schedule a recording from Guide.' if configured and not items else
            'Your channels will appear after setup.' if not items else '')
        self.store.set_meta('zap_context',json.dumps({'category':self.group if self.view=='live' else None,'favourite':self.only_favourites,'search':self.search if self.view=='live' else ''}))
        self.update_details()
        if was_setup and configured:self.setFocusId(100 if self.rows else 405)

    def selected_row(self,paint=False):
        if not self.ready:return None
        if self.view=='home':
            rows=self.dashboard.get(self.dashboard_focus,[]);pos=self.paintPositions({self.dashboard_focus:len(rows)}).get(self.dashboard_focus,-1) if paint else self.selectedPosition(self.dashboard_focus)
            return rows[pos] if 0<=pos<len(rows) else None
        if not self.rows:return None
        pos=self.paintPositions({100:len(self.rows)+int(bool(self.offset))+int(bool(self.has_more))}).get(100,-1) if paint else self.selectedPosition(100)
        return self.rows[pos] if 0<=pos<len(self.rows) else None

    def selected(self):
        row=self.selected_row()
        return row if row and row.get('kind','channel') in ('channel','programme') else None

    def update_details(self):
        if not self.ready:return
        row=self.selected_row(paint=True)
        kind=row.get('kind','channel') if row else ''
        for ident in (417,418):self.getControl(ident).setEnabled(bool(row and kind in ('channel','programme')))
        self.getControl(416).setEnabled(bool(row and kind!='empty'))
        self.getControl(415).setLabel('Resume' if kind=='recording' else 'Open' if kind in ('timer','empty') else 'Watch')
        if self.view=='home':
            title=(row.get('title') or row.get('name','')) if row else 'Choose something to watch'
            self.getControl(1204).setLabel(title)
            return
        if not row:self.getControl(303).setLabel('Your next watch');self.getControl(304).setText('Choose something to watch, or browse the Guide.');return
        if row.get('kind') in ('recording','cloud','vod','series','episode'):
            self.getControl(303).setLabel(row['title']);self.getControl(304).setText(row.get('channel_name','')+'[CR][CR]'+row.get('message','')+'[CR][CR]OK resumes this recording.');return
        self.getControl(303).setLabel(row['name'])
        programmes=[row['programme']] if row.get('programme') else self.store.programmes(row.get('epg_id',''),limit=2)
        parts=[]
        for i,p in enumerate(programmes):
            when='ON NOW' if p['start']<=time.time()<p['stop'] else time.strftime('%a %H:%M',time.localtime(p['start']))
            parts.extend(['[COLOR FFD6EF91]'+when+'[/COLOR]  '+p['title']])
            if i==0 and p.get('description'):parts.append(p['description'])
            parts.append('')
        self.getControl(304).setText('[CR]'.join(parts) or 'Live television[CR][CR]No guide information was supplied.')

    def activate(self):
        row=self.selected_row()
        if row:
            if row.get('kind')=='empty':
                action=row['action']
                if action=='guide':self._show_guide()
                elif action=='library':show_library(self.store,owner=self)
                elif action=='watchlist':
                    from resources.lib.ui_hub import YourTV
                    YourTV(self).run('watchlist')
                elif action=='refresh':self.store.command('refresh');xbmcgui.Dialog().notification('SofaTV','Refreshing channels in the background')
                else:self.view='live';self.group=None;self.populate_groups();self.populate_channels();self.setFocusId(200)
            elif row.get('kind') in ('cloud','vod','series','episode','provider'):
                from resources.lib.ui_hub import YourTV
                YourTV(self).play(row)
            elif row.get('kind')=='timer':show_library(self.store,owner=self,view='upcoming')
            elif row.get('kind')=='recording':self.store.command('play-cloud' if row.get('cloud_verified') and not row.get('available',True) else 'play-recording',json.dumps({'id':row['id'],'resume':True}))
            elif row.get('kind')=='programme':show_programme(self.store,row,row['programme'])
            else:self.store.command('play',row['id'])
        elif self.view=='live':
            selected=self.selectedPosition(100)
            total=len(self.rows)+int(bool(self.offset))+int(bool(self.has_more))
            if not len(self.rows)<=selected<total:return
            pos=selected-len(self.rows)
            self.offset=max(0,self.offset-250) if self.offset and pos==0 else self.offset+250;self.populate_channels()

    @home_action
    def onClick(self,ident):
        if self.ready:self.activate_click(ident,'click')

    def activate_click(self,ident,source='click'):
        with self._lifecycle:
            if not self.ready or getattr(self,'populating',False):return
            pair=getattr(self,'select_pair',None)
            paired=bool(source=='click' and pair and pair[1]=='action' and pair[0]==ident)
            if paired:
                self.select_pair=None
                if pair[2]:return
            rail=ident in (1100,1101,1102,1103)
            if rail and getattr(self,'view',None)!='home':return
            if rail:self.dashboard_focus=ident
            row=self.selected_row();key=(ident,row.get('id') if row else None);now=time.monotonic()
            if self.last_click and self.last_click[0]==key and now-self.last_click[1]<.3:return
            self.last_click=(key,now)
            self.select_pair=None if paired else (ident,source,True)
            try:self.dispatch_click(ident)
            except (ValueError,OSError,RecordingError) as exc:
                error(str(exc) if isinstance(exc,RecordingError) else 'The action could not finish. Check the selected setting or drive.')

    def dispatch_click(self,ident):
        if not self.ready:return
        defaults={412:'home',401:'live',403:'guide',409:'library',404:'search'}
        action=getattr(self,'shortcut_actions',{}).get(ident)
        if ident in defaults and action and action!=defaults[ident]:self.shortcut(action);return
        if ident==200:
            pos=self.selectedPosition(200,focus=200)
            if not 0<=pos<len(self.groups):return
            chosen=self.groups[pos]['id']
            self.only_favourites=chosen=='__favourites';self.group=None if self.only_favourites else chosen
            self.offset=0;self.search='';self.populate_channels();self.setFocusId(100 if self.rows else 200)
        elif ident in (100,415,1100,1101,1102,1103):
            if 1100<=ident<=1103:self.dashboard_focus=ident
            self.activate()
        elif ident in (412,401,402):
            self.view='home' if ident==412 else 'live';self.only_favourites=ident==402;self.group=None;self.offset=0;self.search='';self.populate_groups();self.populate_channels();self.setFocusId(self.home_focus() if self.view=='home' else 200)
        elif ident==403:self._show_guide(self.selected()['id'] if self.selected() else None)
        elif ident==404:
            query=prompt(self.search,'Search everything on SofaTV')
            if query is not None:self.search=query;self.view='search';self.populate_channels();self.setFocusId(100 if self.rows else 404)
        elif ident==409:show_library(self.store,self.selected(),owner=self)
        elif ident==410:show_updates(self,Updates(os.environ.get('SOFATV_HELPER_ROOT','/storage/.config/sofatv')))
        elif ident==419:
            from resources.lib.ui_hub import YourTV
            YourTV(self).run()
        elif ident==405:self.settings()
        elif ident==406:self.store.command('pair-companion' if self.getProperty('sofatv.pair_mode')=='companion' else 'pair');self.setProperty('sofatv.setup','true')
        elif ident==407:self.clearProperty('sofatv.setup');self.clearProperty('sofatv.pair_mode');self.setFocusId(405)
        elif ident==408:
            if self.getProperty('sofatv.pair_mode')=='companion':
                from resources.lib.ui_hub import YourTV
                YourTV(self).companion()
            else:self.remote_setup()
        elif ident==411:self.network_setup()
        elif ident==420:self.setup_checklist()
        elif ident==421:self.status_recovery()
        elif ident==416:
            row=self.selected_row();channel=self.selected()
            if row and row.get('kind') in ('cloud','vod','series','episode','provider'):
                from resources.lib.ui_hub import YourTV
                YourTV(self).media_options(row)
            elif row and row.get('kind') in ('recording','timer'):show_library(self.store,owner=self,view='upcoming' if row.get('kind')=='timer' else 'recorded')
            elif channel:show_programme(self.store,channel,row.get('programme') if row else None)
        elif ident==417:self.favourite()
        elif ident==418:self.organize()
        if self.ready:self.update_details()

    def shortcut(self,action):
        if action in ('home','live'):
            self.view=action;self.only_favourites=False;self.group=None;self.offset=0;self.search=''
            self.populate_groups();self.populate_channels();self.setFocusId(self.home_focus() if action=='home' else 200)
        elif action=='guide':self._show_guide()
        elif action=='library':show_library(self.store,owner=self)
        elif action=='search':
            query=prompt(self.search,'Search everything on SofaTV')
            if query is not None:self.search=query;self.view='search';self.populate_channels();self.setFocusId(100 if self.rows else 404)
        else:
            from resources.lib.ui_hub import YourTV
            YourTV(self).run(action)

    def favourite(self):
        channel=self.selected()
        if channel:self.experience.toggle_favourite(channel['id']);self.populate_channels()

    def organize(self):
        channel=self.selected()
        if not channel:return
        choice=choose(channel['name'],['Rename channel','Change channel number','Hide channel','Guide mapping','Recording options','Hide this channel group'])
        try:
            if choice==0:
                name=prompt(channel['name'],'Channel name')
                if name:self.experience.set_channel(channel['id'],name=clean_text(name,100))
            elif choice==1:
                number=prompt(channel['num'],'Channel number')
                if number is not None:self.experience.set_channel(channel['id'],number=int(number))
            elif choice==2 and confirm('Hide channel?',channel['name']+'[CR]Restore hidden channels from Settings.'):
                self.experience.set_channel(channel['id'],hidden=True)
            elif choice==3:
                value=prompt(channel.get('epg_id',''),'Guide channel ID · match your XMLTV source')
                if value is not None:self.experience.set_channel(channel['id'],epg_id=value)
            elif choice==4:show_programme(self.store,channel)
            elif choice==5 and channel.get('category') and confirm('Hide channel group?',
                'All channels in this group will be hidden from normal browsing. Restore it in Settings → Hidden channels and groups.'):
                self.experience.set_group(channel['category'],True);self.group=None;self.populate_groups()
            self.populate_channels()
        except (ValueError,OSError):error('The channel setting could not be saved. Check the entered value.')

    def network_setup(self):open_network_settings(xbmcgui.Dialog(),xbmc.executebuiltin,recording_busy=Timers(self.store).busy(within=600))

    def settings(self):
        if self.experience.pin_enabled():
            pin=prompt('','Settings PIN',True)
            if pin is None or not self.experience.check_pin(pin):error('Incorrect PIN.');return
        choices=['Wi-Fi / Ethernet','Provider · link with phone','Provider · enter with remote','Refresh channels and guide',
                 'Recording storage and connection budget','pCloud connection','Picture and playback','Accessibility and startup',
                 'Hidden channels and groups','Household PIN','Software updates','Backup and recovery','Diagnostics',
                 'Advanced display, audio and remote settings','Reboot box','Shut down box','First-run checklist','Status & recovery']
        selected=choose('Settings',choices,preselect=self.settings_position,details=[
            'Connect Ethernet or configure the Pi Wi-Fi. Network setup uses the system controls.',
            'Open a temporary phone setup code. The phone must use the same home network.',
            'Enter your own subscription with the remote keyboard.',
            'Reload the channel catalogue and programme guide in the background.',
            'Choose USB storage and allocate this box a share of your provider connection allowance.',
            'Manage your linked pCloud account and verified recording copies.',
            'Choose display output, live pause and playback options.',
            'Larger text, stronger focus and optional last-channel startup.',
            'Restore channels or groups hidden from the normal guide.',
            'Protect Settings, profile restrictions and changes out of a restricted profile with a household PIN.',
            'Signed app updates, release channel and optional idle installation.',
            'Save or restore preferences and rules; account logins and video are excluded.',
            'Export a local diagnostic report with account details removed.',
            'Open advanced system controls for display, audio and remote troubleshooting.',
            'Restart only when no recording is active or imminent.',
            'Shut down only when no recording is active or imminent.',
            'Review network, provider, storage, pCloud and remote readiness.',
            'Read cached status, then retry channels, reconnect storage, manage pCloud or check updates.'],description='Choose a setting. Your changes stay on this box.')
        if selected>=0:self.settings_position=selected
        if selected==0:self.network_setup()
        elif selected==1:self.clearProperty('sofatv.pair_mode');self.store.command('pair');self.setProperty('sofatv.setup','true');self.setFocusId(407)
        elif selected==2:self.remote_setup()
        elif selected==3:self.store.command('refresh');xbmcgui.Dialog().notification('SofaTV','Refreshing in the background')
        elif selected==4:recording_settings(self.store)
        elif selected==5:show_cloud(self)
        elif selected==6:self.picture_settings()
        elif selected==7:self.accessibility()
        elif selected==8:
            kind=choose('Restore hidden content',['Channels','Channel groups'])
            if kind==0:
                rows=[c for c in self.experience.channels(limit=100000,include_hidden=True) if c.get('hidden')]
                choice=choose('Restore hidden channel',[c['name'] for c in rows])
                if 0<=choice<len(rows):self.experience.set_channel(rows[choice]['id'],hidden=False)
                elif not rows:error('No hidden channels.')
            elif kind==1:
                visible={g['id'] for g in self.experience.categories()};rows=[g for g in self.store.categories() if g['id'] not in visible]
                choice=choose('Restore hidden group',[g['name'] for g in rows])
                if 0<=choice<len(rows):self.experience.set_group(rows[choice]['id'],False)
                elif not rows:error('No hidden channel groups.')
            self.populate_groups();self.populate_channels()
        elif selected==9:
            pin=prompt('','New settings PIN · leave blank to remove',True)
            if pin is not None:
                repeated=prompt('','Repeat the PIN',True)
                if repeated==pin:
                    try:self.experience.set_pin(pin);xbmcgui.Dialog().notification('SofaTV','Settings PIN updated')
                    except ValueError:error('Use a PIN with 4–8 digits.')
                else:error('The PINs did not match.')
        elif selected==10:show_updates(self,Updates(os.environ.get('SOFATV_HELPER_ROOT','/storage/.config/sofatv')))
        elif selected==11:self.backup_settings()
        elif selected==12:self.diagnostics()
        elif selected==13:xbmc.executebuiltin('ActivateWindow(settings)')
        elif selected==16:self.setup_checklist()
        elif selected==17:self.status_recovery()
        elif selected in (14,15) and confirm('SofaTV','Restart the box?' if selected==14 else 'Shut down? Reconnect power to turn it on again.'):
            if Timers(self.store).busy(within=600):error('A recording is active or due within ten minutes. Cancel it before shutting down.')
            else:xbmc.executebuiltin('Reboot' if selected==14 else 'Powerdown')

    def status_recovery(self):
        """Show cached status and explicit recovery actions; no GUI HTTP work."""
        while True:
            timers=Timers(self.store);cloud=Cloud(self.store,timers);library=Library(self.store,timers,cloud)
            config=self.store.config() or {};cloud_config=cloud.config() or {}
            private=[config.get(key) for key in ('server','username','password')]+[cloud_config.get('token')]
            keys=('status','guide_status','playback_status','rule_status','cloud_status','update_status')
            meta={key:self.store.meta(key) for key in keys}
            capacity=library.capacity(self.experience.prefs().get('bitrate_mbps',10))
            options=cloud.options();address=xbmc.getIPAddress()
            network=bool(address and address not in ('0.0.0.0','127.0.0.1','::1'))
            labels,details=recovery_cards(meta,capacity,timers.options()['connections'],network,options['connected'],options['enabled'],private)
            details[-1]+='[CR]Build '+str(xbmcaddon.Addon().getAddonInfo('version'))
            selected=choose('Status & recovery',labels,details=details,description='Local cached status · choose an action only when you need it.')
            if selected<=0:return
            if selected in (2,3,4,5,7) and self.experience.pin_enabled():
                pin=prompt('','Settings PIN',True)
                if pin is None:continue
                if not self.experience.check_pin(pin):error('Incorrect PIN.');continue
            if selected==1:
                self.store.command('refresh');xbmcgui.Dialog().notification('SofaTV','Retrying channels and guide in the background')
            elif selected==2:self.network_setup();return
            elif selected==3:recording_settings(self.store)
            elif selected==4:
                actions=['Back','Retry finished uploads','pCloud account / upload settings'] if options['connected'] else ['Back','Link pCloud']
                choice=choose('pCloud recovery',actions,description='Local recordings are kept. Transfers run when the box is idle.')
                if choice==1 and options['connected']:
                    if not options['enabled'] and not confirm('Resume pCloud uploads?','Finished recordings can upload when the box is idle. Local copies are kept.',yes_label='Resume and retry'):continue
                    if not options['enabled']:cloud.set_enabled(True)
                    cloud.retry_now();self.store.command('refresh-cloud-library')
                    xbmcgui.Dialog().notification('SofaTV','Retry queued · uploads resume when idle')
                elif choice>0:show_cloud(self)
            elif selected==5:show_updates(self,Updates(os.environ.get('SOFATV_HELPER_ROOT','/storage/.config/sofatv')))
            elif selected==6:show_library(self.store,owner=self,view='upcoming')
            elif selected==7:self.diagnostics()
            elif selected==8:choose('About SofaTV',['Back'],description=details[-1])

    def setup_checklist(self):
        while True:
            address=xbmc.getIPAddress();connected=bool(address and address not in ('0.0.0.0','127.0.0.1'))
            configured=bool(self.store.config());timers=Timers(self.store);folder=timers.options().get('folder','')
            storage=bool(folder and Path(folder).is_dir());cloud=Cloud(self.store,timers).options().get('connected',False)
            remote=self.store.meta('remote_check')=='complete'
            states=[connected,configured,storage,cloud,remote]
            labels=['Network','Provider account','Recording drive','pCloud copies · optional','Remote controls']
            choices=[('✓  ' if ready else '○  ')+label for ready,label in zip(states,labels)]+['Return to SofaTV']
            details=['Network connected.' if connected else 'Connect Ethernet or choose a Wi-Fi network.',
                     'Provider account saved. Check that its channels play.' if configured else 'Link with your phone or enter your Xtream details with the remote.',
                     'Recording folder selected. Test the actual drive before an important event.' if storage else 'Choose a folder on an attached USB drive for recordings and live pause.',
                     'pCloud is linked. Completed parts are checksum verified when uploaded.' if cloud else 'Link pCloud if you want verified copies and cloud playback. Local recording works without it.',
                     'Arrow/OK/Back check completed.' if remote else 'Check that arrows move focus, OK selects and Back returns.',
                     'Provider setup is needed for channels. Storage and pCloud can be configured later.']
            selected=choose('Get ready to watch',choices,details=details,description='Complete the essentials, then make yourself comfortable.')
            if selected<0 or selected==5:break
            if selected==0:self.network_setup();return
            elif selected==1:
                choice=choose('Add your provider',['Use phone setup','Enter with remote'])
                if choice==0:self.store.command('pair');self.setProperty('sofatv.setup','true');self.setFocusId(406);return
                elif choice==1:self.remote_setup()
            elif selected==2:recording_settings(self.store)
            elif selected==3:show_cloud(self)
            elif selected==4:
                if confirm('Check your remote','Use the arrows to choose Confirm, press OK, then use Back to leave the next menu. If these work, your essential controls are ready.',yes_label='Controls work'):
                    self.store.set_meta('remote_check','complete')
        self.populate_channels()

    def picture_settings(self):
        prefs=self.experience.prefs();selected=choose('Picture and playback',[
            'Fast HD · fixed 1080p60','Use TV preferred resolution / 4K','Timeshift: '+('On' if prefs.get('timeshift') else 'Off'),
            'Timeshift buffer length and size','Audio, subtitles and picture shape'])
        if selected in (0,1):
            if rpc('Settings.SetSettingValue',{'setting':'videoscreen.screenmode','value':'0192001080060.00000pstd' if selected==0 else 'DESKTOP'}) is not True:error('Select the output mode in Advanced display settings.')
        elif selected==2:
            enabled=not prefs.get('timeshift')
            if enabled and not Timers(self.store).options()['folder']:
                recording_settings(self.store)
                if not Timers(self.store).options()['folder']:error('Choose a USB recording folder before enabling the live buffer.');return
            self.experience.set_prefs(timeshift=enabled);xbmcgui.Dialog().notification('SofaTV','Timeshift change applies on the next channel tune')
        elif selected==3:
            minutes=choose('Maximum live buffer duration',['15 minutes','30 minutes','60 minutes','120 minutes'],preselect=1)
            if minutes<0:return
            size=choose('Maximum live buffer storage',['512 MiB','1 GiB','2 GiB','4 GiB'],preselect=2)
            if size>=0:self.experience.set_prefs(timeshift_minutes=(15,30,60,120)[minutes],timeshift_megabytes=(512,1024,2048,4096)[size]);xbmcgui.Dialog().notification('SofaTV','Buffer settings apply on the next channel tune')
        elif selected==4:
            if xbmc.Player().isPlayingVideo():show_controls(self.store)
            else:error('Start playback to choose tracks and picture shape.')

    def accessibility(self):
        prefs=self.experience.prefs();selected=choose('Accessibility and startup',[
            'Larger text: '+('On' if prefs.get('large_text') else 'Off'),
            'High contrast focus: '+('On' if prefs.get('high_contrast') else 'Off'),
            'Start on last channel: '+('On' if prefs.get('startup_last') else 'Off')])
        if selected==0:
            enabled=not prefs.get('large_text');self.experience.set_prefs(large_text=enabled)
            self.pending_font='SofaLarge' if enabled else 'Default'
            self.close()
        elif selected==1:self.experience.set_prefs(high_contrast=not prefs.get('high_contrast'));self.apply_preferences()
        elif selected==2:self.experience.set_prefs(startup_last=not prefs.get('startup_last'))

    def backup_settings(self):
        selected=choose('Backup and recovery',['Save settings backup · logins excluded','Restore settings backup'])
        if selected==0:
            folder=xbmcgui.Dialog().browseSingle(0,'Choose a backup folder','files','',False,False,'/var/media/')
            if folder:
                self.store.command('backup-settings',str(Path(folder)/('SofaTV-settings-'+time.strftime('%Y%m%d-%H%M')+'.zip')))
                xbmcgui.Dialog().notification('SofaTV','Saving settings in the background. Account logins are excluded.')
        elif selected==1:
            filename=xbmcgui.Dialog().browseSingle(1,'Choose SofaTV settings backup','files','.zip',False,False,'/var/media/')
            if filename and confirm('Restore settings?',
                'This replaces preferences, channel organization and recording rules. Account logins are not included. Playback and recordings must be stopped.'):
                self.store.command('restore-settings',filename)
                xbmcgui.Dialog().notification('SofaTV','Checking and restoring settings in the background')

    def diagnostics(self):
        folder=xbmcgui.Dialog().browseSingle(0,'Choose a folder for redacted diagnostics','files','',False,False,'/var/media/')
        if folder:
            self.store.command('diagnostics',str(Path(folder)/('SofaTV-diagnostics-'+time.strftime('%Y%m%d-%H%M')+'.json')))
            xbmcgui.Dialog().notification('SofaTV','Exporting diagnostics with account details removed')

    def remote_setup(self):
        values=self.store.config() or {};result={}
        for key,title in (('server','Provider server address'),('username','Username'),('password','Password')):
            keyboard=xbmc.Keyboard(values.get(key,''),title,key=='password');keyboard.doModal()
            if not keyboard.isConfirmed():return
            result[key]=keyboard.getText()
        selected=choose('Stream format',['MPEG-TS · start here','HLS'])
        if selected<0:return
        result['format']='m3u8' if selected==1 else 'ts'
        try:
            validate_config(result);atomic_json(self.store.directory/'pending-account.json',result);self.store.command('configure');xbmcgui.Dialog().notification('SofaTV','Checking your subscription…')
        except ValueError as exc:error(str(exc))

    @home_action
    def onAction(self,action):
        with self._lifecycle:
            if not self.ready:return
            ident=action.getId()
            if getattr(self,'populating',False):return
            if ident==7:
                pair=getattr(self,'select_pair',None)
                # A native click can change screen/focus before its action7
                # callback arrives. Consume its pair before reading new focus.
                if pair and pair[1]=='click':self.select_pair=None;return
                focus=self.getFocusId()
                if self.view=='home' and focus in (1100,1101,1102,1103):
                    self.activate_click(focus,'action');return
                # Other controls keep their normal native onClick behavior.
                self.select_pair=(focus,'action',False);return
            if ident in (1,2,3,4,10,92):self.select_pair=None
            if ident==3 and self.getFocusId() in (415,416,417,418,421):
                rail=getattr(self,'dashboard_focus',1102)
                if rail not in (1100,1101,1102,1103):rail=1102
                self.setFocusId(rail if self.view=='home' else 100);return
            if ident==4 and self.getFocusId() in (412,401,403,409,404,419,405):
                self.setFocusId(1101 if self.view=='home' else 200);return
            if ident in (10,92):
                if self.store.config() and self.getProperty('sofatv.setup'):self.clearProperty('sofatv.setup');self.clearProperty('sofatv.pair_mode')
                elif self.view!='home':self.shortcut('home');self.setFocusId(412)
                elif xbmc.Player().isPlayingVideo():xbmc.executebuiltin('ActivateWindow(fullscreenvideo)')
                else:self.setFocusId(412)
            elif 58<=ident<=67:
                number=xbmcgui.Dialog().numeric(0,'Channel number',str(ident-58))
                if number:
                    channels=self.experience.channels(limit=100000)
                    channel=next((c for c in channels if str(c['num'])==number.lstrip('0') or c['num']==int(number)),None) if number.isdecimal() else None
                    if channel:self.store.command('play',channel['id'])
                    else:xbmcgui.Dialog().notification('SofaTV','No channel has this number')
            elif ident==117:self.organize()
            elif ident==11:
                channel=self.selected();row=self.selected_row()
                if channel:show_programme(self.store,channel,row.get('programme') if row else None)
            self.update_details()
    def onFocus(self,ident):
        with self._lifecycle:
            if not self.ready:return
            if ident in (1100,1101,1102,1103):self.dashboard_focus=ident
            self.update_details()
            if getattr(self,'_home_request',None) and getattr(self,'returning_home',False):self._complete_home()


class HomeRefresh(xbmc.Monitor):
    def __init__(self,window):
        super().__init__();self.window=window;self.ui_busy=False;self.ui_last_sent=0;self.ui_closed_ns=0
        self.ui_active_controls=None;self.ui_pending_controls=None
    def detach(self):
        self.ui_pending_controls=None;self.ui_active_controls=None;self.window=None
    def onNotification(self,sender,method,data):
        window=self.window
        if window is None:self.ui_pending_controls=None;return False
        with window._lifecycle:
            if getattr(window,'_initializing',False):
                self.ui_pending_controls=None
                if method=='Other.SofaTV.Refresh':window._pending_refresh=True
                return False
            if method=='Other.SofaTV.OpenUI':return self.open_ui(window,data)
            if method!='Other.SofaTV.Refresh':return False
            if window.ready and not getattr(window,'returning_home',False):
                # Rebuilding the focused rail can make Kodi choose its XML default.
                # Preserve only an active Home rail across this background refresh.
                focused_rail=None;generation=window.generation;home_epoch=MODALS.home_epoch;dashboard_focus=window.dashboard_focus
                if (window.view=='home' and not getattr(window,'_home_action_depth',0) and xbmcgui.getCurrentWindowId()==window.window_id
                        and xbmcgui.getCurrentWindowDialogId() in (0,9999)):
                    try:focused_rail=window.getFocusId()
                    except (RuntimeError,SystemError):pass
                    if focused_rail not in (1100,1101,1102,1103):focused_rail=None
                window.populate_groups();window.populate_channels()
                if (focused_rail is not None and window.ready and window.view=='home'
                        and window.generation==generation and MODALS.home_epoch==home_epoch
                        and window.dashboard_focus==dashboard_focus and not getattr(window,'_home_action_depth',0)
                        and not any(getattr(window,key,False) for key in ('_closing','_initializing','returning_home'))
                        and xbmcgui.getCurrentWindowId()==window.window_id
                        and xbmcgui.getCurrentWindowDialogId() in (0,9999)
                        and window.dashboard.get(focused_rail)
                        and xbmc.getCondVisibility('Control.IsVisible('+str(focused_rail)+')')
                        and xbmc.getCondVisibility('Control.IsEnabled('+str(focused_rail)+')')):
                    xbmc.executebuiltin('Control.SetFocus('+str(focused_rail)+')', True)
    def open_ui(self,window,data):
        if not window.ready or getattr(window,'_initializing',False) or not isinstance(data,str) or len(data)>128:return False
        try:payload=json.loads(data)
        except (ValueError,TypeError):return False
        if not isinstance(payload,dict) or set(payload)!={'request'} or not isinstance(payload['request'],str):return False
        request=payload['request']
        if len(request)>96 or not request.isascii():return False
        parts=request.split('|')
        if len(parts)!=3:return False
        command,generation,sent=parts
        if command not in REMOTE_UI_COMMANDS or generation!=window.generation or not generation.isdecimal() or len(generation)>20 or not sent.isdecimal() or len(sent)>20:return False
        sent=int(sent);now=time.monotonic_ns()
        if sent<=self.ui_last_sent or (command!='home' and sent<=self.ui_closed_ns) or sent>now or now-sent>5_000_000_000:return False
        self.ui_last_sent=sent
        if command!='controls':self.ui_pending_controls=None
        if command=='home':return self.return_home(window,sent=sent)
        if getattr(window,'returning_home',False):return False
        # One fresh Controls intent may arrive in Kodi's closing callback drain.
        # All active/foreign modal requests keep the ordinary rejection behavior.
        if self.ui_busy:return command=='controls' and self._retain_closing_controls(window,sent,now)
        if xbmcgui.getCurrentWindowId() not in (window.window_id,12005) or xbmcgui.getCurrentWindowDialogId() not in (0,9999):return False
        self.ui_pending_controls=None
        return self._execute_ui(window,command)
    def _controls_owner_ready(self,window):
        return (self.window is window and window.ready
            and not any(getattr(window,key,False) for key in ('_closing','_initializing','returning_home'))
            and window.home.getProperty('sofatv.running')
            and window.home.getProperty('sofatv.ui.ready')=='true'
            and window.home.getProperty('sofatv.ui.generation')==window.generation
            and window.home.getProperty('sofatv.window')==str(window.window_id))
    def _retain_closing_controls(self,window,sent,now):
        active=self.ui_active_controls
        if (not self._controls_owner_ready(window) or not isinstance(active,tuple) or len(active)!=3
                or active[0]!=window.generation or active[1]!=MODALS.home_epoch or not MODALS.stack):return False
        token,child=MODALS.stack[-1];closed=getattr(child,'native_closed_ns',None)
        if (token not in MODALS.identified or not isinstance(child,PlaybackControls)
                or not getattr(child,'_closing',False) or getattr(child,'ready',False)
                or type(closed) is not int or not active[2]<=closed<sent<=now
                or xbmcgui.getCurrentWindowId()!=12005 or xbmcgui.getCurrentWindowDialogId() not in (0,9999)):return False
        # Scalars only. Distinct later presses coalesce; duplicate envelopes are
        # already rejected by ui_last_sent. Never keep a dialog/control/token.
        self.ui_pending_controls=(window.generation,sent,MODALS.home_epoch)
        return True
    def _take_closing_controls(self,window,closed):
        pending=self.ui_pending_controls;self.ui_pending_controls=None
        if not isinstance(pending,tuple) or len(pending)!=3:return False
        generation,sent,epoch=pending;now=time.monotonic_ns()
        return (self._controls_owner_ready(window) and generation==window.generation and type(sent) is int and type(epoch) is int
            and epoch==MODALS.home_epoch and sent==self.ui_last_sent and closed<sent<=now and now-sent<=5_000_000_000
            and not self.ui_busy and not getattr(window,'_home_action_depth',0) and not getattr(window,'_home_request',None)
            and not MODALS.stack and not MODALS.pending and not MODALS.opening_home and not MODALS.closing
            and xbmcgui.getCurrentWindowId()==12005 and xbmcgui.getCurrentWindowDialogId() in (0,9999))
    def _execute_ui(self,window,command):
        # Iteration keeps successive accepted physical presses at one Python
        # frame. Each previous doModal/registry/finally lifetime is fully gone.
        while True:
            self.ui_busy=True;generation=window.generation;home_epoch=MODALS.home_epoch;opened_ns=time.monotonic_ns();closed_ns=None
            self.ui_active_controls=(generation,home_epoch,opened_ns) if command=='controls' else None
            try:
                action={'controls':show_controls,'guide':show_guide,'recordings':show_library}[command]
                closed_ns=action(window.store)
            except HomeReturn:pass
            except BaseException:
                self.ui_pending_controls=None;window._cancel_home_completion()
                raise
            finally:
                finished_ns=time.monotonic_ns()
                # Preserve the prior scalar-close floor and conservative END
                # floor for Home, retirement, errors or invalid close markers.
                native_boundary=(command=='controls' and type(closed_ns) is int and opened_ns<=closed_ns<=finished_ns
                    and self.window is window and window.ready and window.generation==generation and MODALS.home_epoch==home_epoch
                    and not any(getattr(window,key,False) for key in ('_closing','_initializing','returning_home')))
                self.ui_closed_ns=closed_ns if native_boundary else finished_ns;self.ui_busy=False;self.ui_active_controls=None
                if not native_boundary:self.ui_pending_controls=None
                try:MODALS.complete()
                except BaseException:self.ui_pending_controls=None;raise
            if not native_boundary or not self._take_closing_controls(window,closed_ns):return True
            command='controls'
    def return_home(self,window,allow_defer=True,sent=None):
        current=xbmcgui.getCurrentWindowId();dialog=xbmcgui.getCurrentWindowDialogId()
        foreign_dialog=dialog not in (0,9999) and not MODALS.owns(dialog)
        foreign_window=current not in (window.window_id,12005) and not MODALS.owns(current)
        if foreign_dialog or foreign_window:
            if allow_defer:
                accepted=MODALS.defer_opening_home(window.generation,dialog if foreign_dialog else current,self.resume_opening_home,time.monotonic_ns())
                if accepted:
                    window._home_request=(window.generation,time.monotonic_ns() if sent is None else sent)
                    window.home.clearProperty('sofatv.ui.home_complete')
                return accepted
            return False
        window._home_request=(window.generation,time.monotonic_ns() if sent is None else sent)
        window.home.clearProperty('sofatv.ui.home_complete')
        if getattr(window,'returning_home',False):return True
        window.returning_home=True;window.home.clearProperty('sofatv.ui.ready')
        MODALS.return_home(window.generation,self.finish_home,self.can_finish_home)
        return True
    def resume_opening_home(self,generation):
        window=self.window
        if window is None or not window.ready or window.generation!=generation:return False
        with window._lifecycle:
            if getattr(window,'_initializing',False):return False
            # Ownership is now confirmed, but a different foreground dialog
            # may have appeared. Re-run every guard without another deferral.
            request=getattr(window,'_home_request',None)
            return self.return_home(window,allow_defer=False,sent=request[1] if request else None)
    def can_finish_home(self):
        window=self.window
        return (window is not None and window.ready and not self.ui_busy
            and not getattr(window,'_home_action_depth',0) and not getattr(window,'_initializing',False)
            and not MODALS.opening_home)
    def finish_home(self):
        window=self.window
        if window is None:return
        if not window._home_request_valid():window._cancel_home_completion();return
        current=xbmcgui.getCurrentWindowId();dialog=xbmcgui.getCurrentWindowDialogId()
        if current not in (window.window_id,12005) or dialog not in (0,9999):
            window._cancel_home_completion();return
        window.resume_state=None
        # A customized shortcut never changes the meaning of the Home remote key.
        try:
            if current==window.window_id:
                # Native focus callbacks can reenter while the models rebuild.
                # Their old focus must not publish a receipt before this tail.
                window._enter_home_action()
                try:
                    if hasattr(window,'shortcut'):window.shortcut('home')
                    else:window.dispatch_click(412)
                finally:window._leave_home_action()
                window._complete_home()
            else:
                window.view='home';window.only_favourites=False;window.group=None;window.offset=0;window.search=''
                window._home_native_pending=True
                xbmc.executebuiltin('ActivateWindow('+str(window.window_id)+')')
        except BaseException:
            window._cancel_home_completion()
            raise


def show_television(home):
    """Reload fonts only between custom window lifetimes, then return to Settings."""
    resume_state=None
    while True:
        window=Television('SofaTV.xml',str(ROOT),'Default','1080i',resume_state=resume_state)
        refresh=HomeRefresh(window)
        try:window.doModal()
        finally:
            # doModal can return before the closing onClick callback has unwound.
            # The lock is a barrier for that callback and any in-flight refresh.
            with window._lifecycle:
                window.ready=False;refresh.detach()
                window._home_request=None;window._home_native_pending=False;window._guide_return=None
                MODALS.cancel(getattr(window,'generation',''))
                if home.getProperty('sofatv.ui.generation')==getattr(window,'generation',None):home.clearProperty('sofatv.ui.home_complete')
                home.clearProperty('sofatv.ui.generation');home.clearProperty('sofatv.ui.initializing')
                pending_font=window.pending_font
                resume_state={'settings_position':window.settings_position}
            del refresh
            del window
        if not pending_font:return
        # No custom controls are alive or callable while Kodi replaces its fonts.
        # Keep sofatv.running set: skin Home.xml may rerun this script on reload.
        xbmc.sleep(100)
        changed=rpc('Settings.SetSettingValue',{'setting':'lookandfeel.font','value':pending_font})
        xbmc.sleep(250)
        if changed is not True:
            xbmcgui.Dialog().notification('SofaTV','Text size could not change. Try again from Settings.')


def main(argv=None):
    args=sys.argv if argv is None else argv
    home=xbmcgui.Window(10000);command=args[1] if len(args)>1 else '';store=open_store()
    if command=='controls':show_controls(store);return
    if command=='guide':show_guide(store);return
    if command=='recordings':show_library(store);return
    if home.getProperty('sofatv.running'):
        wid=home.getProperty('sofatv.window')
        if wid.isdigit():xbmc.executebuiltin('ActivateWindow('+wid+')')
        return
    home.setProperty('sofatv.running','true')
    try:show_television(home)
    finally:
        for key in ('sofatv.running','sofatv.window','sofatv.ui.ready','sofatv.ui.generation','sofatv.ui.initializing','sofatv.ui.home_complete'):home.clearProperty(key)
