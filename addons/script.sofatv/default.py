"""The remote-first SofaTV interface. All provider I/O belongs to service.py."""
import json
import os
import sys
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
from resources.lib.ui_screens import show_guide, show_library, show_programme, show_controls, prompt, error, rpc


def open_store():
    return Store(xbmcvfs.translatePath('special://profile/addon_data/script.sofatv'))


def label_time(timestamp):return time.strftime('%H:%M',time.localtime(timestamp))


class Television(xbmcgui.WindowXML):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.store=open_store();self.experience=Experience(self.store)
        self.group=None;self.only_favourites=False;self.search='';self.offset=0
        self.rows=[];self.groups=[];self.view='home';self.revision='';self.ready=False
        self.home=xbmcgui.Window(10000)

    def onInit(self):
        self.ready=True;self.home.setProperty('sofatv.window',str(xbmcgui.getCurrentWindowId()))
        if self.view=='home' and not self.experience.recent(limit=1):self.group='live'
        self.apply_preferences();self.populate_groups();self.populate_channels()
        network_ready=bool(xbmc.getIPAddress() and xbmc.getIPAddress() not in ('0.0.0.0','127.0.0.1'))
        self.setFocusId(200 if self.store.count() else (405 if self.store.config() else (406 if network_ready else 411)))
        self.home.setProperty('sofatv.ui.ready','true')

    def apply_preferences(self):
        prefs=self.experience.prefs()
        self.home.setProperty('sofatv.high_contrast','true' if prefs.get('high_contrast') else '')

    def populate_groups(self):
        if self.view=='home':
            self.groups=[{'id':'recent','name':'Recently watched'},{'id':'continue','name':'Continue Watching'},
                         {'id':'favourites','name':'Favourites'},{'id':'live','name':'All channels'},
                         {'id':'recordings','name':'Recordings'},{'id':'guide','name':'Programme guide'}]
        else:
            self.groups=[{'id':None,'name':'All channels'},{'id':'__favourites','name':'Favourites'}]+self.experience.categories()
        control=self.getControl(200);control.reset();control.addItems([xbmcgui.ListItem(label=g['name']) for g in self.groups])
        control.selectItem(next((i for i,g in enumerate(self.groups) if g['id']==self.group),0))

    def home_rows(self):
        if self.group=='continue':
            rows=Library(self.store,Timers(self.store)).items('recorded',limit=50)
            return [dict(r,kind='recording') for r in rows if r.get('position',0)>0 and not r.get('watched')][:50]
        if self.group=='favourites':return [dict(c,kind='channel') for c in self.experience.channels(favourite=True,limit=250)]
        if self.group=='live':return [dict(c,kind='channel') for c in self.experience.channels(limit=250)]
        return [dict(c,kind='channel') for c in self.experience.recent(limit=30)]

    def populate_channels(self):
        old=self.selected_row();was_setup=bool(self.getProperty('sofatv.setup'))
        self.revision=self.store.meta('revision');configured=bool(self.store.config())
        self.setProperty('sofatv.section',self.view)
        self.setProperty('sofatv.setup','' if configured else 'true')
        self.has_more=False
        if self.view=='home':
            self.rows=self.home_rows();title={'continue':'Continue Watching','favourites':'Your favourites','live':'All channels','recent':'Recently watched'}.get(self.group,'Welcome home')
            subtitle='Pick up where you left off.'
        elif self.view=='search':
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
                label=row['title'];sub='Continue recording · '+row.get('channel_name','');number='▶';star=''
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
        if not self.ready or not self.rows:return None
        pos=self.getControl(100).getSelectedPosition()
        return self.rows[pos] if 0<=pos<len(self.rows) else None

    def selected(self):
        row=self.selected_row()
        return row if row and row.get('kind')!='recording' else None

    def update_details(self):
        if not self.ready:return
        row=self.selected_row()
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
            if row.get('kind')=='recording':self.store.command('play-cloud' if row.get('cloud_verified') and not row.get('available',True) else 'play-recording',json.dumps({'id':row['id'],'resume':True}))
            elif row.get('kind')=='programme':show_programme(self.store,row,row['programme'])
            else:self.store.command('play',row['id'])
        elif self.view=='live':
            pos=self.getControl(100).getSelectedPosition()-len(self.rows)
            self.offset=max(0,self.offset-250) if self.offset and pos==0 else self.offset+250;self.populate_channels()

    def onClick(self,ident):
        try:self.dispatch_click(ident)
        except (ValueError,OSError,RecordingError) as exc:
            error(str(exc) if isinstance(exc,RecordingError) else 'The action could not finish. Check the selected setting or drive.')

    def dispatch_click(self,ident):
        if ident==200:
            pos=self.getControl(200).getSelectedPosition()
            if not 0<=pos<len(self.groups):return
            chosen=self.groups[pos]['id']
            if self.view=='home' and chosen in ('recordings','guide'):
                if chosen=='guide':show_guide(self.store)
                else:show_library(self.store,self.selected(),owner=self)
                return
            if self.view=='home' and chosen=='live':self.view='live';self.group=None;self.populate_groups()
            elif self.view=='home':self.group=chosen
            else:self.only_favourites=chosen=='__favourites';self.group=None if self.only_favourites else chosen
            self.offset=0;self.search='';self.populate_channels();self.setFocusId(100 if self.rows else 200)
        elif ident in (100,415):self.activate()
        elif ident in (412,401,402):
            self.view='home' if ident==412 else 'live';self.only_favourites=ident==402;self.group=None;self.offset=0;self.search='';self.populate_groups();self.populate_channels();self.setFocusId(200)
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
        elif ident==416:
            row=self.selected_row();channel=self.selected()
            if row and row.get('kind')=='recording':show_library(self.store,owner=self)
            elif channel:show_programme(self.store,channel,row.get('programme') if row else None)
        elif ident==417:self.favourite()
        elif ident==418:self.organize()
        self.update_details()

    def favourite(self):
        channel=self.selected()
        if channel:self.store.toggle_favourite(channel['id']);self.populate_channels()

    def organize(self):
        channel=self.selected()
        if not channel:return
        choice=xbmcgui.Dialog().select(channel['name'],['Rename channel','Change channel number','Hide channel','Guide mapping','Recording options','Hide this channel group'])
        try:
            if choice==0:
                name=prompt(channel['name'],'Channel name')
                if name:self.experience.set_channel(channel['id'],name=clean_text(name,100))
            elif choice==1:
                number=prompt(channel['num'],'Channel number')
                if number is not None:self.experience.set_channel(channel['id'],number=int(number))
            elif choice==2 and xbmcgui.Dialog().yesno('Hide channel?',channel['name']+'[CR]Restore hidden channels from Settings.'):
                self.experience.set_channel(channel['id'],hidden=True)
            elif choice==3:
                value=prompt(channel.get('epg_id',''),'Guide channel ID · match your XMLTV source')
                if value is not None:self.experience.set_channel(channel['id'],epg_id=value)
            elif choice==4:show_programme(self.store,channel)
            elif choice==5 and channel.get('category') and xbmcgui.Dialog().yesno('Hide channel group?',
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
                 'Advanced display, audio and remote settings','Reboot box','Shut down box']
        selected=xbmcgui.Dialog().select('SofaTV settings',choices)
        if selected==0:self.network_setup()
        elif selected==1:self.store.command('pair');self.setProperty('sofatv.setup','true');self.setFocusId(407)
        elif selected==2:self.remote_setup()
        elif selected==3:self.store.command('refresh');xbmcgui.Dialog().notification('SofaTV','Refreshing in the background')
        elif selected==4:recording_settings(self.store)
        elif selected==5:show_cloud(self)
        elif selected==6:self.picture_settings()
        elif selected==7:self.accessibility()
        elif selected==8:
            kind=xbmcgui.Dialog().select('Restore hidden content',['Channels','Channel groups'])
            if kind==0:
                rows=[c for c in self.experience.channels(limit=100000,include_hidden=True) if c.get('hidden')]
                choice=xbmcgui.Dialog().select('Restore hidden channel',[c['name'] for c in rows])
                if 0<=choice<len(rows):self.experience.set_channel(rows[choice]['id'],hidden=False)
                elif not rows:error('No hidden channels.')
            elif kind==1:
                visible={g['id'] for g in self.experience.categories()};rows=[g for g in self.store.categories() if g['id'] not in visible]
                choice=xbmcgui.Dialog().select('Restore hidden group',[g['name'] for g in rows])
                if 0<=choice<len(rows):self.experience.set_group(rows[choice]['id'],False)
                elif not rows:error('No hidden channel groups.')
            self.populate_groups();self.populate_channels()
        elif selected==9:
            pin=prompt('','New settings PIN · leave blank to remove',True)
            if pin is not None:
                confirm=prompt('','Repeat the PIN',True)
                if confirm==pin:
                    try:self.experience.set_pin(pin);xbmcgui.Dialog().notification('SofaTV','Settings PIN updated')
                    except ValueError:error('Use a PIN with 4–8 digits.')
                else:error('The PINs did not match.')
        elif selected==10:show_updates(self,Updates(os.environ.get('SOFATV_HELPER_ROOT','/storage/.config/sofatv')))
        elif selected==11:self.backup_settings()
        elif selected==12:self.diagnostics()
        elif selected==13:xbmc.executebuiltin('ActivateWindow(settings)')
        elif selected in (14,15) and xbmcgui.Dialog().yesno('SofaTV','Restart the box?' if selected==14 else 'Shut down? Reconnect power to turn it on again.'):
            if Timers(self.store).busy(within=600):error('A recording is active or due within ten minutes. Cancel it before shutting down.')
            else:xbmc.executebuiltin('Reboot' if selected==14 else 'Powerdown')

    def picture_settings(self):
        prefs=self.experience.prefs();selected=xbmcgui.Dialog().select('Picture and playback',[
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
            minutes=xbmcgui.Dialog().select('Maximum live buffer duration',['15 minutes','30 minutes','60 minutes','120 minutes'],preselect=1)
            if minutes<0:return
            size=xbmcgui.Dialog().select('Maximum live buffer storage',['512 MiB','1 GiB','2 GiB','4 GiB'],preselect=2)
            if size>=0:self.experience.set_prefs(timeshift_minutes=(15,30,60,120)[minutes],timeshift_megabytes=(512,1024,2048,4096)[size]);xbmcgui.Dialog().notification('SofaTV','Buffer settings apply on the next channel tune')
        elif selected==4:
            if xbmc.Player().isPlayingVideo():show_controls(self.store)
            else:error('Start playback to choose tracks and picture shape.')

    def accessibility(self):
        prefs=self.experience.prefs();selected=xbmcgui.Dialog().select('Accessibility and startup',[
            'Larger text: '+('On' if prefs.get('large_text') else 'Off'),
            'High contrast focus: '+('On' if prefs.get('high_contrast') else 'Off'),
            'Start on last channel: '+('On' if prefs.get('startup_last') else 'Off')])
        if selected==0:
            enabled=not prefs.get('large_text');self.experience.set_prefs(large_text=enabled)
            rpc('Settings.SetSettingValue',{'setting':'lookandfeel.font','value':'SofaLarge' if enabled else 'Default'})
        elif selected==1:self.experience.set_prefs(high_contrast=not prefs.get('high_contrast'));self.apply_preferences()
        elif selected==2:self.experience.set_prefs(startup_last=not prefs.get('startup_last'))

    def backup_settings(self):
        selected=xbmcgui.Dialog().select('Backup and recovery',['Save settings backup · logins excluded','Restore settings backup'])
        if selected==0:
            folder=xbmcgui.Dialog().browseSingle(0,'Choose a backup folder','files','',False,False,'/var/media/')
            if folder:
                self.store.command('backup-settings',str(Path(folder)/('SofaTV-settings-'+time.strftime('%Y%m%d-%H%M')+'.zip')))
                xbmcgui.Dialog().notification('SofaTV','Saving settings in the background. Account logins are excluded.')
        elif selected==1:
            filename=xbmcgui.Dialog().browseSingle(1,'Choose SofaTV settings backup','files','.zip',False,False,'/var/media/')
            if filename and xbmcgui.Dialog().yesno('Restore settings?',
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
        result['format']='m3u8' if xbmcgui.Dialog().select('Stream format',['MPEG-TS · start here','HLS'])==1 else 'ts'
        try:
            validate_config(result);atomic_json(self.store.directory/'pending-account.json',result);self.store.command('configure');xbmcgui.Dialog().notification('SofaTV','Checking your subscription…')
        except ValueError as exc:error(str(exc))

    def onAction(self,action):
        ident=action.getId()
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
    def onFocus(self,ident):self.update_details()


def main():
    home=xbmcgui.Window(10000);command=sys.argv[1] if len(sys.argv)>1 else '';store=open_store()
    if command in ('next','previous'):
        try:context=json.loads(store.meta('zap_context','{}'))
        except ValueError:context={}
        channels=Experience(store).channels(context.get('category'),context.get('favourite',False),context.get('search',''),limit=100000)
        if channels:
            current=store.meta('last_channel');pos=next((i for i,c in enumerate(channels) if c['id']==current),-1)
            store.command('play',channels[(pos+(1 if command=='next' else -1))%len(channels)]['id'])
        return
    if command in ('rewind','forward'):
        store.command('timeshift-seek','-10' if command=='rewind' else '10');return
    if command=='pause':store.command('timeshift-pause');return
    if command=='live':store.command('go-live');return
    if command=='record':
        channel=home.getProperty('sofatv.current-channel')
        if channel:store.command('record-now',channel)
        else:error('Record Now is available while watching live TV. Choose a channel in Guide to schedule another recording.')
        return
    if command=='stop':store.command('stop');return
    if command=='controls':show_controls(store);return
    if command=='guide':show_guide(store);return
    if command=='recordings':show_library(store);return
    if home.getProperty('sofatv.running'):
        wid=home.getProperty('sofatv.window')
        if wid.isdigit():xbmc.executebuiltin('ActivateWindow('+wid+')')
        return
    home.setProperty('sofatv.running','true');window=None
    try:
        window=Television('SofaTV.xml',str(ROOT),'Default','1080i')
        class Refresh(xbmc.Monitor):
            def onNotification(self,sender,method,data):
                if method=='Other.SofaTV.Refresh' and window.ready:window.populate_groups();window.populate_channels()
        refresh=Refresh();window.doModal()
    finally:
        for key in ('sofatv.running','sofatv.window','sofatv.ui.ready'):home.clearProperty(key)
        if window:del window

if __name__=='__main__':main()
