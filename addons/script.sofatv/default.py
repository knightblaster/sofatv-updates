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
from resources.lib.core import Store, clean_text, XtreamClient, ProviderError, validate_config, atomic_json
from resources.lib.recording_ui import show_recordings, show_updates, schedule
from resources.lib.recording import Timers
from resources.lib.ota import Updates
from resources.lib.network import open_network_settings


def open_store():
    return Store(xbmcvfs.translatePath('special://profile/addon_data/script.sofatv'))


def label_time(timestamp):
    return time.strftime('%H:%M',time.localtime(timestamp))


class Television(xbmcgui.WindowXML):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.store=open_store()
        self.group=None
        self.only_favourites=False
        self.search=''
        self.offset=0
        self.rows=[]
        self.groups=[]
        self.view='live'
        self.revision=''
        self.home=xbmcgui.Window(10000)
        self.ready=False

    def onInit(self):
        self.ready=True
        self.home.setProperty('sofatv.window',str(xbmcgui.getCurrentWindowId()))
        self.setProperty('sofatv.setup','true' if not self.store.config() else '')
        self.populate_groups()
        self.populate_channels()
        network_ready=bool(xbmc.getIPAddress() and xbmc.getIPAddress() not in ('0.0.0.0','127.0.0.1'))
        self.setFocusId(200 if self.store.count() else (405 if self.store.config() else (406 if network_ready else 411)))
        self.home.setProperty('sofatv.ui.ready','true')

    def populate_groups(self):
        self.groups=[{'id':None,'name':'All channels'}]+self.store.categories()
        control=self.getControl(200)
        control.reset()
        items=[]
        for group in self.groups:
            item=xbmcgui.ListItem(label=group['name'])
            items.append(item)
        control.addItems(items)
        control.selectItem(next((i for i,g in enumerate(self.groups) if g['id']==self.group),0))

    def populate_channels(self):
        old=self.selected() if self.rows else None
        was_setup=bool(self.getProperty('sofatv.setup'))
        self.revision=self.store.meta('revision')
        if not self.store.config():
            self.setProperty('sofatv.setup','true')
        else:
            self.clearProperty('sofatv.setup')
        self.rows=self.store.channels(self.group,self.only_favourites,self.search,self.offset,251)
        more=len(self.rows)>250
        self.rows=self.rows[:250]
        items=[]
        for channel in self.rows:
            programme=self.store.programmes(channel['epg_id'],limit=1)
            subtitle=programme[0]['title'] if programme else 'Live television'
            if programme and programme[0]['start']>time.time():
                subtitle='Next: '+subtitle
            item=xbmcgui.ListItem(label=channel['name'],label2=subtitle)
            item.setProperty('number',str(channel['num']).zfill(2))
            item.setProperty('star','★' if channel['favourite'] else '')
            items.append(item)
        if self.offset:
            items.append(xbmcgui.ListItem(label='← Previous channels'))
        if more:
            items.append(xbmcgui.ListItem(label='More channels →'))
        self.has_more=more
        control=self.getControl(100)
        control.reset();control.addItems(items)
        if old:
            control.selectItem(next((i for i,c in enumerate(self.rows) if c['id']==old['id']),0))
        title='Favourites' if self.only_favourites else ('Search: '+self.search if self.search else 'Live TV')
        self.getControl(301).setLabel(title)
        self.getControl(302).setLabel('%s channels · %s'%(self.store.count(), 'Programme guide' if self.view=='guide' else 'Pick something good.'))
        if not items:
            message=('No favourites yet. Choose a channel and press the menu button to add it.' if self.only_favourites
                     else 'No matching channels.' if self.search
                     else 'Your channels will appear here after setup.' if not self.store.config()
                     else self.store.meta('status','Loading channels…'))
            self.getControl(309).setText(message)
        else:
            self.getControl(309).setText('')
        self.store.set_meta('zap_context',json.dumps({'category':self.group,'favourite':self.only_favourites,'search':self.search}))
        self.update_details()
        if was_setup and self.store.config():
            self.setFocusId(100 if self.rows else 405)

    def selected(self):
        pos=self.getControl(100).getSelectedPosition()
        return self.rows[pos] if 0<=pos<len(self.rows) else None

    def update_details(self):
        if not self.ready:
            return
        channel=self.selected()
        if not channel:
            self.getControl(303).setLabel('Your next watch')
            self.getControl(304).setText('Select a channel to see what’s on.')
            return
        self.getControl(303).setLabel(channel['name'])
        programmes=self.store.programmes(channel['epg_id'])
        now=time.time()
        if programmes:
            parts=[]
            for i,p in enumerate(programmes if self.view=='guide' else programmes[:2]):
                when='ON NOW' if p['start']<=now else label_time(p['start'])
                parts.append('[COLOR FFD6EF91]%s[/COLOR]  %s'%(when,p['title']))
                if i==0 and p['description']:
                    parts.append(p['description'])
                parts.append('')
            self.getControl(304).setText('[CR]'.join(parts))
        else:
            self.getControl(304).setText('Live television[CR][CR]'+self.store.meta('guide_status','Programme information will appear when the provider guide is available.'))

    def onClick(self,control_id):
        if control_id==200:
            pos=self.getControl(200).getSelectedPosition()
            if 0<=pos<len(self.groups):
                self.group=self.groups[pos]['id'];self.offset=0;self.search='';self.only_favourites=False
                self.populate_channels();self.setFocusId(100)
        elif control_id==100:
            channel=self.selected()
            if channel:
                if self.view=='guide':
                    schedule(self,guide=True)
                else:
                    self.store.command('play',channel['id'])
            else:
                pos=self.getControl(100).getSelectedPosition()-len(self.rows)
                if self.offset and pos==0:
                    self.offset=max(0,self.offset-250)
                else:
                    self.offset+=250
                self.populate_channels()
        elif control_id in (401,402,403):
            self.only_favourites=control_id==402
            self.view='guide' if control_id==403 else 'live'
            self.group=None;self.offset=0;self.search=''
            self.populate_channels();self.setFocusId(100 if self.rows else 200)
        elif control_id==404:
            keyboard=xbmc.Keyboard(self.search,'Find a channel')
            keyboard.doModal()
            if keyboard.isConfirmed():
                self.search=keyboard.getText();self.group=None;self.only_favourites=False;self.offset=0
                self.populate_channels();self.setFocusId(100)
        elif control_id==409:
            show_recordings(self)
        elif control_id==410:
            show_updates(self,Updates(os.environ.get('SOFATV_HELPER_ROOT','/storage/.config/sofatv')))
        elif control_id==405:
            self.settings()
        elif control_id==406:
            self.store.command('pair')
            self.setProperty('sofatv.setup','true')
        elif control_id==407:
            self.clearProperty('sofatv.setup')
            self.setFocusId(405)
        elif control_id==408:
            self.remote_setup()
        elif control_id==411:
            self.network_setup()

    def network_setup(self):
        open_network_settings(xbmcgui.Dialog(),xbmc.executebuiltin,
                              recording_busy=Timers(self.store).busy(within=600))

    def settings(self):
        choices=['Set up / change account with phone','Enter account with remote','Refresh channels and guide',
                 'Picture: faster HD or 4K output','Display, audio and remote settings','Wi-Fi / Ethernet setup','Reboot box','Shut down box']
        selected=xbmcgui.Dialog().select('SofaTV settings',choices)
        if selected==0:
            self.store.command('pair');self.setProperty('sofatv.setup','true')
            self.setFocusId(407)
        elif selected==1:
            self.remote_setup()
        elif selected==2:
            self.store.command('refresh')
            xbmcgui.Dialog().notification('SofaTV','Updating in the background. Your channels stay available.')
        elif selected==3:
            mode=xbmcgui.Dialog().select('Choose picture output',['Fast HD · fixed 1080p60, quicker channel changes','4K · use the TV’s preferred resolution'])
            if mode in (0,1):
                value='0192001080060.00000pstd' if mode==0 else 'DESKTOP'
                result=json.loads(xbmc.executeJSONRPC(json.dumps({'jsonrpc':'2.0','id':1,'method':'Settings.SetSettingValue','params':{'setting':'videoscreen.screenmode','value':value}})))
                if result.get('result') is not True:
                    xbmcgui.Dialog().ok('Picture output','This mode could not be selected automatically. Please use Display settings.')
        elif selected==4:
            xbmc.executebuiltin('ActivateWindow(settings)')
        elif selected==5:
            self.network_setup()
        elif selected in (6,7) and xbmcgui.Dialog().yesno('SofaTV','Restart the box?' if selected==6 else 'Shut down? Disconnect and reconnect power to turn it on again.'):
            if Timers(self.store).busy(within=600):
                xbmcgui.Dialog().ok('Recording is due','A recording is active or due within ten minutes. Cancel it in Recordings before shutting down.')
            else:
                xbmc.executebuiltin('Reboot' if selected==6 else 'Powerdown')

    def remote_setup(self):
        values=self.store.config() or {}
        result={}
        for key,title in (('server','Provider server address'),('username','Username'),('password','Password')):
            keyboard=xbmc.Keyboard(values.get(key,''),title,key=='password')
            keyboard.doModal()
            if not keyboard.isConfirmed():
                return
            result[key]=keyboard.getText()
        result['format']='m3u8' if xbmcgui.Dialog().select('Stream format',['MPEG-TS (start here)','HLS'])==1 else 'ts'
        # Authentication runs in the service worker after saving: the GUI never blocks on a provider request.
        try:
            validate_config(result)
            atomic_json(self.store.directory/'pending-account.json',result)
            self.store.command('configure')
            xbmcgui.Dialog().notification('SofaTV','Checking your subscription…')
        except ValueError as exc:
            xbmcgui.Dialog().ok('Check your details',str(exc))

    def onAction(self,action):
        ident=action.getId()
        if ident in (10,92):
            if self.store.config() and self.getProperty('sofatv.setup'):
                self.clearProperty('sofatv.setup')
            elif xbmc.Player().isPlayingVideo():
                xbmc.executebuiltin('ActivateWindow(fullscreenvideo)')
            else:
                self.setFocusId(401)
        elif ident==117: # Context menu / long OK
            channel=self.selected()
            if channel:
                self.store.toggle_favourite(channel['id'])
                pos=self.getControl(100).getSelectedPosition()
                self.populate_channels();self.getControl(100).selectItem(min(pos,max(0,len(self.rows)-1)))
        elif ident==11:
            channel=self.selected()
            if channel:
                programmes=self.store.programmes(channel['epg_id'],limit=24)
                text='[CR][CR]'.join(label_time(p['start'])+'  '+p['title']+'[CR]'+p['description'] for p in programmes)
                xbmcgui.Dialog().textviewer(channel['name'],text or 'No programme information is available.')
        elif ident==7 and self.getFocusId()==200:
            pass
        self.update_details()

    def onFocus(self,control_id):
        self.update_details()


