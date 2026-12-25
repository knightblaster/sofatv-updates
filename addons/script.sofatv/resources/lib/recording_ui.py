import datetime as dt
import time
import xbmc
import xbmcgui
from .recording import Timers, RecordingError, ACTIVE
from .cloud import Cloud, CloudError
from .update_policy import UpdatePolicy
import xbmcaddon
from .ui_dialogs import select,confirm
from .tv_inputs import pick_datetime
from .experience import Experience


def local_stamp(stamp):
    return time.strftime('%a %d %b, %H:%M',time.localtime(stamp))


def keyboard(value, title):
    prompt=xbmc.Keyboard(value,title);prompt.doModal()
    return prompt.getText() if prompt.isConfirmed() else None


def message(title,text):
    select(title,['Back'],description=str(text))


def choose_channel(store,current=None):
    """Cached, bounded channel pages; no provider/network call on the GUI."""
    offset=0;query='';experience=Experience(store)
    while True:
        rows=experience.channels(search=query,offset=offset,limit=201);more=len(rows)>200;rows=rows[:200]
        labels=['Search channels…']+[str(row['num'])+' · '+row['name'] for row in rows]
        actions=['search']+[row for row in rows]
        if offset:labels.append('← Previous channels');actions.append('previous')
        if more:labels.append('More channels →');actions.append('next')
        if not rows:labels.append('No channels found');actions.append('empty')
        chosen=select('Choose a recording channel',labels,preselect=next((i+1 for i,row in enumerate(rows) if current and row['id']==current['id']),1 if rows else 0),
                      description='Choose a channel from this box’s cached list. Back cancels.')
        if chosen<0:return None
        value=actions[chosen]
        if isinstance(value,dict):return value
        if value=='previous':offset=max(0,offset-200)
        elif value=='next':offset+=200
        elif value=='search':
            value=keyboard(query,'Find a channel')
            if value is not None:query=value.strip();offset=0


def schedule(window, guide=True):
    channel=window.selected() or choose_channel(window.store)
    if not channel:return
    if guide:
        programmes=window.store.programmes(channel['epg_id'],limit=1000)
        if not programmes:
            message('Programme guide','No upcoming guide entries are available for this channel. Use a manual timer instead.');return
        selected=select('Choose a programme to record',[local_stamp(p['start'])+'  '+p['title'] for p in programmes])
        if selected<0:return
        programme=programmes[selected]
    else:
        first=pick_datetime('Recording starts',time.time()+300)
        if first is None:return
        last=pick_datetime('Recording ends',first+2*3600)
        if last is None:return
        title=channel['name']
        chosen=select('Manual recording title',['Use '+title,'Change the title'],description=local_stamp(first)+' – '+local_stamp(last))
        if chosen<0:return
        if chosen==1:
            title=keyboard(title,'Recording title')
            if title is None:return
        programme={'title':title,'start':first,'stop':last}
    from .ui_screens import schedule_programme
    schedule_programme(window.store,channel,programme)


def show_recordings(window):
    from .ui_screens import show_library
    show_library(window.store,window.selected(),owner=window)


