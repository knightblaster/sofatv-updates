"""TEST ONLY. Installed outside release add-ons by tools/qa/prepare.py."""
from pathlib import Path
import json,os,re,threading,time,sys,xml.etree.ElementTree as ET
import xbmc,xbmcgui,xbmcvfs

work=Path(os.environ.get('SOFATV_QA_WORK','')).resolve()
try:
    value=json.loads((work/'.sofatv-qa-work.json').read_text())
    if value.get('purpose')!='SofaTV isolated UI QA' or value.get('format')!=1:raise ValueError()
except (ValueError,OSError):
    raise SystemExit('An isolated QA work marker is required.')
requests=work/'requests';responses=work/'responses'
requests.mkdir(exist_ok=True,mode=0o700);responses.mkdir(exist_ok=True,mode=0o700)
monitor=xbmc.Monitor();slots=threading.BoundedSemaphore(4)
xml_cache={}


def visible_conditions(root):
    result={}
    def visit(node,parents):
        current=parents+[v.text for v in node.findall('visible') if v.text]
        if node.tag=='control' and (node.get('id') or '').isdecimal():result[int(node.get('id'))]=current
        for child in node:
            if child.tag in ('control','controls'):visit(child,current)
    visit(root,[])
    return result


def current_xml(info):
    probes=(('SofaTVMenu.xml',901),('SofaTVControls.xml',201),('SofaTVDetails.xml',510),
            ('SofaTVBrowse.xml',790),('SofaTVLibrary.xml',700),('SofaTVGuide.xml',3001),('SofaTV.xml',1250))
    for name,ident in probes:
        if info.get('Control.GetLabel('+str(ident)+')',''):return name
    return None