def main():
    home=xbmcgui.Window(10000)
    command=sys.argv[1] if len(sys.argv)>1 else ''
    store=open_store()
    if command in ('next','previous'):
        try:
            context=json.loads(store.meta('zap_context','{}'))
        except ValueError:
            context={}
        channels=store.channels(context.get('category'),context.get('favourite',False),context.get('search',''),limit=100000)
        if channels:
            current=store.meta('last_channel')
            pos=next((i for i,c in enumerate(channels) if c['id']==current),-1)
            channel=channels[(pos+(1 if command=='next' else -1))%len(channels)]
            store.command('play',channel['id'])
        return
    if command=='stop':
        store.command('stop');return
    if home.getProperty('sofatv.running'):
        if command=='guide':
            xbmc.executebuiltin('NotifyAll(SofaTV,SofaTV.Guide)')
        wid=home.getProperty('sofatv.window')
        if wid.isdigit():
            xbmc.executebuiltin('ActivateWindow('+wid+')')
        return
    home.setProperty('sofatv.running','true')
    window=None
    try:
        window=Television('SofaTV.xml',str(ROOT),'Default','1080i')
        if command=='guide':
            window.view='guide'
        # A second Kodi interpreter updates only a revision flag. A monitor below
        # signals this window through the GUI event queue instead of touching controls off-thread.
        class Refresh(xbmc.Monitor):
            def onNotification(self,sender,method,data):
                if method=='Other.SofaTV.Refresh' and window.ready:
                    window.populate_groups();window.populate_channels()
                elif method=='Other.SofaTV.Guide' and window.ready:
                    window.view='guide';window.populate_channels()
        refresh=Refresh()
        window.doModal()
    finally:
        home.clearProperty('sofatv.running')
        home.clearProperty('sofatv.window')
        home.clearProperty('sofatv.ui.ready')
        if window:
            del window


if __name__=='__main__':
    main()
