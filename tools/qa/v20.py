#!/usr/bin/env python3
"""Render SofaTV2 personal screens in already-running isolated Kodi. Never starts Kodi.

This is a basic-remote journey over synthetic cache data. It does not establish
real provider playback, LAN pairing, cloud transfer or Raspberry Pi performance.
All screenshot outcomes require a separate visual review.
"""
from pathlib import Path
import argparse,hashlib,json,shutil,sqlite3,sys,time
if __package__ in (None,''):sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from tools.qa.bridge import Bridge,marker,atomic
from tools.qa.run import Journey
from tools.qa.fixtures import Store
from resources.lib.experience import Experience,account
from resources.lib.profiles import Profiles
from resources.lib.provider_media import ProviderMedia
from PIL import Image


def fixture_store(work):
    work=marker(work);prepared=json.loads((work/'prepare-result.json').read_text())
    profile=Path(prepared['runtime'])/'userdata/addon_data/script.sofatv'
    if not (profile/'.sofatv-qa-profile').is_file() or (profile/'pcloud.json').exists():raise ValueError('An unlinked, marked synthetic profile is required.')
    store=Store(profile);config=store.config() or {}
    if config.get('username')!='qa' or not str(config.get('server','')).startswith('http://127.0.0.1:'):raise ValueError('Only the loopback synthetic provider is accepted.')
    return store


def catalogue(store,mode='ready'):
    if mode not in ('ready','empty','error'):raise ValueError('Unknown catalogue render fixture.')
    media=ProviderMedia(store);who=Experience(store).scope();now=int(time.time())
    with store.connect() as db:
        db.execute("DELETE FROM provider_items WHERE account=? AND kind IN ('vod','series','episode')",(who,))
        db.execute('DELETE FROM provider_cache WHERE account=?',(who,))
        if mode=='ready':
            rows=[(who,'vod','9001','Synthetic coastal adventure','qa-movies','A fictional coastal adventure for television-distance layout review. This cache contains no movie stream.','2026',5400,'mp4','',0,0,now),
                  (who,'vod','9002','Mga kuwento · 日本語 · A deliberately long movie title for focus and detail readability','qa-movies','Synthetic international title. Long text should fit in the details panel and selected list row.','2026',7200,'mp4','',0,0,now),
                  (who,'series','9101','Synthetic family stories','qa-series','A fictional series container. Episode loading is a separate service request.','2026',0,'mp4','',0,0,now)]
            db.executemany('INSERT INTO provider_items VALUES('+','.join('?' for _ in range(13))+')',rows)
        for kind in ('vod','series'):db.execute('INSERT INTO provider_cache VALUES(?,?,?,?,?)',(who,kind,'*',now,'Synthetic cached catalogue.'))
    store.set_meta('provider_state','error' if mode=='error' else 'ready')
    store.set_meta('provider_status','Synthetic provider catalogue could not refresh. Try Refresh or return with Back.' if mode=='error' else 'Synthetic catalogue ready')
    store.set_meta('revision',time.time_ns())


def seed(work):
    store=fixture_store(work);profiles=Profiles(store)
    if Experience(store).pin_enabled():raise ValueError('The v2 render fixture requires an isolated profile without a household PIN.')
    profiles.activate('default');experience=Experience(store)
    if not any(row['name']=='QA Viewer' for row in profiles.list()):profiles.create('QA Viewer')
    channels=experience.channels(limit=3)
    if len(channels)<2:raise ValueError('Seed a standard fixture with at least two channels first.')
    experience.set_collection('QA favourites',[row['id'] for row in channels[:2]],ident='qa-favourites')
    experience.set_watchlist('channel',channels[0]['id'],title=channels[0]['name'])
    experience.set_prefs(home_rows=['continue','favourites','live','upcoming'],home_shortcuts=['home','live','guide','library','search'])
    catalogue(store,'ready')
    return {'synthetic_only':True,'profile':'QA Viewer','collection':'QA favourites','provider_catalogue':'fictional cached titles; no streaming media supplied'}