def state(ids):
    raw=json.loads(xbmc.executeJSONRPC(json.dumps({'jsonrpc':'2.0','id':1,'method':'GUI.GetProperties',
        'params':{'properties':['currentwindow','currentcontrol']}}))).get('result',{})
    wid=raw.get('currentwindow',{}).get('id',0)
    ids=[v for v in ids[:200] if isinstance(v,int) and 1<=v<=999999]
    labels=['System.CurrentControlId','Window.Property(sofatv.section)','Window.Property(sofatv.setup)','Window.Property(sofatv.loading)']
    labels.extend('Control.GetLabel('+str(v)+')' for v in (901,201,510,790,700,3001,1250))
    property_keys=('configured','running','status','current-channel','current-recording','buffer-status','playback-timeline','high_contrast')
    labels.extend('Window(Home).Property(sofatv.'+key+')' for key in property_keys)
    def control_labels(ident):
        return ('Control.GetLabel('+str(ident)+')','Container('+str(ident)+').NumItems',
                'Container('+str(ident)+').Position','Container('+str(ident)+').CurrentItem',
                'Container('+str(ident)+').ListItem.Label')
    for ident in ids:labels.extend(control_labels(ident))
    def get_info(names):
        return json.loads(xbmc.executeJSONRPC(json.dumps({'jsonrpc':'2.0','id':1,'method':'XBMC.GetInfoLabels',
            'params':{'labels':list(dict.fromkeys(names))}}))).get('result',{})
    info=get_info(labels)
    try:focus=int(info.get('System.CurrentControlId','0'))
    except ValueError:focus=0
    if focus and focus not in ids:
        ids.append(focus);info.update(get_info(control_labels(focus)))
    filename=current_xml(info);conditions={}
    if filename:
        app=Path(xbmcvfs.translatePath('special://home/addons/script.sofatv'))
        try:
            path=app/'resources/skins/Default/1080i'/filename;stamp=path.stat().st_mtime_ns
            cached=xml_cache.get(filename)
            if not cached or cached[0]!=stamp:
                cached=(stamp,visible_conditions(ET.parse(path).getroot()));xml_cache[filename]=cached
            conditions=cached[1]
        except (OSError,ET.ParseError):pass
    if conditions:
        names=['Control.HasFocus('+str(ident)+')' for ident in conditions]
        flags=json.loads(xbmc.executeJSONRPC(json.dumps({'jsonrpc':'2.0','id':1,'method':'XBMC.GetInfoBooleans',
            'params':{'booleans':names}}))).get('result',{})
        focused=[ident for ident in conditions if flags.get('Control.HasFocus('+str(ident)+')') is True]
        if focused:focus=focused[0]
    if focus and focus not in ids:
        ids.append(focus);info.update(get_info(control_labels(focus)))
    result={'window_id':wid,'dialog_id':xbmcgui.getCurrentWindowDialogId(),
            'window_topmost_modal':xbmc.getCondVisibility('Window.IsDialogTopMost('+str(wid)+')'),
            'window_label':raw.get('currentwindow',{}).get('label',''),
            'screen':filename,'focus':focus,'focus_label':raw.get('currentcontrol',{}).get('label',''),
            'selected_label':info.get('Container('+str(focus)+').ListItem.Label',''),
            'section':info.get('Window.Property(sofatv.section)',''),'setup':info.get('Window.Property(sofatv.setup)',''),'loading':info.get('Window.Property(sofatv.loading)',''),
            'controls':{},'properties':{key:info.get('Window(Home).Property(sofatv.'+key+')','') for key in property_keys}}
    for ident in ids:
        own_visible=xbmc.getCondVisibility('Control.IsVisible('+str(ident)+')')
        ancestor_visible=all(xbmc.getCondVisibility(condition) for condition in conditions.get(ident,[]))
        entry={'visible':own_visible and ancestor_visible,'own_visible':own_visible,'ancestor_visible':ancestor_visible,
               'enabled':xbmc.getCondVisibility('Control.IsEnabled('+str(ident)+')'),
               'label':info.get('Control.GetLabel('+str(ident)+')','')}
        if filename and ident not in conditions:entry['missing']=True
        size=info.get('Container('+str(ident)+').NumItems','')
        position=info.get('Container('+str(ident)+').Position','')
        current=info.get('Container('+str(ident)+').CurrentItem','')
        if size.isdecimal():entry['size']=int(size)
        # SofaTV uses plain lists without Kodi's special parent-folder row.
        # CurrentItem is the absolute one-based item; Position is only its
        # viewport cursor and stops increasing when the list scrolls.
        if current.isdecimal():entry['selected']=int(current)-1
        if position.lstrip('-').isdecimal():entry['selected_viewport_position']=int(position)
        entry['selected_label']=info.get('Container('+str(ident)+').ListItem.Label','')
        result['controls'][str(ident)]=entry
    if focus:
        result['focus_visible']=result['controls'][str(focus)]['visible']
        result['focus_enabled']=result['controls'][str(focus)]['enabled']
    return result


def metrics():
    data={'pid':os.getpid(),'rss_mib':None,'threads':None,'temperature_c':None,'temperature_subject':'desktop host, not Pi'}
    try:
        status={line.split(':',1)[0]:line.split(':',1)[1].strip() for line in Path('/proc/self/status').read_text().splitlines() if ':' in line}
        data['rss_mib']=round(int(status['VmRSS'].split()[0])/1024,3);data['threads']=int(status['Threads'])
    except (OSError,ValueError,KeyError):pass
    temperatures=[]
    for path in list(Path('/sys/class/thermal').glob('thermal_zone*/temp'))[:16]:
        try:
            value=float(path.read_text())/1000
            if 0<value<150:temperatures.append(value)
        except (ValueError,OSError):pass
    if temperatures:data['temperature_c']=max(temperatures)
    return data


def thread_stacks():
    # Diagnostic operation deliberately has no Kodi GUI/player calls and never
    # serializes frame locals, arguments, source lines or full filesystem paths.
    threads=[]
    for ident,frame in list(sys._current_frames().items())[:128]:
        chain=[]
        while frame is not None and len(chain)<64:
            chain.append({'file':Path(frame.f_code.co_filename).name[:160],
                          'function':frame.f_code.co_name[:120],'line':int(frame.f_lineno)})
            frame=frame.f_back
        threads.append({'id':ident,'stack':chain})
    return {'threads':threads,'locals_included':False,'scope':'Test-only Python stack locations; no account or playback values.'}


