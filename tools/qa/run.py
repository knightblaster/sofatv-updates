#!/usr/bin/env python3
"""Drive basic-remote journeys in already-running isolated Kodi. Never starts Kodi."""
from pathlib import Path
import argparse,collections,datetime as dt,hashlib,json,math,re,shutil,sqlite3,statistics,sys,time,urllib.request,xml.etree.ElementTree as ET
if __package__ in (None,''):sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from tools.qa.bridge import Bridge,atomic,marker
from tools.qa.visual import compare
from PIL import Image
SOURCE=Path(__file__).resolve().parents[2]
XML=SOURCE/'addons/script.sofatv/resources/skins/Default/1080i'


def navigation_graph(path):
    graph={}
    for node in ET.parse(path).findall('.//control'):
        if node.get('type') not in ('button','list','panel','wraplist','fixedlist'):continue
        if not (node.get('id') or '').isdecimal():continue
        ident=int(node.get('id'));edges={}
        for direction in ('up','down','left','right'):
            for value in node.findall('on'+direction):
                if value.text and value.text.isdecimal():edges[direction]=int(value.text)
        graph[ident]=edges
    return graph


def path_to(graph,start,target,visible=None,banned=()):
    queue=collections.deque([(start,[])]);seen={start}
    while queue:
        ident,path=queue.popleft()
        if ident==target:return path
        for key,next_id in graph.get(ident,{}).items():
            if (ident,key) in banned or next_id in seen or (visible is not None and next_id not in visible):continue
            seen.add(next_id);queue.append((next_id,path+[key]))
    return None


def list_axes(path):
    return {int(node.get('id')):node.findtext('orientation','vertical') for node in ET.parse(path).findall('.//control')
        if node.get('type') in ('list','wraplist','fixedlist') and (node.get('id') or '').isdecimal()}


def navigation_path(graph,axes,start,target,visible=None,banned=()):
    # A list's content-axis key moves its selected row before following an
    # onup/ondown/onleft/onright exit. Prefer the cross-axis route whenever one
    # exists, so moving to a recording action does not silently select another.
    content_edges={(ident,key) for ident,axis in axes.items() for key in
                   (('left','right') if axis=='horizontal' else ('up','down'))}
    route=path_to(graph,start,target,visible,set(banned)|content_edges)
    return route if route is not None else path_to(graph,start,target,visible,banned)


def resume_target_reached(position,target,elapsed,tolerance=2.5):
    # A movie naturally reaching the saved point after playing from zero is
    # not evidence that resume worked. Require the actual offset jump too.
    return abs(float(position)-float(target))<=tolerance and float(position)>float(elapsed)+tolerance


class ResumeWindow:
    """Require a sustained advancing native clock after the initial offset."""
    def __init__(self,target,seconds=2.0):
        self.target=float(target);self.seconds=float(seconds);self.begin=None;self.first=None;self.last=None;self.last_at=None
    def observe(self,value,now,elapsed):
        position=Journey.seconds(value.get('time',{}))
        if self.begin is None:
            valid=value.get('speed')==1 and resume_target_reached(position,self.target,elapsed)
        else:
            valid=(value.get('speed')==1 and position>=self.target-2.5 and position<=self.target+elapsed+2.5 and
                   position>elapsed+2.5 and position>=self.last-.25 and now-self.last_at<=1.0)
        if not valid:
            self.begin=self.first=self.last=self.last_at=None;return False
        if self.begin is None:self.begin=now;self.first=position
        self.last=position;self.last_at=now
        return now-self.begin>=self.seconds and position-self.first>=.5


def capture_signature(state):
    return {key:state.get(key) for key in ('screen','window_id','dialog_id','window_topmost_modal',
            'focus','focus_visible','focus_enabled','selected_label','section')}


class CaptureWindow:
    """Let closed modal rendering settle before an asynchronous screenshot."""
    def __init__(self,seconds=.5):self.seconds=seconds;self.begin=None;self.previous=None;self.last_at=None
    def observe(self,state,now):
        screen=state.get('screen');dialog=state.get('dialog_id');signature=capture_signature(state)
        modal=screen in ('SofaTVMenu.xml','SofaTVDetails.xml','SofaTVControls.xml')
        known=screen in ('SofaTV.xml','SofaTVGuide.xml','SofaTVLibrary.xml','SofaTVBrowse.xml') or modal
        topmost=(dialog==state.get('window_id') and state.get('window_topmost_modal') is True) if modal else (dialog in (0,9999) and state.get('window_topmost_modal') is False)
        valid=known and topmost and state.get('focus',0)>0 and state.get('focus_visible') is True and state.get('focus_enabled') is True
        if not valid:self.begin=self.previous=self.last_at=None;return False
        if signature!=self.previous or self.last_at is None or now-self.last_at>1:self.begin=now
        self.previous=signature;self.last_at=now
        return now-self.begin>=self.seconds


def percentile(values,fraction):
    if not values:return None
    values=sorted(values);return values[max(0,min(len(values)-1,math.ceil(len(values)*fraction)-1))]


def silence_test_audio(bridge,timeout=3):
    """Confirm zero volume, then stable mute before any test navigation.

    Kodi may deliver SetVolume's unmute asynchronously. Reapply mute after
    observing zero and require two subsequent silent samples.
    """
    bridge.rpc('Application.SetVolume',{'volume':0})
    deadline=time.monotonic()+max(.1,min(3,float(timeout)))
    zero_seen=False;stable=0
    while time.monotonic()<deadline:
        audio=bridge.rpc('Application.GetProperties',{'properties':['muted','volume']})
        if audio.get('volume')==0:
            if not zero_seen or audio.get('muted') is not True:
                # Zero volume makes this state-reset inaudible. Kodi can retain an
                # internal mute flag while the audio engine has reset its state.
                bridge.rpc('Application.SetMute',{'mute':False})
                bridge.rpc('Application.SetMute',{'mute':True});zero_seen=True;stable=0
            else:
                stable+=1
                if stable>=2:return audio
        else:
            if zero_seen:bridge.rpc('Application.SetVolume',{'volume':0})
            zero_seen=False;stable=0
        time.sleep(.1)
    raise RuntimeError('The QA runtime could not confirm stable silent audio before navigation.')


