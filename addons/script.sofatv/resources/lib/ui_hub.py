"""SofaTV 2.0 personal screens. GUI work reads bounded local caches only."""
import json
import sqlite3
from pathlib import Path
import time
import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs
from .recording import RecordingError
from .cloud import CloudError
from .ota import UpdateError
from .core import clean_text,ProviderError
from .experience import Experience
from .ui_window import ControlCache,MODALS,HomeReturn,home_action
from .ui_models import ActionGate,local_art,home_layout,HOME_ROWS,HOME_ROW_TITLES,HOME_SHORTCUTS,browse_state
from .ui_dialogs import choose,confirm

ROOT=Path(xbmcvfs.translatePath(xbmcaddon.Addon().getAddonInfo('path')))


def prompt(value,title,hidden=False):
    keyboard=xbmc.Keyboard(str(value),title,hidden);keyboard.doModal()
    return keyboard.getText() if keyboard.isConfirmed() else None


def notice(text):xbmcgui.Dialog().notification('SofaTV',str(text),time=4500)


def information(title,text):choose(title,['Back'],description=str(text))


class CachedBrowser(ControlCache,xbmcgui.WindowXML):
    """Virtualized six-row browser with stable identity and bounded paging."""
    def __init__(self,*args,title,loader,open_item,options=None,refresh=None,searchable=True,**kwargs):
        super().__init__(*args,**kwargs);self.title=title;self.loader=loader;self.open_item=open_item
        self.options=options;self.refresh=refresh;self.searchable=searchable
        self.offset=0;self.query='';self.rows=[];self.more=False;self.refreshing=False;self.ready=False;self._populating=False;self.gate=ActionGate(.2)
    def onInit(self):
        self.clearControlCache();self.ready=True;self.window_id=xbmcgui.getCurrentWindowId()
        self.populate();self.setFocusId(900 if self.rows else 604 if self.searchable else 605)
        MODALS.initialized(self)
    def populate(self,reset=False):
        if not self.ready or self._populating:return
        self._populating=True
        try:
            selected=self.selected();key=selected.get('key',selected.get('id')) if selected and not reset else None
            result=self.loader(self.query,self.offset,51);self.more=bool(result.get('more',len(result.get('items',[]))>50))
            self.rows=result.get('items',[])[:50]
            items=[]
            for row in self.rows:
                item=xbmcgui.ListItem(label=clean_text(row.get('title') or row.get('name','Untitled'),250),label2=clean_text(row.get('subtitle',''),400))
                item.setProperty('badge',clean_text(row.get('badge',''),100))
                artwork=local_art(row.get('thumbnail'))
                if artwork:item.setArt({'thumb':artwork})
                items.append(item)
            control=self.getControl(900);self.setListItems(900,items)
            if items:self.selectListItem(900,next((i for i,row in enumerate(self.rows) if row.get('key',row.get('id'))==key),0))
            state=browse_state(items,result.get('message',''),result.get('status',''),result.get('refreshing',False) or self.refreshing,error=result.get('error',False))
            self.getControl(301).setLabel(self.title+(' · '+self.query if self.query else ''))
            self.getControl(302).setLabel('%s–%s%s · %s'%(self.offset+1 if self.rows else 0,self.offset+len(self.rows),'+' if self.more else '',state['title']))
            self.getControl(309).setText('' if items else state['message'])
            self.setProperty('sofatv.loading','true' if state['state']=='loading' else '')
            self.getControl(710).setEnabled(self.offset>0);self.getControl(711).setEnabled(self.more)
            self.getControl(604).setEnabled(self.searchable);self.getControl(603).setEnabled(bool(self.refresh))
            self.details()
        except (ValueError,OSError,RuntimeError,sqlite3.Error,RecordingError,CloudError,UpdateError,ProviderError) as exc:
            self.rows=[];self.setListItems(900,[]);self.getControl(309).setText('This saved collection could not be opened.[CR][CR]'+clean_text(str(exc),250))
            self.getControl(302).setLabel('Needs attention');self.setProperty('sofatv.loading','');self.details()
        finally:self._populating=False
    def selected(self,paint=False):
        if not self.rows:return None
        index=self.paintPositions({900:len(self.rows)}).get(900,-1) if paint else self.selectedPosition(900)
        return self.rows[index] if 0<=index<len(self.rows) else None
    def details(self):
        row=self.selected(paint=True);self.getControl(600).setEnabled(bool(row));self.getControl(601).setEnabled(bool(row and self.options))
        self.getControl(303).setLabel((row.get('title') or row.get('name','')) if row else 'Ready when you are')
        self.getControl(304).setText(((clean_text(row.get('title') or row.get('name',''),300)+'[CR][CR]') if len(row.get('title') or row.get('name',''))>28 else '')+clean_text(row.get('description') or row.get('plot') or row.get('subtitle',''),1900) if row else 'Arrows move between items and actions.[CR][CR]Back returns to your previous screen.')
        self.getControl(305).setLabel(clean_text(row.get('badge',''),200) if row else '')
        self.getControl(600).setLabel(row.get('action','Open') if row else 'Open')
    @home_action
    def onClick(self,ident):
        if not self.ready or self._populating or not self.gate.accept(ident):return
        self.gate.busy=True
        try:
            if ident in (900,600):
                row=self.selected()
                if row and self.open_item(row):self.close()
            elif ident==601:
                row=self.selected()
                if row and self.options:self.options(row);self.populate()
            elif ident in (710,711):self.offset=max(0,self.offset+(-50 if ident==710 else 50));self.populate(True);self.setFocusId(900 if self.rows else 605)
            elif ident==604 and self.searchable:
                value=prompt(self.query,'Search '+self.title.lower())
                if value is not None:self.query=value.strip()[:200];self.offset=0;self.populate(True);self.setFocusId(900 if self.rows else 604)
            elif ident==603 and self.refresh:self.refresh();self.refreshing=True;self.populate()
            elif ident==605:self.close()
        except (ValueError,OSError,RuntimeError,sqlite3.Error,RecordingError,CloudError,UpdateError,ProviderError) as exc:information('Could not finish',clean_text(str(exc),500))
        finally:self.gate.busy=False
    @home_action
    def onAction(self,action):
        if not self.ready:return
        if action.getId() in (10,92):self.close()
        else:self.details()
    def onFocus(self,ident):
        if self.ready and not self._populating:self.details()
    def cancel_for_home(self):self.home_cancelled=True;self.close()
    def close(self):
        if getattr(self,'_closing',False):return
        self._closing=True;self.ready=False;super().close()