def execute(value,release_slot=True):
    ident=value['id'];command=value['command']
    result=None;error=None
    try:
        op=command.get('op')
        if op=='rpc':
            result=json.loads(xbmc.executeJSONRPC(json.dumps({'jsonrpc':'2.0','id':1,
                'method':command['method'],'params':command.get('params',{})})))
        elif op=='builtin':
            text=command['value']
            if not isinstance(text,str) or len(text)>2000:raise ValueError()
            xbmc.executebuiltin(text,False);result={'queued':True}
        elif op=='state':result=state(command.get('controls',[]))
        elif op=='metrics':result=metrics()
        elif op=='stacks':result=thread_stacks()
        elif op=='capture':
            path=(work/'screenshots'/command['name']).resolve()
            if path.parent!=work/'screenshots' or path.suffix!='.png' or any(c in str(path) for c in '\n\r(),'):raise ValueError()
            path.parent.mkdir(exist_ok=True,mode=0o700)
            xbmc.executebuiltin('TakeScreenshot('+str(path)+')',False);result={'path':str(path)}
        elif op=='theme':
            # Only align the synthetic preferences with the running native
            # state. Font changes must use the product Accessibility menu:
            # replacing fonts while a WindowXML callback is alive is unsafe.
            if 'large' in command or 'contrast' in command:raise ValueError('Use product accessibility controls.')
            app=Path(xbmcvfs.translatePath('special://home/addons/script.sofatv'))
            import sys
            sys.path.insert(0,str(app))
            from resources.lib.core import Store
            from resources.lib.experience import Experience
            store=Store(xbmcvfs.translatePath('special://profile/addon_data/script.sofatv'))
            native=json.loads(xbmc.executeJSONRPC(json.dumps({'jsonrpc':'2.0','id':1,'method':'Settings.GetSettingValue',
                 'params':{'setting':'lookandfeel.font'}})))
            font=native.get('result',{}).get('value')
            if font not in ('Default','SofaLarge'):raise ValueError('Unsupported QA font.')
            large=font=='SofaLarge';contrast=xbmcgui.Window(10000).getProperty('sofatv.high_contrast')=='true'
            Experience(store).set_prefs(large_text=large,high_contrast=contrast)
            result={'font':font,'large':large,'contrast':contrast,'native_font_changed':False}
        else:raise ValueError()
    except Exception as exc:error=type(exc).__name__
    try:
        # Keep random response names out of pathlib's interned path components.
        # The tested CPython 3.12 runtime makes those strings immortal.
        temporary=os.path.join(os.fspath(responses),'.'+ident+'.tmp')
        fd=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600)
        with os.fdopen(fd,'w') as output:json.dump({'id':ident,'result':result,'error':error},output)
        os.replace(temporary,os.path.join(os.fspath(responses),ident+'.json'))
    finally:
        if release_slot:slots.release()


while not monitor.waitForAbort(.025):
    # Read a bounded queue even when all GUI workers are occupied, so the pure
    # Python stacks operation can still answer while a JSON-RPC call is stuck.
    for path in sorted(requests.glob('qa-*.json'))[:32]:
        if not re.fullmatch(r'qa-[a-f0-9]{32}\.json',path.name) or path.is_symlink():continue
        acquired=False
        try:
            if path.stat().st_size>65536:raise ValueError()
            value=json.loads(path.read_text())
            if value.get('id')+'.json'!=path.name or not isinstance(value.get('command'),dict):raise ValueError()
            if value['command'].get('op')=='stacks':
                path.unlink();execute(value,release_slot=False);continue
            acquired=slots.acquire(blocking=False)
            if not acquired:continue
            path.unlink();threading.Thread(target=execute,args=(value,),daemon=True).start()
        except Exception:
            path.unlink(missing_ok=True)
            if acquired:slots.release()