class Journey:
    def __init__(self,work,output,theme='normal',baseline=None):
        self.work=marker(work);self.bridge=Bridge(work)
        # User preference: every QA journey is silent, including navigation.
        # The cold-start mute is seeded by prepare.py; reinforce it before input.
        silence_test_audio(self.bridge)
        self.output=Path(output).resolve();self.output.mkdir(parents=True,exist_ok=True)
        self.theme=theme;self.baseline=Path(baseline).resolve() if baseline else None
        self.fixture=json.loads((self.work/'fixture.json').read_text());self.checks=[];self.shots=[];self.samples=[];self.windows={}
        self.before=None;self.phase_events=[];self.started_at=time.monotonic();self.media_target=None
    def phase(self,name,**fields):
        safe={key:value for key,value in fields.items() if type(value) in (int,float,bool) and (not isinstance(value,float) or math.isfinite(value))}
        value={'phase':name,'elapsed_seconds':round(time.monotonic()-self.started_at,3),'values':safe}
        self.phase_events.append(value);self.phase_events=self.phase_events[-200:]
        atomic(self.output/('phases-'+self.theme+'-'+self.fixture['scenario']+'.json'),
               {'status':'running','last_phase':name,'events':self.phase_events,'media_target':self.media_target,'synthetic_only':True})
        print('QA phase: '+name,flush=True)
    def record(self,name,function):
        begin=time.monotonic()
        try:
            detail=function();self.checks.append({'name':name,'status':'passed','seconds':round(time.monotonic()-begin,3),'detail':detail})
            return detail
        except Exception as exc:
            self.checks.append({'name':name,'status':'failed','seconds':round(time.monotonic()-begin,3),'error':str(exc)[:2000]})
            try:self.capture('failure-'+name)
            except Exception:pass
            raise
    def state(self,screen=None):
        ids=list(navigation_graph(XML/screen)) if screen else []
        return self.bridge.state(ids)
    @staticmethod
    def visible_focus(state):
        assert state.get('focus',0)>0,'No control has focus.'
        assert state.get('focus_visible') is True,'Focus is on a hidden control.'
        assert state.get('focus_enabled') is True,'Focus is on a disabled control.'
    def key(self,key,settle=.08):
        self.bridge.key(key)
        if settle:time.sleep(settle)
    def navigate(self,target,screen,steps=60):
        graph=navigation_graph(XML/screen);axes=list_axes(XML/screen);banned=set()
        for _ in range(steps):
            state=self.bridge.state(list(graph));self.visible_focus(state)
            if state['focus']==target:return state
            visible={int(k) for k,v in state['controls'].items() if v.get('visible') and v.get('enabled') and not v.get('missing')}
            path=navigation_path(graph,axes,state['focus'],target,visible,banned)
            if not path:raise AssertionError('No visible basic-remote path to '+str(target)+' from '+str(state['focus']))
            before=(state['focus'],state['selected_label'],state['controls'].get(str(state['focus']),{}).get('selected'))
            begin=time.monotonic();self.key(path[0],.04);deadline=time.monotonic()+.4;after=None
            while time.monotonic()<deadline:
                after=self.bridge.state(list(graph));self.visible_focus(after)
                current=(after['focus'],after['selected_label'],after['controls'].get(str(after['focus']),{}).get('selected'))
                if current!=before:break
                time.sleep(.02)
            if after and after['focus']!=state['focus']:
                self.samples.append((time.monotonic()-begin)*1000)
            elif current==before:banned.add((state['focus'],path[0]))
        raise AssertionError('Basic-remote navigation exceeded its bounded step budget.')
    def home(self):
        def initialized(s):
            return (s.get('screen')=='SofaTV.xml' and s.get('section')=='home' and s.get('dialog_id') in (0,9999)
                and s.get('focus_visible') is True and s.get('focus_enabled') is True and
                all(s['controls'].get(str(ident),{}).get('visible') and s['controls'].get(str(ident),{}).get('size',0)>=1 for ident in (1100,1101,1102,1103)))
        for _ in range(8):
            s=self.bridge.state([1100,1101,1102,1103])
            if s.get('screen')=='SofaTV.xml' and s.get('section')=='home':break
            if s.get('screen')=='SofaTV.xml' and s.get('section') in ('live','search'):
                self.key('back');self.bridge.wait(lambda value:value.get('screen')=='SofaTV.xml' and value.get('focus')==412,stable=2)
                self.key('ok');continue
            if s.get('properties',{}).get('running')!='true':
                self.bridge.builtin('RunScript(script.sofatv)');break
            self.key('back',.08)
        # Re-running the app while Home is already present launches another
        # interpreter and can queue a delayed ActivateWindow during navigation.
        # Existing Home needs readiness, not a second script invocation.
        s=self.bridge.wait(initialized,controls=[1100,1101,1102,1103],stable=2)
        self.windows['home']=s['window_id'];self.visible_focus(s);return s
    def open_nav(self,target,screen,expected):
        self.home();self.navigate(target,'SofaTV.xml');self.key('ok')
        filename={'guide':'SofaTVGuide.xml','library':'SofaTVLibrary.xml','settings':'SofaTVMenu.xml'}[screen]
        def ready(s):
            focus_ready=1000<=s.get('focus',0)<1140 if screen=='guide' else s.get('focus')==expected
            return s.get('screen')==filename and focus_ready and s['controls'].get(str(expected),{}).get('visible')
        state=self.bridge.wait(ready,controls=[expected],stable=2)
        self.windows[screen]=state['window_id'];self.visible_focus(state);return state
    def capture(self,name):
        scenario=self.fixture['scenario']
        prefix=self.theme+('-'+scenario if scenario!='standard' else '')
        name=prefix+'-'+name+'.png'
        diagnostic='-failure-' in name
        if diagnostic:before=self.bridge.state()
        else:
            window=CaptureWindow();deadline=time.monotonic()+8;before=None
            while time.monotonic()<deadline:
                before=self.bridge.state()
                if window.observe(before,time.monotonic()):break
                time.sleep(.06)
            else:raise AssertionError('Screenshot target did not settle without a closing or hidden modal: '+json.dumps(capture_signature(before or {})))
        (self.work/'screenshots'/name).unlink(missing_ok=True)
        requested_at=time.time();result=self.bridge.request({'op':'capture','name':name});path=Path(result['path']);deadline=time.monotonic()+8;old=None;verified=False
        while time.monotonic()<deadline:
            if path.is_file() and path.stat().st_size>1000:
                now=path.stat().st_size
                if old==now:
                    try:
                        with Image.open(path) as screenshot:screenshot.verify()
                        verified=True;break
                    except (OSError,ValueError,SyntaxError):pass
                old=now
            time.sleep(.1)
        if not verified:raise AssertionError('Kodi did not produce a complete fresh screenshot '+name)
        after=self.bridge.state()
        if not diagnostic and capture_signature(after)!=capture_signature(before):raise AssertionError('Native screen or focus changed while the screenshot was being captured.')
        target=self.output/name
        if path.resolve()!=target.resolve():shutil.copyfile(path,target)
        result={'name':name,'sha256':hashlib.sha256(target.read_bytes()).hexdigest(),'visual_status':'review_required',
                'contains_local_setup_details':self.fixture['scenario']=='first-run',
                'capture_requested_at_unix':requested_at,'capture_completed_at_unix':time.time(),
                'state_before':capture_signature(before),'state_after':capture_signature(after),
                'readiness':'failure_diagnostic_only' if diagnostic else 'screen_focus_and_topmost_dialog_stable_for_0.5_seconds',
                'rendered_pixels_still_require_visual_review':True}
        if self.baseline:
            base=self.baseline/name
            if base.is_file():
                result['comparison']=compare(target,base,diff_path=self.output/('diff-'+name));result['visual_status']='passed' if result['comparison']['passed'] else 'failed'
                if not result['comparison']['passed']:raise AssertionError('Screenshot regression: '+name)
            else:result['visual_status']='baseline_missing'
        self.shots.append(result);return result
    def count_timers(self):
        prepared=json.loads((self.work/'prepare-result.json').read_text());p=Path(prepared['runtime'])/'userdata/addon_data/script.sofatv/catalog.sqlite'
        with sqlite3.connect(p) as db:return db.execute('SELECT COUNT(*) FROM recordings').fetchone()[0]
    def onboarding(self):
        self.bridge.builtin('RunScript(script.sofatv)')
        state=self.bridge.wait(lambda s:s.get('screen')=='SofaTV.xml' and s.get('setup')=='true' and s.get('focus') in (411,406) and s['controls'].get('411',{}).get('visible'),controls=[411,406,420,1101,200],stable=2)
        self.visible_focus(state)
        assert state['focus'] in (411,406),'First-run focus did not start on network or pairing.'
        assert not state['controls']['1101']['visible'] and not state['controls']['200']['visible'],'Hidden browsing controls remained visible during setup.'
        self.capture('first-run-private')
        self.navigate(420,'SofaTV.xml');self.key('ok')
        self.wait_title('Get ready to watch');self.capture('checklist-private');self.key('back')
        restored=self.bridge.wait(lambda s:s['window_id']==state['window_id'],controls=[420]);self.visible_focus(restored)
        assert restored['focus']==420,'Setup checklist Back lost its invoking control.'
        return {'unconfigured_focus_visible':True,'hidden_home_and_live_controls_unfocusable':True,'checklist_basic_remote_route':True,
                'raw_setup_screenshots_require_address_and_pin_redaction_before_publication':True}
    def dashboard(self):
        state=self.home();self.before=self.count_timers()
        for ident in (1100,1101,1102,1103):
            assert state['controls'][str(ident)]['visible'],'Dashboard rail missing: '+str(ident)
            assert state['controls'][str(ident)]['size']>=1,'Empty rail lacks an actionable fallback.'
        self.capture('home');return {'rails':4,'focus_visible':True}
    def live_browser(self):
        self.home();self.navigate(401,'SofaTV.xml');self.key('ok')
        state=self.bridge.wait(lambda s:s.get('screen')=='SofaTV.xml' and s.get('section')=='live' and s.get('focus')==200 and s['controls'].get('200',{}).get('size',0)>0,controls=[200,100,1101],stable=2)
        self.visible_focus(state)
        assert not state['controls']['1101']['visible'],'Home rails remained visible in Live.'
        self.key('right')
        state=self.bridge.wait(lambda s:s.get('section')=='live' and s.get('focus')==100 and s['controls'].get('100',{}).get('size',0)>0 and s['controls'].get('100',{}).get('selected',-1)>=0,controls=[100,200],stable=2)
        self.visible_focus(state);self.capture('live-browser')
        selected=state['controls']['100'].get('selected_label','');assert selected,'Live list has no actual selected channel label.'
        self.key('back');state=self.bridge.wait(lambda s:s.get('screen')=='SofaTV.xml' and s.get('focus')==412,stable=2)
        self.visible_focus(state);self.key('ok');self.home()
        return {'live_category_and_channel_list_remote_route':True,'selected_channel':selected,'back_reached_home_navigation':True,'home_view_restored':True}
    def player_properties(self):
        return self.bridge.rpc('Player.GetProperties',{'playerid':1,'properties':['speed','time','totaltime','canseek']}) or {}
    @staticmethod
    def seconds(value):
        return value.get('hours',0)*3600+value.get('minutes',0)*60+value.get('seconds',0)+value.get('milliseconds',0)/1000
    def wait_player(self,predicate,timeout=15):
        end=time.monotonic()+timeout;last={}
        while time.monotonic()<end:
            try:
                last=self.player_properties()
                if predicate(last):return last
            except RuntimeError:pass
            time.sleep(.08)
        raise AssertionError('Native player did not reach the expected state: '+json.dumps(last))
    def wait_initial_resume(self,target,requested_at,timeout=20):
        deadline=time.monotonic()+timeout;window=ResumeWindow(target);last={}
        while time.monotonic()<deadline:
            try:
                last=self.player_properties();now=time.monotonic()
                if window.observe(last,now,now-requested_at):return last
            except RuntimeError:pass
            time.sleep(.08)
        raise AssertionError('Native resume did not hold an advancing saved offset: '+json.dumps(last))
    def wait_paused_position(self,position,timeout=8):
        deadline=time.monotonic()+timeout;begin=None;last={}
        while time.monotonic()<deadline:
            last=self.player_properties();now=time.monotonic()
            if last.get('speed')==0 and abs(self.seconds(last.get('time',{}))-position)<=.5:
                if begin is None:begin=now
                if now-begin>=1.0:return last
            else:begin=None
            time.sleep(.08)
        raise AssertionError('Paused native position reverted or did not remain stable: '+json.dumps(last))
    def playback_controls(self,paused=None):
        self.bridge.builtin('RunScript(script.sofatv,controls)')
        def ready(s):
            try:timeline=json.loads(s.get('properties',{}).get('playback-timeline') or '{}')
            except ValueError:return False
            return s.get('screen')=='SofaTVControls.xml' and s.get('focus')==201 and timeline.get('mode')=='recorded' and timeline.get('total',0)>0 and (paused is None or timeline.get('paused') is paused) and s['controls'].get('307',{}).get('visible')
        state=self.bridge.wait(ready,controls=[201,202,203,209,210,213,304,305,306,307],stable=2)
        self.visible_focus(state);assert state['controls']['304']['label'].startswith('RECORDED'),'Recorded playback was labelled as live.'
        assert not state['controls']['202']['enabled'] and not state['controls']['203']['enabled'],'Live-only actions were enabled for a recording.'
        return state
    def provider_stats(self):
        try:
            with urllib.request.urlopen('http://127.0.0.1:'+str(self.fixture['port'])+'/stats',timeout=2) as response:
                value=json.load(response)
            return {key:int(value[key]) for key in ('active','peak','opened')}
        except (OSError,ValueError,KeyError,TypeError):return None
    def continue_target(self):
        from tools.qa.fixtures import Store,Timers,Library
        prepared=json.loads((self.work/'prepare-result.json').read_text())
        store=Store(Path(prepared['runtime'])/'userdata/addon_data/script.sofatv')
        rows=Library(store,Timers(store)).items('continue',limit=20)
        labels=self.bridge.rpc('XBMC.GetInfoLabels',{'labels':['Container(1100).ListItem.Label','Container(1100).ListItem.Label2']})
        # The controlled fixture gives each resumable title/channel pair a
        # unique identity. Require that identity rather than guessing from an
        # on-screen row position, which can differ from the absolute index.
        matches=[row for row in rows if row['title']==labels.get('Container(1100).ListItem.Label') and
                 'Resume · '+row.get('channel_name','')==labels.get('Container(1100).ListItem.Label2')]
        assert len(matches)==1,'Selected Continue recording is not uniquely identified by the synthetic fixture.'
        row=matches[0];target={'id':row['id'],'position':float(row['position']),'total':float(row['total'])}
        assert target['position']>=5,'Resume fixture is too near the beginning to distinguish restored progress from natural playback; reseed the120-second fixture.'
        self.media_target=target;return target
    def recording_playback(self):
        self.phase('recorded-open-requested')
        self.home();before_stats=self.provider_stats();self.navigate(1100,'SofaTV.xml');target_progress=self.continue_target()
        self.phase('recorded-resume-target-captured',position_seconds=target_progress['position'],total_seconds=target_progress['total'])
        play_requested=time.monotonic();self.key('ok')
        ready=self.wait_player(lambda value:value.get('speed')==1 and value.get('canseek') and self.seconds(value.get('totaltime',{}))>=30)
        self.phase('recorded-native-ready',total_seconds=self.seconds(ready['totaltime']),can_seek=ready.get('canseek') is True)
        expected=target_progress['position'];self.phase('recorded-initial-resume-wait',target_seconds=expected)
        ready=self.wait_initial_resume(expected,play_requested,timeout=20)
        resume_observed_at=time.monotonic();resume_observed_position=self.seconds(ready['time'])
        self.phase('recorded-initial-resume-reached',position_seconds=resume_observed_position)
        state=self.playback_controls(paused=False);self.capture('player-controls')
        pause_requested=time.monotonic();self.phase('recorded-pause-control-requested');self.key('ok')
        self.phase('recorded-pause-wait');paused_native=self.wait_player(lambda value:value.get('speed')==0)
        paused_position=self.seconds(paused_native.get('time',{}))
        expected_paused=resume_observed_position+(pause_requested-resume_observed_at)
        assert abs(paused_position-expected_paused)<=2.5,'Pause revealed that the resumed clock reverted to another position.'
        self.wait_paused_position(paused_position)
        self.phase('recorded-paused',position_seconds=paused_position)
        paused=self.playback_controls(paused=True);self.capture('player-paused')
        assert paused['controls']['201']['label']=='Resume','Pause state did not change the primary action to Resume.'
        self.navigate(213,'SofaTVControls.xml');self.key('ok');self.wait_title('Playback options');self.capture('player-more')
        self.key('back');state=self.bridge.wait(lambda s:s.get('screen')=='SofaTVControls.xml' and s.get('focus')==213,controls=[213],stable=2)
        self.visible_focus(state);assert self.player_properties()['speed']==0,'Cancelling More resumed or stopped paused video.'
        self.phase('recorded-more-cancel-preserved-pause')
        before=self.player_properties();position=self.seconds(before['time']);total=self.seconds(before['totaltime'])
        delta=-10 if position>=12 else 10
        assert 0<=position+delta<total-2,'Synthetic recording is too short for a safe seek check.'
        self.phase('recorded-seek-control-requested',position_seconds=position,delta_seconds=delta)
        self.navigate(209 if delta<0 else 210,'SofaTVControls.xml');self.key('ok')
        target=max(0,position+delta);self.phase('recorded-seek-wait',target_seconds=target)
        after=self.wait_player(lambda value:value.get('speed')==0 and abs(self.seconds(value.get('time',{}))-target)<=2.5)
        self.phase('recorded-seek-reached',position_seconds=self.seconds(after['time']))
        self.phase('recorded-resume-controls-requested');self.playback_controls(paused=True)
        self.phase('recorded-resume-control-requested');self.key('ok')
        self.phase('recorded-resume-wait');self.wait_player(lambda value:value.get('speed')==1)
        self.phase('recorded-resume-reached');self.playback_controls(paused=False)
        self.phase('recorded-stop-menu-requested');self.navigate(213,'SofaTVControls.xml');self.key('ok');menu=self.wait_title('Playback options')
        selected=menu['controls']['900'].get('selected',0)
        for _ in range(abs(5-selected)):self.key('down' if selected<5 else 'up')
        labels=self.bridge.rpc('XBMC.GetInfoLabels',{'labels':['Container(900).ListItem.Label']})
        assert labels.get('Container(900).ListItem.Label')=='Stop playback','Stop action is not selected.'
        properties=self.bridge.state().get('properties',{});recording_id=properties.get('current-recording','')
        assert recording_id==target_progress['id'],'Controls are targeting a different recording than the selected Continue item.'
        stop_position=self.seconds(self.player_properties().get('time',{}))
        self.phase('recorded-stop-control-requested',position_seconds=stop_position);self.key('ok')
        self.phase('recorded-stop-service-state-wait');self.bridge.wait(lambda s:not s.get('properties',{}).get('current-recording'),stable=2)
        self.phase('recorded-stop-player-wait');end=time.monotonic()+10
        while time.monotonic()<end and self.bridge.rpc('Player.GetActivePlayers'):time.sleep(.08)
        assert not self.bridge.rpc('Player.GetActivePlayers'),'Product Stop left a player active.'
        self.phase('recorded-stop-reached');self.home();after_stats=self.provider_stats()
        if before_stats is not None and after_stats is not None:
            assert after_stats['opened']==before_stats['opened'],'Local recording playback opened an extra provider stream.'
        prepared=json.loads((self.work/'prepare-result.json').read_text());database=Path(prepared['runtime'])/'userdata/addon_data/script.sofatv/catalog.sqlite'
        with sqlite3.connect(database) as db:
            row=db.execute('SELECT position,total FROM recording_library WHERE id=?',(recording_id,)).fetchone()
        assert row and row[0]>0 and row[1]>0 and abs(row[0]-stop_position)<=5 and abs(row[1]-total)<=2.5,'Product Stop did not preserve the actual recording resume position.'
        assert self.count_timers()==self.before,'Playback changed scheduled recording entries.'
        self.phase('recorded-complete',resume_position_seconds=row[0])
        return {'entry_route':'Home Continue Watching via basic remote','controls_opened_via':'product RunScript command; physical CEC mapping not tested',
                'recording_id':target_progress['id'],'initial_resume_target_seconds':round(expected,3),'initial_resume_target_reached':True,
                'recording_timeline_total_seconds':round(total,3),'native_can_seek':True,'pause_speed_zero':True,'more_cancel_preserved_pause':True,
                'seek_delta_seconds':delta,'seek_target_reached':True,'resume_speed_one':True,'product_stop_cleared_player':True,'durable_resume_position':round(row[0],3),
                'extra_provider_connections':after_stats['opened']-before_stats['opened'] if before_stats is not None and after_stats is not None else 'not_measured',
                'physical_cec_tested':False}
    def guide(self):
        state=self.open_nav(403,'guide',1000);first=state['focus']
        self.capture('guide');self.key('down');self.key('up')
        state=self.bridge.state([1000]);self.visible_focus(state);assert state['focus']==first,'Guide vertical navigation lost its selected time.'
        self.key('ok');details=self.bridge.wait(lambda s:s.get('screen')=='SofaTVDetails.xml' and s.get('focus')==510 and s['controls'].get('510',{}).get('visible'),controls=[510],stable=2)
        self.visible_focus(details);self.capture('programme');self.key('back')
        restored=self.bridge.wait(lambda s:s.get('screen')=='SofaTVGuide.xml' and s.get('focus')==first,controls=[first],stable=2);assert restored['focus']==first,'Programme Back lost guide focus.'
        self.key('back');home=self.bridge.wait(lambda s:s['window_id']==self.windows['home']);assert home['focus']==403,'Guide Back lost Home navigation focus.'
        return {'details_back_restored_selection':True,'up_down_retained_time':True,'home_focus_restored':True}
    def library(self):
        state=self.open_nav(409,'library',900);selected=state['focus']
        self.capture('library');self.key('ok')
        time.sleep(.12);opened=self.bridge.state([900,713]);self.visible_focus(opened)
        grouped=opened['window_id']==self.windows['library'] and opened['controls'].get('713',{}).get('visible')
        self.capture('library-group' if grouped else 'library-actions')
        if not grouped:
            self.key('back');self.bridge.wait(lambda s:s['window_id']==self.windows['library'])
        self.navigate(600,'SofaTVLibrary.xml');self.key('ok')
        menu=self.bridge.wait(lambda s:s.get('screen')=='SofaTVMenu.xml' and s.get('focus')==900 and s['controls'].get('900',{}).get('size',0)>0,controls=[900,901],stable=2);self.visible_focus(menu)
        self.key('down');self.key('up');self.key('back')
        restored=self.bridge.wait(lambda s:s.get('screen')=='SofaTVLibrary.xml' and s.get('focus')==600,controls=[900,713],stable=2)
        if grouped:
            assert restored['controls']['713']['visible'],'Cancelling More lost series context.'
            self.key('back');restored=self.bridge.wait(lambda s:(
                s.get('screen')=='SofaTVLibrary.xml' and s['window_id']==self.windows['library']
                and s.get('dialog_id') in (0,9999) and s.get('focus')==selected
                and s.get('focus_visible') is True and s.get('focus_enabled') is True
                and s['controls'].get('713',{}).get('visible') is False
                and s['controls'].get('900',{}).get('selected')==0),controls=[900,713],stable=2)
        assert restored['controls']['900'].get('selected')==0,'Library Back lost the selected row.'
        assert restored['focus']==(selected if grouped else 600),'Library Back lost its invoking control or group selection.'
        assert self.count_timers()==self.before,'Cancelled library flow changed recording entries.'
        self.key('back');self.home()
        return {'group_or_action_back_restored_row':True,'cancelled_actions_kept_timers':True,'series_group_opened':grouped}
    def timer_rows(self):
        prepared=json.loads((self.work/'prepare-result.json').read_text());p=Path(prepared['runtime'])/'userdata/addon_data/script.sofatv/catalog.sqlite'
        with sqlite3.connect(p) as db:
            db.row_factory=sqlite3.Row
            return [dict(row) for row in db.execute('SELECT id,title,channel_id,state,event_start,event_stop FROM recordings')]
    def wait_title(self,title):
        return self.bridge.wait(lambda s:s.get('screen')=='SofaTVMenu.xml' and s.get('focus')==900 and s['controls'].get('301',{}).get('label')==title and s['controls'].get('900',{}).get('size',0)>0 and s['controls'].get('900',{}).get('selected',-1)>=0,controls=[301,900,901],stable=2)
    def future_programme_steps(self,state):
        row=(state['focus']-1000)//20;column=(state['focus']-1000)%20
        labels=self.bridge.state([320,470+row])['controls']
        name=re.sub(r'\[[^\]]+\]','',labels[str(470+row)]['label'])
        hour,minute=(int(v) for v in labels['320']['label'].split(':')[:2])
        now=time.time();clock=dt.datetime.fromtimestamp(now).replace(hour=hour,minute=minute,second=0,microsecond=0)
        base=clock.timestamp()
        if base>now+3*3600:base-=86400
        elif base<now-3*3600:base+=86400
        prepared=json.loads((self.work/'prepare-result.json').read_text());database=Path(prepared['runtime'])/'userdata/addon_data/script.sofatv/catalog.sqlite'
        existing=self.timer_rows()
        with sqlite3.connect(database) as db:
            db.row_factory=sqlite3.Row
            channel=db.execute('SELECT * FROM channels WHERE name=? ORDER BY num LIMIT 1',(name,)).fetchone()
            if not channel:raise AssertionError('Synthetic guide channel could not be identified.')
            programmes=list(db.execute('SELECT start,stop FROM programmes WHERE channel=? AND stop>? ORDER BY start LIMIT 48',(channel['epg_id'],int(base))))
        for index,programme in enumerate(programmes):
            if index<=column or programme['start']<now+1800:continue
            duplicate=any(r['channel_id']==channel['id'] and r['event_start']==programme['start'] and r['event_stop']==programme['stop'] for r in existing)
            conflict=any(r['state']=='scheduled' and r['event_start']<programme['stop'] and r['event_stop']>programme['start'] for r in existing)
            if not duplicate and not conflict:return index-column,programme['start'],programme['stop']
        raise AssertionError('No unused, non-imminent synthetic programme remained for this repeatable scheduling journey.')
    def scheduling(self):
        before={row['id'] for row in self.timer_rows()}
        state=self.open_nav(403,'guide',1000);steps,wanted_start,wanted_stop=self.future_programme_steps(state)
        for _ in range(steps):self.key('right')
        self.key('ok')
        self.bridge.wait(lambda s:s.get('screen')=='SofaTVDetails.xml' and s.get('focus')==510 and s['controls'].get('511',{}).get('visible'),controls=[511],stable=2)
        self.navigate(511,'SofaTVDetails.xml');self.key('ok');self.wait_title('Extra recording time')
        self.key('back')
        self.bridge.wait(lambda s:s.get('screen')=='SofaTVDetails.xml' and s.get('focus')==511 and s['controls'].get('511',{}).get('visible'),controls=[511],stable=2)
        assert {row['id'] for row in self.timer_rows()}==before,'Cancelling padding created a timer.'
        self.key('ok');self.wait_title('Extra recording time');self.key('up');self.key('ok')
        confirmation=self.wait_title('Schedule recording?')
        assert confirmation['controls']['900'].get('selected')==0,'Confirmation did not default to Cancel.'
        self.capture('schedule-review');self.key('down');self.key('ok')
        self.bridge.wait(lambda s:s['window_id']==self.windows['guide'])
        rows=self.timer_rows();created=[row for row in rows if row['id'] not in before]
        assert len(created)==1 and created[0]['state']=='scheduled' and created[0]['event_start']==wanted_start and created[0]['event_stop']==wanted_stop,'Exactly one intended future timer was not created.'
        self.key('back');self.home();self.open_nav(409,'library',900)
        self.navigate(701,'SofaTVLibrary.xml');self.key('ok')
        self.bridge.wait(lambda s:s.get('screen')=='SofaTVLibrary.xml' and s['focus']==900,controls=[900],stable=2)
        upcoming=sorted((row for row in self.timer_rows() if row['state']=='scheduled'),key=lambda row:row['event_start'])
        index=next(i for i,row in enumerate(upcoming) if row['id']==created[0]['id'])
        if index>=200:raise AssertionError('Synthetic timer fell outside the bounded Upcoming page.')
        selected=self.bridge.state([900])['controls']['900'].get('selected',-1)
        if selected<0:raise AssertionError('Upcoming list has no selected row.')
        for _ in range(abs(index-selected)):self.key('down' if index>selected else 'up')
        self.bridge.wait(lambda s:s['controls'].get('900',{}).get('selected')==index,controls=[900],stable=2)
        labels=self.bridge.rpc('XBMC.GetInfoLabels',{'labels':['Container(900).ListItem.Label','Container(900).ListItem.Label2']})
        wanted_stamp=time.strftime('%a %d %b · %H:%M',time.localtime(created[0]['event_start']))
        assert labels.get('Container(900).ListItem.Label')==created[0]['title'] and wanted_stamp in labels.get('Container(900).ListItem.Label2',''),'Upcoming selection is not the exact synthetic timer to cancel.'
        self.capture('upcoming');self.navigate(609,'SofaTVLibrary.xml')
        labels=self.bridge.rpc('XBMC.GetInfoLabels',{'labels':['Container(900).ListItem.Label','Container(900).ListItem.Label2']})
        assert labels.get('Container(900).ListItem.Label')==created[0]['title'] and wanted_stamp in labels.get('Container(900).ListItem.Label2',''),'Action navigation changed the timer selected for cancellation.'
        self.key('ok')
        confirmation=self.wait_title('Cancel recording?')
        assert confirmation['controls']['900'].get('selected')==0,'Cancellation did not default to keep the timer.'
        self.key('back');self.bridge.wait(lambda s:s['window_id']==self.windows['library'])
        assert next(row for row in self.timer_rows() if row['id']==created[0]['id'])['state']=='scheduled','Declining cancellation changed the timer.'
        self.navigate(609,'SofaTVLibrary.xml')
        labels=self.bridge.rpc('XBMC.GetInfoLabels',{'labels':['Container(900).ListItem.Label','Container(900).ListItem.Label2']})
        assert labels.get('Container(900).ListItem.Label')==created[0]['title'] and wanted_stamp in labels.get('Container(900).ListItem.Label2',''),'Repeated Cancel targeted a different synthetic timer.'
        self.key('ok');self.wait_title('Cancel recording?');self.key('down');self.key('ok')
        self.bridge.wait(lambda s:s['window_id']==self.windows['library'])
        assert next(row for row in self.timer_rows() if row['id']==created[0]['id'])['state']=='cancelled','Confirmed timer cancellation failed.'
        self.before=self.count_timers();self.key('back');self.home()
        return {'padding_cancel_saved_nothing':True,'confirmation_defaulted_to_cancel':True,'one_future_timer_created':True,
                'declining_cancel_preserved_timer':True,'confirmed_cancel_changed_only_synthetic_timer':True}
    def settings(self):
        state=self.open_nav(405,'settings',900);self.capture('settings')
        first=state['controls']['900'].get('selected',0);self.key('down');self.key('up');self.key('back')
        state=self.bridge.wait(lambda s:s['window_id']==self.windows['home']);assert state['focus']==405,'Settings Back lost Home focus.'
        assert self.count_timers()==self.before
        return {'branded_menu_remote_navigation':True,'cancel_kept_timers':True,'home_focus_restored':True}
    def select_menu_label(self,title,wanted,prefix=False):
        """Select by native label: Container.Position is not an absolute row."""
        state=self.wait_title(title);limit=min(64,int(state['controls']['900']['size'])+2)
        matches=lambda value:value.startswith(wanted) if prefix else value==wanted
        for direction in ('down','up'):
            seen=set()
            for _ in range(limit):
                state=self.wait_title(title)
                label=state['controls']['900'].get('selected_label','')
                if matches(label):self.key('ok');return label
                if label in seen:break
                seen.add(label);self.key(direction)
        raise AssertionError('Native menu item was not reachable: '+wanted)
    def accessibility_toggle(self,label):
        self.open_nav(405,'settings',900)
        self.select_menu_label('Settings','Accessibility and startup')
        return self.select_menu_label('Accessibility and startup',label,prefix=True)
    def apply_theme(self):
        # Reseeding a profile resets prefs independently of Kodi's current
        # font. Synchronize those prefs first, without changing native fonts.
        if self.fixture['scenario']=='first-run':
            self.bridge.builtin('RunScript(script.sofatv)')
            self.bridge.wait(lambda s:s.get('screen')=='SofaTV.xml' and s.get('setup')=='true' and s.get('focus') in (411,406),stable=2)
        else:self.home()
        native=self.bridge.request({'op':'theme'})
        wanted_large=self.theme in ('large','large-contrast');wanted_contrast=self.theme in ('contrast','large-contrast')
        toggles=[]
        if self.fixture['scenario']=='first-run':
            assert native['large']==wanted_large and native['contrast']==wanted_contrast,'Prepare the first-run profile with the requested --theme before starting Kodi.'
            return {'native_font':native['font'],'product_toggles':[], 'scope':'Cold-start first-run rendering; no runtime font transition exercised.'}
        if native['large']!=wanted_large:
            self.phase('product-font-toggle-start')
            self.accessibility_toggle('Larger text:')
            wanted_font='SofaLarge' if wanted_large else 'Default';deadline=time.monotonic()+20;settled=None
            while time.monotonic()<deadline:
                value=self.bridge.rpc('Settings.GetSettingValue',{'setting':'lookandfeel.font'})
                state=self.bridge.state([1100,1101,1102,1103])
                ready=(value.get('value')==wanted_font and state.get('screen')=='SofaTV.xml' and state.get('focus')==405 and
                    all(state['controls'].get(str(i),{}).get('size',0)>=1 for i in (1100,1101,1102,1103)))
                if ready:
                    self.visible_focus(state)
                    if settled is None:settled=time.monotonic()
                    if time.monotonic()-settled>=1:break
                else:settled=None
                time.sleep(.1)
            else:raise AssertionError('Product font change did not return to a stable initialized Home with Settings focus.')
            toggles.append('larger_text');self.phase('product-font-toggle-settled')
        if native['contrast']!=wanted_contrast:
            self.accessibility_toggle('High contrast focus:');toggles.append('high_contrast')
            self.bridge.wait(lambda s:s.get('screen')=='SofaTV.xml' and s.get('focus')==405,stable=2)
        actual=self.bridge.request({'op':'theme'})
        assert actual['large']==wanted_large and actual['contrast']==wanted_contrast,'Product accessibility state differs from the requested theme.'
        self.home()
        return {'native_font':actual['font'],'product_toggles':toggles,
                'scope':'Actual product Accessibility toggles' if toggles else 'Already active theme; no runtime transition exercised.'}
    def status_recovery(self):
        self.home();self.navigate(421,'SofaTV.xml');self.key('ok')
        state=self.wait_title('Status & recovery');self.visible_focus(state)
        assert state['controls']['900'].get('selected')==0,'Status did not default to its non-mutating Back action.'
        self.capture('status')
        for _ in range(3):self.key('down')
        self.capture('storage-status');self.key('back')
        restored=self.bridge.wait(lambda s:s.get('screen')=='SofaTV.xml' and s.get('focus')==421,controls=[421],stable=2)
        self.visible_focus(restored);assert self.count_timers()==self.before
        return {'status_and_storage_details_reachable':True,'default_action_non_mutating':True,'back_restored_invoking_control':True}
    def focus_stress(self):
        self.home();self.navigate(412,'SofaTV.xml');order=[401,403,409,404,419,405,412]
        for _ in range(3):
            for expected in order:
                begin=time.monotonic();self.key('right',.01)
                state=self.bridge.wait(lambda s:s['focus']==expected,timeout=2)
                self.visible_focus(state);self.samples.append((time.monotonic()-begin)*1000)
        return {'right_key_focus_transitions':len(order)*3,'hidden_or_disabled_focus':0}
    def run(self):
        result={'format':1,'scenario':self.fixture['scenario'],'theme':self.theme,'synthetic_only':True,
                'runtime':'isolated desktop Kodi','hardware_boot_tested':False,'physical_qa':'not_run',
                'seven_day_soak':'not_run','performance_targets_are_pi_release_gates_not_desktop_claims':True}
        failed=False
        try:
            self.record('product-accessibility-theme',self.apply_theme)
            if self.fixture['scenario']=='first-run':self.record('first-run-checklist-back',self.onboarding)
            else:
                self.record('dashboard',self.dashboard)
                if self.fixture['channels']>0:self.record('live-browser-back',self.live_browser)
                if self.fixture['scenario']!='empty':self.record('guide-programme-back',self.guide)
                if self.fixture['recordings']>0:self.record('recording-library-cancel-back',self.library)
                if self.fixture['recordings']>2 and self.fixture.get('media_playback_available'):self.record('recording-playback-controls',self.recording_playback)
                if self.fixture['scenario'] in ('standard','longtext'):self.record('guide-schedule-review-cancel',self.scheduling)
                self.record('settings-cancel-back',self.settings)
                self.record('status-recovery-back',self.status_recovery)
                self.record('remote-focus-stress',self.focus_stress)
        except Exception:failed=True
        result.update(status='failed' if failed else 'passed',checks=self.checks,screenshots=self.shots,
            phase_events=self.phase_events,media_target=self.media_target,last_phase=self.phase_events[-1]['phase'] if self.phase_events else None,
            visual_review_required=any(s['visual_status']!='passed' for s in self.shots),
            performance={'metric':'JSON-RPC/file-bridge input to native focus-state acknowledgement; includes QA transport overhead, not TV pixel latency',
              'samples':len(self.samples),'median_ms':round(statistics.median(self.samples),2) if self.samples else None,
              'p95_ms':round(percentile(self.samples,.95),2) if self.samples else None})
        if self.phase_events:atomic(self.output/('phases-'+self.theme+'-'+self.fixture['scenario']+'.json'),{'status':result['status'],'last_phase':self.phase_events[-1]['phase'],'events':self.phase_events,'media_target':self.media_target,'synthetic_only':True})
        atomic(self.output/('journey-'+self.theme+'-'+self.fixture['scenario']+'.json'),result)
        return result


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--work',required=True);p.add_argument('--output',required=True)
    p.add_argument('--theme',choices=('normal','large','contrast','large-contrast'),default='normal');p.add_argument('--baseline');a=p.parse_args()
    result=Journey(a.work,a.output,a.theme,a.baseline).run();print(json.dumps(result,indent=2));raise SystemExit(0 if result['status']=='passed' else 1)
