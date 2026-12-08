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
from resources.lib.ui_models import local_art
from resources.lib.ui_dialogs import choose, confirm
from resources.lib.cloud import Cloud
from resources.lib.status_view import recovery_cards
from resources.lib.ui_screens import show_guide, show_library, show_programme, show_controls, prompt, error, rpc
from resources.lib.shortcuts import UI_COMMANDS,REMOTE_UI_COMMANDS
from resources.lib.ui_window import ControlCache,MODALS,home_action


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
        self.store=open_store();self.experience=Experience(self.store)
        self.group=None;self.only_favourites=False;self.search='';self.offset=0
        self.rows=[];self.groups=[];self.view='home';self.revision='';self.ready=False
        self.home=xbmcgui.Window(10000);self.dashboard={};self.dashboard_focus=1101;self.last_click=None;self.select_pair=None;self.settings_position=(resume_state or {}).get('settings_position',0);self.populating=False

    def onInit(self):
        self.clearControlCache()
        self.ready=True;self.window_id=xbmcgui.getCurrentWindowId();self.home.setProperty('sofatv.window',str(self.window_id))
        self.home.setProperty('sofatv.ui.generation',getattr(self,'generation',''))
        self.apply_preferences();self.populate_groups();self.populate_channels()
        self.setFocusId(405 if self.resume_state else self.home_focus())
        if not getattr(self,'returning_home',False):self.home.setProperty('sofatv.ui.ready','true')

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
        control=self.getControl(200);control.reset();control.addItems([xbmcgui.ListItem(label=g['name']) for g in self.groups])
        control.selectItem(next((i for i,g in enumerate(self.groups) if g['id']==self.group),0))

    def dashboard_item(self,row):
        kind=row.get('kind','channel')
        if kind in ('recording','timer'):
            title=row['title'];subtitle=row.get('channel_name','')
            if kind=='timer':subtitle=time.strftime('%a %H:%M',time.localtime(row['event_start']))+' · '+subtitle
            else:subtitle='Resume · '+subtitle
            number='PLAY' if kind=='recording' else 'REC'
        elif kind=='empty':title=row['name'];subtitle=row['subtitle'];number='+'
        else:
            programme=self.store.programmes(row.get('epg_id',''),limit=1)
            title=row['name'];subtitle=(('Next: ' if programme[0]['start']>time.time() else '')+programme[0]['title']) if programme else 'Live television · no guide supplied'
            number=str(row['num']).zfill(2)
        item=xbmcgui.ListItem(label=title,label2=subtitle)
        item.setProperty('number',number)
        if local_art(row.get('icon')):item.setArt({'icon':row['icon'],'thumb':row['icon']})
        return item

    def populate_dashboard(self):
        library=Library(self.store,Timers(self.store))
        continuing=[dict(r,kind='recording') for r in library.items('continue',limit=20)]
        favourites=self.experience.channels(favourite=True,limit=24)
        preferred=favourites or self.experience.recent(limit=24)
        live=self.experience.channels(limit=24)
        upcoming=[dict(r,kind='timer') for r in library.items('upcoming',limit=20)]
        self.getControl(1201).setLabel('Favourite channels' if favourites else 'Recently watched')
        values={1100:continuing,1101:[dict(r,kind='channel') for r in preferred],1102:[dict(r,kind='channel') for r in live],1103:upcoming}
        empty={1100:('Nothing to resume yet','Your recordings will appear here.','library'),
               1101:('Choose your favourites','Watch a channel, then add it to favourites.','live'),
               1102:('Your channels are on the way','Refresh channels or check your provider.','refresh'),
               1103:('Plan your next watch','Choose a programme in Guide to record.','guide')}
        previous=self.dashboard;self.dashboard={}
        for ident,rows in values.items():
            if not rows:
                title,subtitle,action=empty[ident];rows=[{'id':'empty-'+str(ident),'kind':'empty','name':title,'subtitle':subtitle,'action':action}]
            self.dashboard[ident]=rows;control=self.getControl(ident);position=control.getSelectedPosition()
            old=previous.get(ident,[]);selected=old[position]['id'] if 0<=position<len(old) else None
            position=next((i for i,row in enumerate(rows) if row['id']==selected),max(0,min(position,len(rows)-1)))
            control.reset();control.addItems([self.dashboard_item(row) for row in rows]);control.selectItem(position)
        self.getControl(1250).setLabel('Welcome home')
        self.getControl(1251).setLabel('Your channels and recordings, together.')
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
            result=self.experience.search(self.search,limit=120) if self.search else {'channels':[],'programmes':[],'recordings':[]}
            self.rows=[dict(c,kind='channel') for c in result['channels']]
            for p in result['programmes']:
                channel=self.store.channel(p.get('channel_id',''))
                if channel:
                    channel['name']=p.get('channel_name',channel['name']);channel['epg_id']=p.get('channel',channel.get('epg_id',''))
                    self.rows.append(dict(channel,kind='programme',programme=p))
            self.rows.extend(dict(r,kind='recording') for r in result['recordings'])
            title='Search: '+self.search if self.search else 'Search';subtitle='Channels, programmes and recordings'
        else:
            channels=self.experience.channels(self.group,self.only_favourites,self.search,self.offset,251)
            self.has_more=len(channels)>250;self.rows=[dict(c,kind='channel') for c in channels[:250]]
            title='Favourites' if self.only_favourites else 'Live TV';subtitle='%s channels · Your list, your way.'%self.store.count()
        items=[]
        for row in self.rows:
            kind=row.get('kind','channel')
            if kind=='recording':
                label=row['title'];sub='Continue recording · '+row.get('channel_name','');number='PLAY';star=''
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
        control=self.getControl(100);control.reset();control.addItems(items)
        if old:control.selectItem(next((i for i,r in enumerate(self.rows) if r['id']==old['id'] and r.get('kind')==old.get('kind')),0))
        self.getControl(301).setLabel(title);self.getControl(302).setLabel(subtitle)
        self.getControl(309).setText('Search for a team, programme or channel.' if self.view=='search' and not self.search else
            'No recent channels yet.[CR]Choose All channels on the left, or open Live TV.' if self.view=='home' and self.group in (None,'recent') and configured and not items else
            'Nothing here yet.[CR]Watch a channel, add a favourite, or schedule a recording from Guide.' if configured and not items else
            'Your channels will appear after setup.' if not items else '')
        self.store.set_meta('zap_context',json.dumps({'category':self.group if self.view=='live' else None,'favourite':self.only_favourites,'search':self.search if self.view=='live' else ''}))
        self.update_details()
        if was_setup and configured:self.setFocusId(100 if self.rows else 405)

    def selected_row(self):
        if not self.ready:return None
        if self.view=='home':
            rows=self.dashboard.get(self.dashboard_focus,[]);pos=self.getControl(self.dashboard_focus).getSelectedPosition()
            return rows[pos] if 0<=pos<len(rows) else None
        if not self.rows:return None
        pos=self.getControl(100).getSelectedPosition()
        return self.rows[pos] if 0<=pos<len(self.rows) else None

    def selected(self):
        row=self.selected_row()
        return row if row and row.get('kind') not in ('recording','timer','empty') else None

    def update_details(self):
        if not self.ready:return
        row=self.selected_row()
        kind=row.get('kind','channel') if row else ''
        for ident in (417,418):self.getControl(ident).setEnabled(bool(row and kind in ('channel','programme')))
        self.getControl(416).setEnabled(bool(row and kind!='empty'))
        self.getControl(415).setLabel('Resume' if kind=='recording' else 'Open' if kind in ('timer','empty') else 'Watch')
        if self.view=='home':
            title=(row.get('title') or row.get('name','')) if row else 'Choose something to watch'
            self.getControl(1204).setLabel(title)
            return
        if not row:self.getControl(303).setLabel('Your next watch');self.getControl(304).setText('Choose something to watch, or browse the Guide.');return
        if row.get('kind')=='recording':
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
                if action=='guide':show_guide(self.store)
                elif action=='library':show_library(self.store,owner=self)
                elif action=='refresh':self.store.command('refresh');xbmcgui.Dialog().notification('SofaTV','Refreshing channels in the background')
                else:self.view='live';self.group=None;self.populate_groups();self.populate_channels();self.setFocusId(200)
            elif row.get('kind')=='timer':show_library(self.store,owner=self,view='upcoming')
            elif row.get('kind')=='recording':self.store.command('play-cloud' if row.get('cloud_verified') and not row.get('available',True) else 'play-recording',json.dumps({'id':row['id'],'resume':True}))
            elif row.get('kind')=='programme':show_programme(self.store,row,row['programme'])
            else:self.store.command('play',row['id'])
        elif self.view=='live':
            pos=self.getControl(100).getSelectedPosition()-len(self.rows)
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
        if ident==200:
            pos=self.getControl(200).getSelectedPosition()
            if not 0<=pos<len(self.groups):return
            chosen=self.groups[pos]['id']
            self.only_favourites=chosen=='__favourites';self.group=None if self.only_favourites else chosen
            self.offset=0;self.search='';self.populate_channels();self.setFocusId(100 if self.rows else 200)
        elif ident in (100,415,1100,1101,1102,1103):
            if 1100<=ident<=1103:self.dashboard_focus=ident
            self.activate()
        elif ident in (412,401,402):
            self.view='home' if ident==412 else 'live';self.only_favourites=ident==402;self.group=None;self.offset=0;self.search='';self.populate_groups();self.populate_channels();self.setFocusId(self.home_focus() if self.view=='home' else 200)
        elif ident==403:show_guide(self.store,self.selected()['id'] if self.selected() else None)
        elif ident==404:
            query=prompt(self.search,'Search channels, programmes and recordings')
            if query is not None:self.search=query;self.view='search';self.populate_channels();self.setFocusId(100 if self.rows else 404)
        elif ident==409:show_library(self.store,self.selected(),owner=self)
        elif ident==410:show_updates(self,Updates(os.environ.get('SOFATV_HELPER_ROOT','/storage/.config/sofatv')))
        elif ident==405:self.settings()
        elif ident==406:self.store.command('pair');self.setProperty('sofatv.setup','true')
        elif ident==407:self.clearProperty('sofatv.setup');self.setFocusId(405)
        elif ident==408:self.remote_setup()
        elif ident==411:self.network_setup()
        elif ident==420:self.setup_checklist()
        elif ident==421:self.status_recovery()
        elif ident==416:
            row=self.selected_row();channel=self.selected()
            if row and row.get('kind') in ('recording','timer'):show_library(self.store,owner=self,view='upcoming' if row.get('kind')=='timer' else 'recorded')
            elif channel:show_programme(self.store,channel,row.get('programme') if row else None)
        elif ident==417:self.favourite()
        elif ident==418:self.organize()
        if self.ready:self.update_details()

    def favourite(self):
        channel=self.selected()
        if channel:self.store.toggle_favourite(channel['id']);self.populate_channels()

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
                 'Hidden channels and groups','Settings PIN','Software updates','Backup and recovery','Diagnostics',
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
            'Protect Settings with a local PIN. It is not a per-channel parental lock.',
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
        elif selected==1:self.store.command('pair');self.setProperty('sofatv.setup','true');self.setFocusId(407)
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
            if ident==4 and self.getFocusId() in (412,401,403,409,404,405):
                self.setFocusId(1101 if self.view=='home' else 200);return
            if ident in (10,92):
                if self.store.config() and self.getProperty('sofatv.setup'):self.clearProperty('sofatv.setup')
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