class _BrowseRefresh(xbmc.Monitor):
    def __init__(self,window):super().__init__();self.window=window
    def onNotification(self,sender,method,data):
        window=self.window
        if method=='Other.SofaTV.Refresh' and window is not None and window.ready and xbmcgui.getCurrentWindowId()==window.window_id:
            window.refreshing=False;window.populate()


def browse(title,loader,open_item,**kwargs):
    window=CachedBrowser('SofaTVBrowse.xml',str(ROOT),'Default','1080i',title=title,loader=loader,open_item=open_item,**kwargs)
    monitor=_BrowseRefresh(window)
    token=MODALS.enter(window);epoch=MODALS.home_epoch
    try:
        window.doModal()
        if getattr(window,'home_cancelled',False) or MODALS.home_epoch!=epoch:raise HomeReturn()
    finally:
        window.ready=False;monitor.window=None
        del monitor
        window.loader=None;window.open_item=None;window.options=None;window.refresh=None
        del window
        MODALS.leave(token)


class YourTV:
    def __init__(self,owner):self.owner=owner;self.store=owner.store;self.experience=Experience(self.store);self.home_epoch=MODALS.home_epoch
    def check_home(self):
        if MODALS.home_epoch!=self.home_epoch:raise HomeReturn()
    def run(self,action='hub'):
        try:return self._run(action)
        except (ValueError,OSError,RuntimeError,sqlite3.Error,RecordingError,CloudError,UpdateError,ProviderError) as exc:information('SofaTV',clean_text(str(exc),500))
    def _run(self,action):
        self.check_home()
        if action=='hub':
            actions=['watchlist','collections','profiles','sports','household','companion','vod','series','archive','cloud','layout','updates']
            labels=['Your watchlist','Channel collections','Profiles & restrictions','Sports recordings','Household DVR','Phone companion','Movies','Series','Archive availability','Cloud collections','Arrange your home','Software updates']
            descriptions=['Save channels, recordings and provider titles to return to later.','Make a shorter channel list for sport, news or a family member.',
                'Choose personal favourites, progress and channel restrictions.','Record a team or league with generous padding.','Review this box and paired household devices.',
                'Pair a phone on your home network.','Browse your provider’s saved movie catalogue.','Browse your provider’s saved series catalogue.',
                'Refresh provider archive support. Open a current or past Guide event for restart and catch-up options.',
                'Browse checksum-verified recordings shared through pCloud.','Choose the four home rows and five top shortcuts.','Manage signed app updates and system maintenance.']
            chosen=choose('Your TV',labels,details=descriptions,description='Make yourself at home. Every screen works with arrows, OK and Back.')
            if chosen>=0:self._run(actions[chosen])
        elif action=='watchlist':self.watchlist()
        elif action=='collections':self.collections()
        elif action=='profiles':self.profiles()
        elif action=='sports':self.sports()
        elif action=='household':self.household()
        elif action=='companion':self.companion()
        elif action in ('vod','series'):self.provider(action)
        elif action=='archive':self.archive()
        elif action=='cloud':self.cloud_collections()
        elif action=='layout':self.layout()
        elif action=='updates':
            from .recording_ui import show_updates
            from .ota import Updates
            import os
            show_updates(self.owner,Updates(os.environ.get('SOFATV_HELPER_ROOT','/storage/.config/sofatv')))
    def play(self,row):
        kind=row.get('kind','channel');ident=str(row['id'])
        if kind=='provider' and ':' in ident:kind=ident.split(':',1)[0]
        provider=kind in ('vod','series','episode')
        media_id=row.get('media_id') or (ident if ':' in ident else kind+':'+ident)
        self.experience.assert_playable('provider' if provider else kind,media_id if provider else ident)
        if provider:ident=ident.split(':',1)[-1]
        if kind=='channel':self.store.command('play',ident)
        elif kind in ('vod','series'):
            if kind=='series':self.episodes(ident,row.get('title','Series'));return False
            self.store.command('play-provider',json.dumps({'kind':kind,'id':ident,'resume':True}))
        elif kind=='episode':self.store.command('play-provider',json.dumps({'kind':'episode','id':ident,'resume':True}))
        elif kind in ('recording','cloud'):self.store.command('play-cloud' if kind=='cloud' else 'play-recording',json.dumps({'id':ident,'resume':True}))
        else:raise ValueError('This saved item cannot be played. Remove it and save a current title.')
        notice('Opening '+str(row.get('title') or row.get('name','your programme')));return True
    def save(self,row):
        kind=row.get('kind','channel');title=row.get('title') or row.get('name','')
        ident=str(row.get('media_id') or row['id'])
        if kind in ('vod','series','episode') and ':' not in ident:ident=kind+':'+ident
        self.experience.set_watchlist(kind,ident,title=title);notice('Added to your watchlist')
    def watchlist(self):
        def load(query,offset,limit):
            rows=[dict(r) for r in self.experience.watchlist(limit=limit,offset=offset,search=query)]
            for row in rows:row.update(key=str(row.get('kind'))+':'+str(row['id']),subtitle=str(row.get('kind','')).replace('vod','Movie').capitalize(),badge='Saved',action='Watch')
            return {'items':rows,'more':len(rows)>50,'message':'Your watchlist is empty.[CR][CR]Open a channel’s Details or a movie’s Options and choose Add to watchlist.'}
        def options(row):
            selected=choose(row['title'],['Watch / open','Remove from watchlist'],description='This changes only the active profile’s saved list.')
            if selected==0:self.play(row)
            elif selected==1:self.experience.set_watchlist(row['kind'],row['id'],enabled=False);notice('Removed from watchlist')
        browse('Your watchlist',load,self.play,options=options)
    def collections(self):
        while True:
            self.check_home()
            rows=self.experience.collections()
            chosen=choose('Channel collections',['Create a collection']+[r['name'] for r in rows],details=['Choose a name, then add channels.']+['%s channels'%r.get('count',len(r.get('channel_ids',[]))) for r in rows],description='Collections belong to the active profile. Back returns without changing anything.')
            if chosen<0:return
            if chosen==0:
                name=prompt('','Name your collection')
                if name:
                    ident=self.experience.set_collection(name,[]);self.edit_collection(ident,name)
            else:
                row=rows[chosen-1];self.collection(row)
    def collection(self,collection):
        ident=collection['id'];name=collection['name']
        selected=choose(name,['Watch channels','Edit channels','Rename collection','Delete collection'])
        if selected==0:
            def load(query,offset,limit):
                rows=[dict(r,kind='channel',title=r['name'],subtitle='Channel '+str(r['num']),action='Watch') for r in self.experience.collection_channels(ident) if not query or query.casefold() in r['name'].casefold()]
                return {'items':rows[offset:offset+limit],'more':len(rows)>offset+50,'message':'This collection has no available channels.[CR][CR]Choose Edit channels to add some.'}
            browse(name,load,self.play,options=self.channel_options)
        elif selected==1:self.edit_collection(ident,name)
        elif selected==2:
            value=prompt(name,'Collection name')
            if value:self.experience.set_collection(value,[r['id'] for r in self.experience.collection_channels(ident)],ident=ident)
        elif selected==3 and confirm('Delete collection?',name+'[CR]The channels themselves are kept.',yes_label='Delete collection'):self.experience.delete_collection(ident)
    def edit_collection(self,ident,name):
        members=[r['id'] for r in self.experience.collection_channels(ident)]
        query='';offset=0
        while True:
            self.check_home()
            rows=self.experience.channels(search=query,offset=offset,limit=101);more=len(rows)>100;rows=rows[:100]
            actions=['save','search']+rows+(['previous'] if offset else [])+(['next'] if more else [])
            labels=['Save collection · %s channels'%len(members),'Search channels']+[('✓  ' if r['id'] in members else '○  ')+str(r['num'])+' · '+r['name'] for r in rows]+(['← Previous channels'] if offset else [])+(['More channels →'] if more else [])
            chosen=choose('Edit '+name,labels,description='OK toggles a channel. Choose Save when finished. Back discards these edits.')
            if chosen<0:return
            action=actions[chosen]
            if action=='save':self.experience.set_collection(name,members,ident=ident);notice('Collection saved');return
            if action=='search':
                value=prompt(query,'Find a channel')
                if value is not None:query=value;offset=0
            elif action=='previous':offset=max(0,offset-100)
            elif action=='next':offset+=100
            else:
                channel=action['id']
                if channel in members:members.remove(channel)
                else:members.append(channel)
    def channel_options(self,row):
        chosen=choose(row.get('title') or row.get('name'),['Watch channel','Add to watchlist','Toggle favourite'])
        if chosen==0:self.play(row)
        elif chosen==1:self.save(row)
        elif chosen==2:self.experience.toggle_favourite(row['id']);notice('Favourite updated')
    def profiles(self):
        from .profiles import Profiles
        profiles=Profiles(self.store)
        while True:
            self.check_home()
            rows=profiles.list();active=profiles.active();active_id=active['id']
            selected=choose('Who’s watching?',[('✓  ' if row['id']==active_id else '')+row['name'] for row in rows]+['Add a profile','Edit a profile','Household PIN'],description='Each profile has its own favourites, history, collections and watchlist. Restrictions are enforced when playback starts.')
            if selected<0:return
            if selected<len(rows):
                row=rows[selected];pin=''
                if profiles.restricted(active) and self.experience.pin_enabled():
                    value=prompt('','Household PIN to switch profile',True)
                    if value is None:continue
                    pin=value
                profiles.activate(row['id'],pin=pin);self.experience=Experience(self.store);self.owner.experience=Experience(self.store)
                self.owner.populate_groups();self.owner.populate_channels();notice('Welcome, '+row['name']);return
            if selected==len(rows):
                name=prompt('','Profile name')
                if name:
                    pin=self.authorize()
                    if pin is not False:profiles.create(name,pin=pin if isinstance(pin,str) else '');notice('Profile created')
            elif selected==len(rows)+1:self.edit_profile(profiles,rows)
            else:
                if not self.authorize():continue
                value=prompt('','New household PIN · blank removes it',True)
                if value is None:continue
                repeated=prompt('','Repeat household PIN',True)
                if value==repeated:self.experience.set_pin(value);notice('Household PIN updated')
                else:information('PINs did not match','Try again. The saved PIN was not changed.')
    def authorize(self):
        if not self.experience.pin_enabled():return True
        value=prompt('','Household PIN',True)
        if value is None:return False
        if not self.experience.check_pin(value):information('PIN required','The PIN was not accepted.');return False
        return value
    def edit_profile(self,profiles,rows):
        selected=choose('Edit profile',[row['name'] for row in rows])
        if selected<0:return
        row=rows[selected];pin=self.authorize()
        if pin is False:return
        pin=pin if isinstance(pin,str) else ''
        restrictions=dict(row.get('restrictions') or {})
        selected=choose(row['name'],['Rename profile','Maximum age rating: '+str(restrictions.get('max_rating',18)),
            'Unrated content: '+('Blocked' if restrictions.get('block_unrated') else 'Allowed'),'Blocked channel groups'],description='An age limit requires usable provider rating metadata. Block unrated content for a stricter profile.')
        if selected in (1,2,3) and not self.experience.pin_enabled():
            if not confirm('Protect this profile first','A household PIN is required before adding restrictions. It lets an administrator edit the profile or switch away safely.',yes_label='Create household PIN'):return
            value=prompt('','New household PIN · 4–8 digits',True)
            if value is None:return
            repeated=prompt('','Repeat household PIN',True)
            if value!=repeated:information('PINs did not match','Restrictions were not changed.');return
            self.experience.set_pin(value);pin=value
        if selected==0:
            name=prompt(row['name'],'Profile name')
            if name:profiles.update(row['id'],name=name,pin=pin)
        elif selected==1:
            ages=[0,7,12,15,18,21];chosen=choose('Maximum age rating',['All ages (0)','7','12','15','18','21 · unrestricted'],preselect=ages.index(restrictions.get('max_rating',18)) if restrictions.get('max_rating',18) in ages else 5)
            if chosen>=0:restrictions['max_rating']=ages[chosen];profiles.update(row['id'],restrictions=restrictions,pin=pin)
        elif selected==2:restrictions['block_unrated']=not restrictions.get('block_unrated');profiles.update(row['id'],restrictions=restrictions,pin=pin)
        elif selected==3:
            groups=self.store.categories();blocked=list(restrictions.get('blocked_categories',[]))
            while True:
                self.check_home()
                chosen=choose('Blocked groups',['Save restrictions']+[('✓ Blocked · ' if str(g['id']) in blocked else 'Allowed · ')+g['name'] for g in groups],description='Blocked channels are omitted from this profile and cannot start playback.')
                if chosen<0:return
                if chosen==0:restrictions['blocked_categories']=blocked;profiles.update(row['id'],restrictions=restrictions,pin=pin);return
                ident=str(groups[chosen-1]['id'])
                if ident in blocked:blocked.remove(ident)
                else:blocked.append(ident)
    def sports(self):
        from .dvr import Rules
        from .recording import Timers
        from .recording_ui import choose_channel
        from .ui_screens import add_rule,show_library
        rules=Rules(self.store,Timers(self.store))
        while True:
            self.check_home()
            rows=[row for row in rules.list(self.store.config()) if row['kind'] in ('team','league','keyword')]
            selected=choose('Sports recordings',['Record a team','Record a league','Upcoming / live recordings']+[('ON · ' if r['enabled'] else 'OFF · ')+r['title'] for r in rows],details=['Match the team name in provider programme data.','Match a league name in provider programme data.','Review conflicts, extend a live event or cancel a timer.']+[r.get('message') or 'Padding: %s min before / %s min after'%(r['before']//60,r['after']//60) for r in rows],description='Guide changes are checked by the service. Add padding for extra time; extend an active recording from Library.')
            if selected<0:return
            if selected in (0,1):
                channel=choose_channel(self.store)
                if channel:add_rule(self.store,channel,kind='team' if selected==0 else 'league')
            elif selected==2:show_library(self.store,owner=self.owner,view='upcoming')
            else:
                row=rows[selected-3];action=choose(row['title'],['Pause rule' if row['enabled'] else 'Enable rule','Delete rule'],description=row.get('message',''))
                if action==0:rules.set_enabled(row['id'],not row['enabled']);self.store.command('refresh-rules')
                elif action==1 and confirm('Delete sports rule?',row['title']+'[CR]Already scheduled recordings stay.',yes_label='Delete rule'):rules.remove(row['id'])
    def household(self):
        from .household import Household
        household=Household(self.store)
        while True:
            self.check_home()
            status=household.status();devices=[row for row in household.devices() if not row.get('local')]
            labels=['This box · recordings','Pair another television','Sync household preferences','Pair a phone','All household recordings']+['Paired television · '+str(r.get('device',''))[:8] for r in devices]
            details=['Review upcoming, active and completed recordings on this box.','Enter the other TV’s address and short-lived pairing code. Keep both televisions on the same home network.',
                'Copy the permitted profile, favourite and recording-rule settings. Provider and pCloud logins stay on each box.','Open a short-lived code for companion controls.','View cached recording status from both televisions. Play local recordings on this TV; remote captures stay on their recording box.']+['Paired box at '+str(r.get('address',''))+'[CR]Last paired '+time.strftime('%a %H:%M',time.localtime(r.get('updated',0))) for r in devices]
            chosen=choose('Household DVR',labels,details=details,description=status.get('sync_status','Not paired')+' · Coordinator TV '+str(status.get('coordinator',''))[:8]+' · Allowance '+str(status.get('provider_limit',1))+'[CR]The coordinator TV’s recording connection allowance is shared by both TVs.')
            if chosen<0:return
            if chosen==0:
                from .ui_screens import show_library
                show_library(self.store,owner=self.owner)
            elif chosen==1:
                if self.authorize() is False:continue
                address=prompt('http://','Other television’s local address')
                if address is None:continue
                code=prompt('','Six-digit code shown on the other TV')
                if code is None:continue
                local='http://'+xbmc.getIPAddress()+':8765'
                if confirm('Pair these televisions?',address+'[CR]Share only household preferences, rules and connection reservations. Each TV links its own accounts.',yes_label='Pair televisions'):
                    self.store.command('pair-household',json.dumps({'address':address,'code':code,'local_address':local}));notice('Pairing televisions in the background')
            elif chosen==2:
                if self.authorize() is False:continue
                if not devices:information('Pair another TV first','Choose Pair another television to link the two boxes.');continue
                self.store.command('sync-household');notice('Syncing household preferences in the background')
            elif chosen==3:self.companion()
            elif chosen==4:self.household_recordings(household)
            else:
                row=devices[chosen-5]
                if self.authorize() is not False and confirm('Remove paired television?','Future preference sync and connection reservations with this box will stop. Existing recordings stay.',yes_label='Remove television'):household.remove_peer(row['device'])
    def household_recordings(self,household):
        def load(query,offset,limit):
            rows=household.recordings(limit=limit,offset=offset)
            if isinstance(rows,dict):rows=rows.get('items',[])
            values=[]
            for row in rows:
                if query and query.casefold() not in str(row.get('title','')).casefold():continue
                if row.get('local') and not self.experience.allow_play('recording',row['id']):continue
                # Remote restricted metadata is withheld unless this box can
                # resolve the original channel under the active profile.
                if not row.get('local') and not self.experience.channel(row.get('channel_id','')):continue
                values.append(dict(row,kind='recording',key=str(row.get('host',''))+':'+str(row['id']),subtitle=('This TV' if row.get('local') else 'Other TV')+' · '+str(row.get('state','')).replace('-',' '),badge='Local recording' if row.get('local') else 'Recorded on another television',action='Watch' if row.get('local') else 'Recording details',description='Recording starts '+time.strftime('%a %d %b %H:%M',time.localtime(row['event_start']))+'[CR]'+('Local video can play here.' if row.get('local') else 'This recording belongs to the other television. Open Cloud after its verified copy uploads to watch here.')))
            return {'items':values,'more':len(rows)>50,'message':'No household recordings are cached. Pair and sync the other TV to share schedule status.'}
        def open_item(row):
            if row.get('local'):return self.play(row)
            information(row['title'],row['description']);return False
        browse('Household recordings',load,open_item,searchable=False)
    def companion(self):
        from .companion import Sessions
        sessions=Sessions(self.store)
        while True:
            self.check_home()
            rows=[r for r in sessions.list() if r['kind']=='phone']
            labels=['Show a new phone pairing code']+['Paired phone · '+time.strftime('%d %b %H:%M',time.localtime(r['created'])) for r in rows]
            selected=choose('Phone companion',labels,details=['Use a phone on the same home network. Share the temporary code only with your household.']+['Profile '+str(r['profile'])+'[CR]Session expires '+time.strftime('%d %b %H:%M',time.localtime(r['expires'])) for r in rows],description='Paired phones can search, save and schedule for their paired profile. Choose a phone to revoke access.')
            if selected<0:return
            if selected==0:
                if self.authorize() is False:continue
                self.store.command('pair-companion');self.owner.setProperty('sofatv.setup','true');self.owner.setProperty('sofatv.pair_mode','companion');self.owner.setFocusId(406)
                notice('Opening phone pairing on this TV');return
            row=rows[selected-1]
            if self.authorize() is not False and confirm('Revoke phone access?','This phone must pair with a new TV code before using companion controls again.',yes_label='Revoke access'):sessions.revoke_id(row['token_id']);notice('Phone access revoked')
    def provider(self,kind):
        from .provider_media import ProviderMedia
        media=ProviderMedia(self.store);categories={str(row['id']):row['name'] for row in media.categories(kind)}
        def load(query,offset,limit):
            page=media.cached_page(kind,search=query,offset=offset,limit=limit)
            state=self.store.meta('provider_state')
            if state=='error':page.update(error=True,message=self.store.meta('provider_status','The provider catalogue could not refresh. Saved titles are kept.'))
            if state=='loading':page['refreshing']=True
            rows=[dict(r,kind=kind,subtitle=' · '.join(str(value) for value in (r.get('year'),categories.get(str(r.get('category',''))) or r.get('category_name')) if value),badge='Provider movie' if kind=='vod' else 'Provider series',action='Watch' if kind=='vod' else 'Episodes') for r in page.get('items',[])]
            rows=[r for r in rows if self.experience.allow_play('provider',r.get('media_id') or r['kind']+':'+str(r['id']))]
            return dict(page,items=rows,more=page.get('total',0)>offset+50)
        def refresh():self.store.command('refresh-provider-library',json.dumps({'kind':kind}));notice('Updating the provider catalogue in the background')
        browse('Movies' if kind=='vod' else 'Series',load,self.play,options=self.media_options,refresh=refresh)
    def archive(self):
        from .provider_media import ProviderMedia
        status=ProviderMedia(self.store).catchup_summary()
        selected=choose('Archive availability',['Refresh archive availability','How to watch an archive'],
            details=['Refresh the provider’s advertised channels, archive window and clock in the background.',
                     'Open Guide, choose a current or past programme, then Watch options. Supported current events offer Restart from beginning; supported past events offer Watch catch-up.'],
            description=status.get('message','No archive availability has been saved. Refresh it first.'))
        if selected==0:
            self.store.command('refresh-provider-library',json.dumps({'kind':'catchup'}));notice('Refreshing archive availability in the background')
        elif selected==1:information('Watch from the beginning','Guide → programme → Watch options[CR][CR]Choose Watch live, Restart from beginning or Watch catch-up. Archive playback needs a fresh advertised window and a usable provider clock. Future and expired events cannot start from the archive.')
    def episodes(self,ident,title):
        from .provider_media import ProviderMedia
        media=ProviderMedia(self.store)
        self.store.command('provider-series',str(ident))
        def load(query,offset,limit):
            page=media.cached_page('episode',series_id=ident,search=query,offset=offset,limit=limit)
            rows=[dict(r,kind='episode',subtitle='Season %s · Episode %s'%(r.get('season','?'),r.get('episode','?')),action='Watch') for r in page.get('items',[]) if not query or query.casefold() in r.get('title','').casefold()]
            rows=[r for r in rows if self.experience.allow_play('provider',r.get('media_id') or r['kind']+':'+str(r['id']))]
            return dict(page,items=rows,more=page.get('total',0)>offset+50)
        def refresh():self.store.command('provider-series',str(ident));notice('Loading series episodes in the background')
        browse(title,load,self.play,options=self.media_options,refresh=refresh)
    def media_options(self,row):
        selected=choose(row.get('title','Programme'),['Watch / open','Add to watchlist'],description=clean_text(row.get('plot') or row.get('description',''),1600))
        if selected==0:self.play(row)
        elif selected==1:self.save(row)
    def cloud_collections(self):
        from .cloud import Cloud
        from .recording import Timers
        from .cloud_library import CloudLibrary
        from .ui_screens import show_library
        # The dedicated Library owns paging, groups, downloads and copy status.
        show_library(self.store,owner=self.owner,view='cloud')
    def layout(self):
        while True:
            self.check_home()
            layout=home_layout(self.experience.prefs())
            selected=choose('Arrange your home',['Row %s · %s'%(i+1,HOME_ROW_TITLES[key]) for i,key in enumerate(layout['rows'])]+['Shortcut %s · %s'%(i+1,HOME_SHORTCUTS[key]) for i,key in enumerate(layout['shortcuts'])]+['Restore default layout'],description='Choose a slot, then its content. Changes save immediately for this profile.')
            if selected<0:return
            if selected<4:
                keys=list(HOME_ROWS);choice=choose('Home row %s'%(selected+1),[HOME_ROW_TITLES[k] for k in keys],preselect=keys.index(layout['rows'][selected]))
                if choice>=0:
                    key=keys[choice];old=layout['rows'][selected]
                    if key in layout['rows']:layout['rows'][layout['rows'].index(key)]=old
                    layout['rows'][selected]=key;self.experience.set_prefs(home_rows=layout['rows'])
            elif selected<9:
                keys=[k for k in HOME_SHORTCUTS if k!='hub'];choice=choose('Top shortcut %s'%(selected-3),[HOME_SHORTCUTS[k] for k in keys],preselect=keys.index(layout['shortcuts'][selected-4]))
                if choice>=0:
                    key=keys[choice];index=selected-4;old=layout['shortcuts'][index]
                    if key in layout['shortcuts']:layout['shortcuts'][layout['shortcuts'].index(key)]=old
                    layout['shortcuts'][index]=key;self.experience.set_prefs(home_shortcuts=layout['shortcuts'])
            elif confirm('Restore home layout?','Return to the standard four rows and five shortcuts.',yes_label='Restore'):self.experience.set_prefs(home_rows=list(HOME_ROWS[:4]),home_shortcuts=['home','live','guide','library','search'])
            self.owner.populate_channels()