def archive_fixture(store):
    """Temporary cached guide/advertisement only; supplies no archive video."""
    config=store.config() or {}
    if (not (store.directory/'.sofatv-qa-profile').is_file() or (store.directory/'pcloud.json').exists()
            or config.get('username')!='qa' or not str(config.get('server','')).startswith('http://127.0.0.1:')):
        raise ValueError('Archive renders require the marked, unlinked loopback fixture.')
    ProviderMedia(store);who=account(store);now=int(time.time())
    channels=Experience(store).channels(limit=48);ids=sorted({row['epg_id'] for row in channels if row.get('epg_id')})
    if not ids:raise ValueError('The archive render needs synthetic guide channels.')
    events=[('past',now-5400,now-1800),('current',now-1800,now+1800),('future',now+1800,now+5400)]
    with store.connect() as db:
        original={'who':who,'epg_ids':ids,'programmes':[tuple(row) for row in db.execute('SELECT * FROM programmes WHERE channel IN ('+','.join('?' for _ in ids)+')',ids)],
                  'advertisements':[tuple(row) for row in db.execute('SELECT * FROM provider_catchup WHERE account=?',(who,))],
                  'clock':[tuple(row) for row in db.execute('SELECT * FROM provider_clock WHERE account=?',(who,))],
                  'cache':[tuple(row) for row in db.execute("SELECT * FROM provider_cache WHERE account=? AND kind='catchup'",(who,))]}
        db.execute('DELETE FROM programmes WHERE channel IN ('+','.join('?' for _ in ids)+')',ids)
        db.executemany('INSERT INTO programmes VALUES(?,?,?,?,?)',[(ident,start,stop,'Synthetic archive '+kind,'Fictional guide event for archive-menu review. No archive stream is supplied.') for ident in ids for kind,start,stop in events])
        db.execute('DELETE FROM provider_catchup WHERE account=?',(who,))
        db.executemany('INSERT INTO provider_catchup VALUES(?,?,?,?)',[(who,str(row['id']),2,now) for row in channels])
        db.execute('INSERT OR REPLACE INTO provider_clock VALUES(?,?,?,?)',(who,'UTC',0,now))
        db.execute('INSERT OR REPLACE INTO provider_cache VALUES(?,?,?,?,?)',(who,'catchup','*',now,'Synthetic advertised archive cache.'))
    return original


def restore_archive_fixture(store,original):
    who=original['who'];ids=original['epg_ids']
    with store.connect() as db:
        db.execute('DELETE FROM programmes WHERE channel IN ('+','.join('?' for _ in ids)+')',ids)
        db.executemany('INSERT INTO programmes VALUES(?,?,?,?,?)',original['programmes'])
        for table,key,columns in (('provider_catchup','advertisements',4),('provider_clock','clock',4),('provider_cache','cache',5)):
            db.execute('DELETE FROM '+table+' WHERE account=?'+(" AND kind='catchup'" if table=='provider_cache' else ''),(who,))
            db.executemany('INSERT INTO '+table+' VALUES('+','.join('?' for _ in range(columns))+')',original[key])