def recording_settings(store):
    from .library import Library
    timers=Timers(store);cloud=Cloud(store,timers);library=Library(store,timers,cloud)
    capacity=library.capacity();options=timers.options()
    free=capacity.get('free_bytes',0)/1024**3
    hours=capacity.get('estimated_hours',0)
    choices=['Recording folder: '+(options['folder'] or 'Choose a USB / SSD folder'),
             'Provider connections allocated to this box: '+str(options['connections']),
             'Storage: %.1f GiB free · about %.1f hours at 10 Mb/s'%(free,hours),
             'Remove old watched local copies · verified cloud only']
    selected=select('Recording storage',choices)
    try:
        if selected==0:
            folder=xbmcgui.Dialog().browseSingle(0,'Choose a folder on your USB / SSD recording drive','files','',False,False,options['folder'] or '/var/media/')
            if folder:timers.set_folder(folder);xbmcgui.Dialog().notification('SofaTV','Recording folder selected')
        elif selected==1:
            chosen=select('Connections your provider permits',['1','2','3','4'],preselect=options['connections']-1)
            if chosen>=0:
                timers.set_connections(chosen+1)
                message('Connection budget',
                    'This limit applies to this box. Allocate your subscription’s total across both TVs and other devices. Recording takes priority over live viewing when no spare connection remains.')
        elif selected==2:
            message('Recording storage',
                '%.1f GiB free · approximately %.1f hours at 10 Mb/s.[CR]Actual bitrate and padding change capacity.[CR][CR]FAT32 has a 4 GB file limit. SofaTV records bounded segments and does not format drives.[CR]Keep enough space for events, padding and the live buffer.'%(free,hours))
        elif selected==3:
            chosen=select('Minimum age',['7 days','14 days','30 days','90 days'])
            if chosen>=0 and confirm('Remove old local copies?',
                'Only watched recordings older than this age with verified pCloud copies are eligible. Keep-forever recordings and cloud copies are kept. Local deletion cannot be undone.'):
                if xbmcgui.Window(10000).getProperty('sofatv.current-recording'):
                    message('Stop playback first','Stop recording playback before cleaning up local copies.');return
                result=library.cleanup((7,14,30,90)[chosen],cloud_verified_only=True,watched_only=True)
                message('Storage cleanup',str(result)+'[CR]Cloud copies were kept.')
    except (RecordingError,OSError,ValueError) as exc:
        message('Recording storage',str(exc) if isinstance(exc,RecordingError) else 'Check the selected drive or setting.')


def show_updates(window, updates):
    staged=updates.staged()
    policy=UpdatePolicy(window.store,xbmcaddon.Addon().getAddonInfo('version'))
    maintenance=policy.maintenance()
    hours='Any time' if maintenance is None else 'Needs attention' if maintenance.get('invalid') else '%02d:00–%02d:00'%(maintenance['start'],maintenance['end'])
    choices=['Check and download updates','Install downloaded update'+(' · '+staged['version'] if staged else ' · None available'),
             'GitHub repository: '+(updates.repo() or 'Not configured'),
             'Restore previous app version',
             'Install automatically when idle: '+('On' if policy.auto_install_enabled() else 'Off'),
             'Release channel: '+updates.channel().capitalize(),
             'Automatic-update hours: '+hours,'System / firmware updates']
    selected=select('Software updates',choices,description='SofaTV 2.0 RC1 · app '+xbmcaddon.Addon().getAddonInfo('version')+' · '+window.store.meta('update_status','Ready')+'[CR]Release candidate · Raspberry Pi qualification required before production use.')
    if selected==0:
        window.store.command('check-update')
        xbmcgui.Dialog().notification('SofaTV','Checking GitHub in the background')
    elif selected==1:
        if not staged:
            message('No update is ready','Choose Check and download updates first. Only a verified newer package can be installed.');return
        if confirm('Install downloaded update?','The app will restart. Active or imminent recordings block installation. Your account, timers and recordings are kept.'):
            window.store.command('install-update')
    elif selected==2:
        repository=keyboard(updates.repo(),'Public GitHub release repository: owner/name')
        if repository:
            from .ota import UpdateError
            try:updates.set_repo(repository.strip());window.store.command('check-update')
            except UpdateError as exc:message('Update source',str(exc))
    elif selected==3:
        if confirm('Restore previous app?','The app will restart using the saved previous version. Recordings and settings stay on the box.'):
            window.store.command('rollback-update')
    elif selected==4:
        enable=not policy.auto_install_enabled()
        if not enable or confirm('Automatic app updates?',
            'Signed updates install when playback is stopped and no recording is active or due within ten minutes. The app restarts. Settings and USB recordings stay on the box.'):
            policy.set_auto_install(enable)
    elif selected==5:
        channel=select('Release channel',['Stable · qualified releases','Beta · release candidates'],preselect=1 if updates.channel()=='beta' else 0)
        if channel>=0 and (channel==0 or confirm('Enable beta releases?',
            'Beta builds include features still undergoing hardware validation. Signed updates and rollback remain required.')):
            updates.set_channel('stable' if channel==0 else 'beta');window.store.command('check-update')
    elif selected==7:show_system_updates(window)
    elif selected==6:
        choice=select('Automatic-update hours',['Any time when idle','Choose a local-time window'])
        if choice==0:policy.set_maintenance()
        elif choice==1:
            start=select('Start hour · box local time',['%02d:00'%i for i in range(24)],preselect=2)
            if start<0:return
            end=select('End hour · box local time',['%02d:00'%i for i in range(24)],preselect=5)
            if end>=0:
                try:policy.set_maintenance(start,end)
                except ValueError:message('Choose different hours','The start and end hours must differ. Playback and recordings still block installation.')