class HomeRefresh(xbmc.Monitor):
    def __init__(self,window):
        super().__init__();self.window=window;self.ui_busy=False;self.ui_last_sent=0;self.ui_closed_ns=0
    def onNotification(self,sender,method,data):
        window=self.window
        if window is None:return False
        with window._lifecycle:
            if method=='Other.SofaTV.OpenUI':return self.open_ui(window,data)
            if method!='Other.SofaTV.Refresh':return False
            if window.ready and not getattr(window,'returning_home',False):window.populate_groups();window.populate_channels()
    def open_ui(self,window,data):
        if not window.ready or not isinstance(data,str) or len(data)>128:return False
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
        if sent<=max(self.ui_last_sent,self.ui_closed_ns) or sent>now or now-sent>5_000_000_000:return False
        self.ui_last_sent=sent
        if command=='home':return self.return_home(window)
        if getattr(window,'returning_home',False):return False
        # doModal pumps pending callbacks, so a second request must never nest.
        if self.ui_busy or xbmcgui.getCurrentWindowId() not in (window.window_id,12005) or xbmcgui.getCurrentWindowDialogId() not in (0,9999):return False
        self.ui_busy=True
        try:
            action={'controls':show_controls,'guide':show_guide,'recordings':show_library}[command]
            action(window.store)
            return True
        finally:
            self.ui_closed_ns=time.monotonic_ns();self.ui_busy=False
            MODALS.complete()
    def return_home(self,window):
        current=xbmcgui.getCurrentWindowId();dialog=xbmcgui.getCurrentWindowDialogId()
        if dialog not in (0,9999) and not MODALS.owns(dialog):return False
        if current not in (window.window_id,12005) and not MODALS.owns(current):return False
        if getattr(window,'returning_home',False):return True
        window.returning_home=True;window.home.clearProperty('sofatv.ui.ready')
        MODALS.return_home(window.generation,self.finish_home,self.can_finish_home)
        return True
    def can_finish_home(self):
        return self.window is not None and self.window.ready and not self.ui_busy
    def finish_home(self):
        window=self.window
        if window is None or not window.ready:return
        window.returning_home=False
        window.resume_state=None
        window.dispatch_click(412)
        xbmc.executebuiltin('ActivateWindow('+str(window.window_id)+')')
        window.home.setProperty('sofatv.ui.ready','true')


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
                window.ready=False;refresh.window=None
                MODALS.cancel(getattr(window,'generation',''))
                home.clearProperty('sofatv.ui.generation')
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
        for key in ('sofatv.running','sofatv.window','sofatv.ui.ready','sofatv.ui.generation'):home.clearProperty(key)