class V20Journey(Journey):
    def _navigation_stats(self):
        stats=self.provider_stats()
        if not isinstance(stats,dict) or any(type(stats.get(key)) is not int or stats[key]<0 for key in ('opened','active')):
            raise AssertionError('Synthetic provider counters are unavailable for the navigation guard.')
        return stats
    def _queued_navigation_playback(self):
        store=fixture_store(self.work)
        kinds=('play','play-recording','play-provider','play-catchup','play-cloud','previous-channel','timeshift-pause','timeshift-seek','go-live')
        with store.connect() as db:
            return db.execute('SELECT COUNT(*) FROM commands WHERE kind IN ('+','.join('?' for _ in kinds)+')',kinds).fetchone()[0]
    def _navigation_guard(self,opened_before):
        queued=self._queued_navigation_playback();stats=self._navigation_stats()
        players=self.bridge.rpc('Player.GetActivePlayers')
        if not isinstance(players,list):raise AssertionError('Native playback state is unavailable for the navigation guard.')
        return {'provider_opened_before':opened_before,'provider_opened_after':stats['opened'],
            'provider_active_after':stats['active'],'native_players_after':len(players),'queued_playback_after':queued}
    @staticmethod
    def _assert_navigation_guard(guard):
        if (guard['provider_opened_before']!=guard['provider_opened_after'] or guard['provider_active_after']
                or guard['native_players_after'] or guard['queued_playback_after']):
            raise AssertionError('Menu navigation requested unintended playback: '+json.dumps(guard,separators=(',',':')))
    def request_home(self):
        def on_home(state):
            return (state.get('screen')=='SofaTV.xml' and state.get('section')=='home'
                and state.get('setup')!='true' and state.get('dialog_id') in (0,9999))
        labels=['Window(10000).Property(sofatv.ui.ready)','Window(10000).Property(sofatv.ui.initializing)',
            'Window(10000).Property(sofatv.ui.generation)','Window(10000).Property(sofatv.ui.home_complete)']
        generation=self.bridge.rpc('XBMC.GetInfoLabels',{'labels':[labels[2]]}).get(labels[2],'')
        if not isinstance(generation,str) or not generation.isascii() or not generation.isdecimal() or len(generation)>20:
            raise AssertionError('The resident Home has no live generation.')
        dispatched=time.monotonic_ns();receipt=None
        # Native Home can be transiently visible while a parent menu unwinds.
        # One explicit Home and its causal receipt establish the return.
        self.bridge.builtin('NotifyAll(SofaTV,SofaTV.RemoteUI,{"command":"home"})')
        def ready(state):
            nonlocal receipt
            if not (on_home(state) and state.get('focus_visible') is True and state.get('focus_enabled') is True
                    and all(state.get('controls',{}).get(str(ident),{}).get('visible')
                        and state['controls'][str(ident)].get('size',0)>0 for ident in (1100,1101,1102,1103))):return False
            published=self.bridge.rpc('XBMC.GetInfoLabels',{'labels':labels})
            stamp=published.get(labels[3],'');parts=stamp.split('|') if isinstance(stamp,str) and len(stamp)<=41 else []
            if not (published.get(labels[0])=='true' and not published.get(labels[1]) and published.get(labels[2])==generation
                    and len(parts)==2 and parts[0]==generation and parts[1].isascii() and parts[1].isdecimal() and len(parts[1])<=20):return False
            completed=int(parts[1]);now=time.monotonic_ns()
            if not dispatched<=completed<=now:return False
            receipt={'generation':generation,'dispatch_ns':dispatched,'completed_sent_ns':completed,'window_id':state['window_id']}
            return True
        state=self.bridge.wait(ready,controls=[1100,1101,1102,1103],stable=2)
        self.windows['home']=state['window_id'];self.visible_focus(state)
        state['home_completion']=receipt;return state
    def hub(self,label=None):
        self.request_home();self.navigate(419,'SofaTV.xml');self.key('ok');self.wait_title('Your TV')
        if label:self.select_menu_label('Your TV',label)
    def browser(self,title,items=None):
        def ready(s):
            if s.get('screen')!='SofaTVBrowse.xml' or s['controls'].get('301',{}).get('label')!=title:return False
            size=s['controls'].get('900',{}).get('size',0)
            return (items is None or (size>0 if items else size==0)) and s.get('focus_visible') is True and s.get('focus_enabled') is True
        state=self.bridge.wait(ready,controls=[301,302,309,600,601,603,604,605,710,711,790,900],stable=2)
        self.visible_focus(state)
        for ident in (600,601,603,604,605,710,711):assert state['controls'][str(ident)]['visible'],'A collection action lies outside its active screen.'
        return state
    def new_hub(self):
        self.hub();self.capture('v20-your-tv');state=self.wait_title('Your TV');self.key('back')
        restored=self.bridge.wait(lambda s:s.get('screen')=='SofaTV.xml' and s.get('focus')==419,stable=2)
        self.visible_focus(restored);return {'your_tv_menu_visible':True,'back_restored_419':True,'menu_items':state['controls']['900']['size']}
    def watchlist(self):
        self.hub('Your watchlist');state=self.browser('Your watchlist',True);self.capture('v20-watchlist')
        selected=state['controls']['900'].get('selected_label','');self.navigate(601,'SofaTVBrowse.xml');self.key('ok');self.wait_title(selected);self.capture('v20-watchlist-options')
        self.request_home();assert Experience(fixture_store(self.work)).watchlist(),'Home cancellation removed the saved item.'
        return {'typed_saved_item_visible':True,'nested_options_home_cancelled':True,'saved_item_kept':True}
    def collections(self):
        store=fixture_store(self.work);before=Experience(store).collection_channels('qa-favourites')
        self.hub('Channel collections');self.select_menu_label('Channel collections','QA favourites');self.wait_title('QA favourites')
        self.select_menu_label('QA favourites','Edit channels');self.wait_title('Edit QA favourites');self.capture('v20-collection-editor')
        self.key('down');self.key('down');self.key('ok')
        self.wait_title('Edit QA favourites');self.request_home()
        after=Experience(store).collection_channels('qa-favourites');assert [r['id'] for r in before]==[r['id'] for r in after],'Home saved unconfirmed channel edits.'
        self.hub('Channel collections');self.select_menu_label('Channel collections','QA favourites');self.select_menu_label('QA favourites','Watch channels')
        self.browser('QA favourites',True);self.capture('v20-collection-channels');self.key('back');self.request_home()
        return {'editor_rendered':True,'unconfirmed_members_discarded_on_home':True,'channels_browse_back':True}
    def profiles(self):
        self.hub('Profiles & restrictions');self.wait_title('Who’s watching?');self.capture('v20-profile-picker')
        self.select_menu_label('Who’s watching?','QA Viewer')
        self.bridge.wait(lambda s:s.get('screen')=='SofaTV.xml' and s.get('section')=='home',stable=2)
        assert Profiles(fixture_store(self.work)).active()['name']=='QA Viewer'
        time.sleep(4.7)  # Let the intentional welcome toast retire before a visual baseline.
        self.capture('v20-personal-home')
        self.hub('Profiles & restrictions');self.select_menu_label('Who’s watching?','Everyone')
        self.bridge.wait(lambda s:s.get('screen')=='SofaTV.xml' and s.get('section')=='home',stable=2)
        assert Profiles(fixture_store(self.work)).active()['id']=='default'
        return {'profile_switch_by_remote':True,'default_restored':True,'personal_empty_rows_rendered':True}
    @staticmethod
    def _custom_home_metadata_ready(state):
        controls=state.get('controls',{});selected=controls.get('1101',{})
        return (state.get('screen')=='SofaTV.xml' and state.get('section')=='home'
            and state.get('dialog_id') in (0,9999) and state.get('focus')==1101
            and state.get('focus_visible') is True and state.get('focus_enabled') is True
            and selected.get('visible') is True and selected.get('enabled') is True
            and selected.get('size',0)>0 and type(selected.get('selected')) is int and selected['selected']>=0
            and selected.get('selected_label')=='World News'
            and controls.get('1204',{}).get('label')=='World News'
            and all(controls.get(str(ident),{}).get('visible') is True
                and controls[str(ident)].get('enabled') is True for ident in (416,417,418)))

    def home_layout(self):
        self.hub('Arrange your home');self.select_menu_label('Arrange your home','Row 1 · Continue watching')
        self.select_menu_label('Home row 1','Your watchlist');self.wait_title('Arrange your home');self.capture('v20-home-layout')
        self.request_home()
        metadata=self.bridge.wait(self._custom_home_metadata_ready,controls=[1101,1204,416,417,418],stable=2)
        self.visible_focus(metadata);self.capture('v20-custom-home')
        assert Experience(fixture_store(self.work)).prefs()['home_rows'][0]=='watchlist'
        self.hub('Arrange your home');self.select_menu_label('Arrange your home','Restore default layout');self.wait_title('Restore home layout?')
        self.key('down');self.key('ok');self.wait_title('Arrange your home');self.request_home()
        assert Experience(fixture_store(self.work)).prefs()['home_rows'][0]=='continue'
        return {'row_customization_rendered':True,'explicit_restore_confirmed':True,'default_layout_restored':True,
            'custom_home_metadata':{'focus':metadata['focus'],'selected_title':metadata['controls']['1101']['selected_label'],
                'detail_title':metadata['controls']['1204']['label'],'item_actions_enabled':True}}
    def provider_views(self):
        store=fixture_store(self.work);catalogue(store,'ready');self.bridge.builtin('NotifyAll(SofaTV,SofaTV.Refresh)')
        self.hub('Movies');self.browser('Movies',True);self.capture('v20-movies');self.navigate(601,'SofaTVBrowse.xml');self.key('ok')
        state=self.bridge.wait(lambda s:s.get('screen')=='SofaTVMenu.xml' and s.get('focus')==900,controls=[301,900],stable=2);self.capture('v20-movie-options');self.request_home()
        self.hub('Series');self.browser('Series',True);self.capture('v20-series');self.key('back');self.request_home()
        for mode in ('empty','error'):
            catalogue(store,mode);self.bridge.builtin('NotifyAll(SofaTV,SofaTV.Refresh)');self.hub('Movies');state=self.browser('Movies',False)
            assert not state['controls']['600']['enabled'] and state['controls']['603']['enabled'],'Empty catalogue has an unsafe play action or no refresh exit.'
            if mode=='error':assert 'Needs attention' in state['controls']['302']['label']
            self.capture('v20-movies-'+mode);self.key('back');self.request_home()
        catalogue(store,'ready');self.bridge.builtin('NotifyAll(SofaTV,SofaTV.Refresh)')
        return {'cached_movies_and_series_rendered':True,'movie_options_home_cancelled':True,'empty_and_error_actions_honest':True,'network_playback_not_claimed':True}
    def archive_views(self):
        store=fixture_store(self.work);original=archive_fixture(store)
        try:
            self.bridge.builtin('NotifyAll(SofaTV,SofaTV.Refresh)')
            self.hub('Archive availability');self.wait_title('Archive availability');self.capture('v20-archive-availability');self.key('back');self.request_home()
            for kind,direction,wanted in [('current',None,'Restart from beginning'),('past','left','Watch catch-up'),('future','right','Restart / catch-up unavailable')]:
                self.open_nav(403,'guide',1000)
                title='Synthetic archive '+kind
                for _ in range(24):
                    state=self.bridge.state([303])
                    if state['controls']['303'].get('label')==title:break
                    if direction is None:raise AssertionError('Guide did not select the synthetic current event.')
                    self.key(direction)
                else:raise AssertionError('Guide did not reach '+title+' using remote time navigation.')
                self.key('ok');details=self.bridge.wait(lambda s:s.get('screen')=='SofaTVDetails.xml' and s.get('focus')==510,controls=[510,511],stable=2)
                assert details['controls']['510']['label']=='Watch options'
                if kind=='current':self.capture('v20-archive-programme')
                self.key('ok');self.wait_title('Watch options');self.key('down')
                menu=self.bridge.wait(lambda s:s.get('screen')=='SofaTVMenu.xml' and s['controls'].get('900',{}).get('selected_label')==wanted,controls=[301,304,900],stable=2)
                self.visible_focus(menu);self.capture('v20-archive-'+kind)
                if kind=='future':
                    self.key('ok');self.wait_title('SofaTV');self.capture('v20-archive-unavailable');self.key('back')
                else:self.key('back')
                self.bridge.wait(lambda s:s.get('screen')=='SofaTVDetails.xml' and s.get('focus')==510,controls=[510],stable=2)
                self.key('back');self.request_home()
            assert not self.bridge.rpc('Player.GetActivePlayers'),'Archive menu cancellation unexpectedly started playback.'
            return {'advertised_cache_rendered':True,'current_restart_and_past_catchup_actions':True,'future_unavailable_reason_rendered':True,
                    'back_preserved_programme_focus':True,'archive_playback_not_attempted':True,'queue_contract_verified_by_host_action_tests':True}
        finally:
            restore_archive_fixture(store,original);self.bridge.builtin('NotifyAll(SofaTV,SofaTV.Refresh)');self.request_home()
    def cloud_sports_household(self):
        self.hub('Cloud collections');state=self.bridge.wait(lambda s:s.get('screen')=='SofaTVLibrary.xml',controls=[301,302,309,603,605,900],stable=2)
        self.visible_focus(state);self.capture('v20-cloud-unlinked');self.key('back');self.request_home()
        for label,title,shot in [('Sports recordings','Sports recordings','v20-sports'),('Household DVR','Household DVR','v20-household'),('Phone companion','Phone companion','v20-phone-pairing')]:
            self.hub(label);self.wait_title(title);self.capture(shot);self.key('back');self.request_home()
        self.hub('Software updates');self.wait_title('Software updates');self.capture('v20-app-updates')
        self.select_menu_label('Software updates','System / firmware updates');self.wait_title('System updates');self.capture('v20-system-updates');self.key('back');self.request_home()
        return {'unlinked_cloud_empty_state':True,'sports_household_companion_screens':True,'app_and_system_update_menus':True,'back_and_home_returned':True,'real_lan_and_cloud_operations_not_claimed':True}
    def foreign_dialog_home(self):
        self.request_home();self.navigate(404,'SofaTV.xml');self.key('ok')
        state=self.bridge.wait(lambda s:s.get('dialog_id') not in (0,9999) and s.get('screen') is None,stable=2)
        dialog=state['dialog_id'];self.bridge.builtin('NotifyAll(SofaTV,SofaTV.RemoteUI,{"command":"home"})')
        time.sleep(.3);after=self.bridge.state();assert after['dialog_id']==dialog,'Home closed a foreign keyboard dialog.'
        name=self.theme+'-v20-foreign-keyboard.png';path=self.work/'screenshots'/name;path.unlink(missing_ok=True)
        result=self.bridge.request({'op':'capture','name':name});deadline=time.monotonic()+8
        while time.monotonic()<deadline:
            try:
                with Image.open(result['path']) as picture:picture.verify()
                break
            except (OSError,ValueError):time.sleep(.1)
        else:raise AssertionError('The foreign keyboard screenshot was not written.')
        target=self.output/name;shutil.copyfile(result['path'],target)
        self.shots.append({'name':name,'sha256':hashlib.sha256(target.read_bytes()).hexdigest(),'visual_status':'review_required','scope':'Real native keyboard retained after Home; separate from SofaTV pixel baselines.'})
        self.key('back');self.request_home()
        return {'foreign_dialog_preserved_on_home':True,'back_cancelled_keyboard':True,'no_search_committed':True}
    def personal_cycle(self):
        """Fixed extra 2.0 workload; no fixture seeding or per-cycle screenshots.

        The root harness declares its own workload identity before recording a
        canonical run. This method never changes a profile, list or setting.
        """
        opened_before=self._navigation_stats()['opened']
        self.hub('Your watchlist');browser=self.browser('Your watchlist')
        self.visible_focus(browser)
        assert browser.get('dialog_id') in (0,9999),'Watchlist opened beneath a foreign dialog.'
        returned=self.request_home();self.visible_focus(returned)
        self.hub('Profiles & restrictions');profile=self.wait_title('Who’s watching?')
        self.visible_focus(profile);self.key('back')
        restored=self.bridge.wait(lambda s:s.get('screen')=='SofaTV.xml' and s.get('focus')==419 and s.get('dialog_id') in (0,9999),controls=[419],stable=2)
        self.visible_focus(restored);home=self.request_home();self.visible_focus(home)
        guard=self._navigation_guard(opened_before);self._assert_navigation_guard(guard)
        return {'watchlist_window':browser['window_id'],'profile_dialog':profile['window_id'],
                'owned_home_unwind':True,'profile_back_restored_hub_focus':True,'fixture_mutations':False,'no_unintended_playback':guard}

    def run(self):
        result={'format':1,'synthetic_only':True,'runtime':'isolated desktop Kodi','hardware_boot_tested':False,'scope':'SofaTV2 native rendered personal-screen and cancellation checks; provider/network operations are not qualified.'}
        failed=False
        try:
            if self.bridge.rpc('Player.GetActivePlayers'):raise AssertionError('Stop QA playback before the personal-screen journey.')
            opened_before=self._navigation_stats()['opened']
            seed(self.work);self.bridge.builtin('NotifyAll(SofaTV,SofaTV.Refresh)');self.request_home()
            for name,method in [('v20-hub-back',self.new_hub),('v20-watchlist-home-cancel',self.watchlist),('v20-collection-editor-cancel',self.collections),('v20-profile-switch',self.profiles),('v20-configurable-home',self.home_layout),('v20-provider-cache-states',self.provider_views),('v20-provider-archive-options',self.archive_views),('v20-cloud-sports-household-back',self.cloud_sports_household),('v20-foreign-dialog-home',self.foreign_dialog_home)]:self.record(name,method)
            result['no_unintended_playback']=self._navigation_guard(opened_before)
            self._assert_navigation_guard(result['no_unintended_playback'])
        except Exception as exc:failed=True;result['error']=str(exc)[:2000]
        finally:
            # Keep the root memory run's standard Home model intact.
            try:
                store=fixture_store(self.work);Profiles(store).activate('default');Experience(store).set_prefs(home_rows=['continue','favourites','live','upcoming'],home_shortcuts=['home','live','guide','library','search'])
                self.bridge.builtin('NotifyAll(SofaTV,SofaTV.Refresh)')
            except Exception:pass
        result.update(status='failed' if failed else 'passed',checks=self.checks,screenshots=self.shots,visual_review_required=True)
        atomic(self.output/('journey-v20-'+self.theme+'.json'),result);return result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--work',required=True);parser.add_argument('--output',required=True);parser.add_argument('--theme',choices=('normal','large','contrast','large-contrast'),default='normal');args=parser.parse_args()
    result=V20Journey(args.work,args.output,args.theme).run();print(json.dumps(result,indent=2));raise SystemExit(0 if result['status']=='passed' else 1)