def show_cloud(window):
    cloud=Cloud(window.store,Timers(window.store));options=cloud.options()
    choices=['Link / relink pCloud with computer',
             ('Pause uploads' if options['enabled'] else 'Enable uploads'),
             'Retry pending uploads now','Disconnect pCloud']
    selected=select('pCloud · '+options['status'],choices)
    try:
        if selected==0:
            window.store.command('pair-cloud')
            window.setProperty('sofatv.setup','true')
            window.setFocusId(406)
            message('Link pCloud',
                'Use the pCloud linking tool on your computer.[CR]Enter this TV’s network address and the new six-digit setup code shown after closing this message.[CR]Finished recordings upload to SofaTV Recordings when idle. Keep your USB drive attached.')
        elif selected==1:
            cloud.set_enabled(not options['enabled'])
        elif selected==2:
            cloud.retry_now()
            xbmcgui.Dialog().notification('SofaTV','Uploads retry when playback and recordings are stopped.')
        elif selected==3 and confirm('Disconnect pCloud?',
                'Local recordings and cloud copies are kept. This removes the saved login from this box.'):
            cloud.disconnect()
    except CloudError as exc:
        message('pCloud',str(exc))


def show_system_updates(window):
    """Image status is read locally. Downloads and slot writes belong to service."""
    from .system_update import SystemUpdates
    state=SystemUpdates(window.store).status()
    current=str(state.get('version') or 'Unknown')
    slot=str(state.get('current_slot') or 'Not available')
    available=state.get('available') or ''
    if isinstance(available,dict):available=available.get('version','')
    restart_ready=bool(state.get('restart_ready'))
    install_label='Restart prepared system' if restart_ready else 'Install verified system update'
    labels=['Check for a system update',install_label+(' · '+str(available) if available else ''),
            'Restore previous system slot','About system updates']
    details=['Check the signed system release feed in the background. Existing playback and recordings continue.',
             'The inactive system slot is updated, then the box reboots. Active playback, recordings and transfers block installation.',
             'Reboot into the previous verified system slot. App settings and recording storage stay separate.',
             'System '+current+' · slot '+slot+'[CR]'+str(state.get('message',''))+'[CR][CR]Signed A/B image updates keep the previous slot for recovery. App updates are managed separately.']
    if restart_ready:details[1]='The verified system image is already written to the inactive slot. SofaTV will recheck it and restart when both TVs are idle. Keep power connected.'
    selected=select('System updates',labels,details=details,description=window.store.meta('system_update_status',str(state.get('message','Ready'))))
    if selected==0:
        window.store.command('check-system-update');xbmcgui.Dialog().notification('SofaTV','Checking system updates in the background')
    elif selected==1:
        if not state.get('can_install'):
            message('No system update ready',state.get('message') or 'Check for a signed update first. Installation requires the SofaTV A/B system image.');return
        title='Restart prepared system?' if restart_ready else 'Install system update?'
        review=('The verified system image is already written. SofaTV will recheck it before restarting. Both TVs must be idle, with no playback, active or imminent recordings, or transfers. Keep power connected.' if restart_ready else
                'The box will reboot after the verified image is written to its inactive slot. Keep power connected. Playback and active or imminent recordings block installation.')
        if confirm(title,review,yes_label='Restart when idle' if restart_ready else 'Install when idle'):
            window.store.command('install-system-update');xbmcgui.Dialog().notification('SofaTV','Prepared system restart queued' if restart_ready else 'System installation queued')
    elif selected==2:
        if not state.get('rollback_available'):
            message('No previous system slot','A previous verified system image is not available on this box.');return
        if confirm('Restore previous system?','The box will reboot into its previous verified system image. Recording storage stays on USB.',yes_label='Restore system'):
            window.store.command('rollback-system-update')
    elif selected==3:message('About system updates',details[3])
