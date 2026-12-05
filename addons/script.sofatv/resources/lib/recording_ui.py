import datetime as dt
import time
import xbmc
import xbmcgui
from .recording import Timers, RecordingError, ACTIVE
from .cloud import Cloud, CloudError
from .update_policy import UpdatePolicy
import xbmcaddon


def local_stamp(stamp):
    return time.strftime('%a %d %b, %H:%M',time.localtime(stamp))


def keyboard(value, title):
    prompt=xbmc.Keyboard(value,title);prompt.doModal()
    return prompt.getText() if prompt.isConfirmed() else None


def schedule(window, guide=True):
    timers=Timers(window.store);channel=window.selected()
    if not channel:
        xbmcgui.Dialog().ok('Choose a channel','Highlight a channel first, then open Recordings.');return
    if guide:
        programmes=window.store.programmes(channel['epg_id'],limit=1000)
        if not programmes:
            xbmcgui.Dialog().ok('Programme guide','No upcoming guide entries are available for this channel. Use a manual timer instead.');return
        selected=xbmcgui.Dialog().select('Choose a programme to record',
            [local_stamp(p['start'])+'  '+p['title'] for p in programmes])
        if selected<0:return
        programme=programmes[selected]
        title,start,stop=programme['title'],programme['start'],programme['stop']
    else:
        title=keyboard(channel['name'],'Recording title')
        if title is None:return
        first=keyboard(time.strftime('%Y-%m-%d %H:%M',time.localtime(time.time()+300)),
                       'Start: YYYY-MM-DD HH:MM (box local time)')
        if first is None:return
        try:
            start=int(dt.datetime.strptime(first,'%Y-%m-%d %H:%M').astimezone().timestamp())
        except ValueError:
            xbmcgui.Dialog().ok('Check the start time','Use YYYY-MM-DD HH:MM, for example 2026-12-01 20:00.');return
        last=keyboard(time.strftime('%Y-%m-%d %H:%M',time.localtime(start+2*3600)),
                      'End: YYYY-MM-DD HH:MM (box local time)')
        if last is None:return
        try:stop=int(dt.datetime.strptime(last,'%Y-%m-%d %H:%M').astimezone().timestamp())
        except ValueError:
            xbmcgui.Dialog().ok('Check the end time','Use YYYY-MM-DD HH:MM.');return
    padding=xbmcgui.Dialog().select('Recording padding',[
        'No extra time','2 minutes before / 15 minutes after','Sports: 5 minutes before / 30 minutes after'],preselect=1)
    if padding<0:return
    before,after=((0,0),(120,900),(300,1800))[padding]
    note=('One provider connection: live viewing stops when recording begins.'
          if timers.options()['connections']==1 else 'Recordings and live viewing share the configured provider connections.')
    if not xbmcgui.Dialog().yesno('Schedule recording',
        '%s[CR]%s[CR]%s to %s[CR]Extra: %s minutes before, %s after.[CR][CR]%s[CR]Keep the box powered and the recording drive connected.'%
        (title,channel['name'],local_stamp(start),local_stamp(stop),before//60,after//60,note)):
        return
    try:
        timers.schedule(channel,title,start,stop,window.store.config(),before,after)
        xbmcgui.Dialog().notification('SofaTV','Recording scheduled')
    except (RecordingError,OSError,ValueError) as exc:
        xbmcgui.Dialog().ok('Recording was not scheduled',str(exc) if isinstance(exc,RecordingError) else 'Check the recording drive and the entered times.')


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
    selected=xbmcgui.Dialog().select('Recording storage',choices)
    try:
        if selected==0:
            folder=xbmcgui.Dialog().browseSingle(0,'Choose a folder on your USB / SSD recording drive','files','',False,False,options['folder'] or '/var/media/')
            if folder:timers.set_folder(folder);xbmcgui.Dialog().notification('SofaTV','Recording folder selected')
        elif selected==1:
            chosen=xbmcgui.Dialog().select('Connections your provider permits',['1','2','3','4'],preselect=options['connections']-1)
            if chosen>=0:
                timers.set_connections(chosen+1)
                xbmcgui.Dialog().ok('Connection budget',
                    'This limit applies to this box. Allocate your subscription’s total across both TVs and other devices. Recording takes priority over live viewing when no spare connection remains.')
        elif selected==2:
            xbmcgui.Dialog().ok('Recording storage',
                '%.1f GiB free · approximately %.1f hours at 10 Mb/s.[CR]Actual bitrate and padding change capacity.[CR][CR]FAT32 has a 4 GB file limit. SofaTV records bounded segments and does not format drives.[CR]Keep enough space for events, padding and the live buffer.'%(free,hours))
        elif selected==3:
            chosen=xbmcgui.Dialog().select('Minimum age',['7 days','14 days','30 days','90 days'])
            if chosen>=0 and xbmcgui.Dialog().yesno('Remove old local copies?',
                'Only watched recordings older than this age with verified pCloud copies are eligible. Keep-forever recordings and cloud copies are kept. Local deletion cannot be undone.'):
                if xbmcgui.Window(10000).getProperty('sofatv.current-recording'):
                    xbmcgui.Dialog().ok('Stop playback first','Stop recording playback before cleaning up local copies.');return
                result=library.cleanup((7,14,30,90)[chosen],cloud_verified_only=True,watched_only=True)
                xbmcgui.Dialog().ok('Storage cleanup',str(result)+'[CR]Cloud copies were kept.')
    except (RecordingError,OSError,ValueError) as exc:
        xbmcgui.Dialog().ok('Recording storage',str(exc) if isinstance(exc,RecordingError) else 'Check the selected drive or setting.')


def show_updates(window, updates):
    staged=updates.staged()
    policy=UpdatePolicy(window.store,xbmcaddon.Addon().getAddonInfo('version'))
    maintenance=policy.maintenance()
    hours='Any time' if maintenance is None else 'Needs attention' if maintenance.get('invalid') else '%02d:00–%02d:00'%(maintenance['start'],maintenance['end'])
    choices=['Check and download updates','Install downloaded update'+(' · '+staged['version'] if staged else ''),
             'GitHub repository: '+(updates.repo() or 'Not configured'),
             'Restore previous app version',
             'Install automatically when idle: '+('On' if policy.auto_install_enabled() else 'Off'),
             'Release channel: '+updates.channel().capitalize(),
             'Automatic-update hours: '+hours]
    selected=xbmcgui.Dialog().select('Updates · '+window.store.meta('update_status','Ready'),choices)
    if selected==0:
        window.store.command('check-update')
        xbmcgui.Dialog().notification('SofaTV','Checking GitHub in the background')
    elif selected==1:
        if xbmcgui.Dialog().yesno('Install downloaded update?','The app will restart. Active or imminent recordings block installation. Your account, timers and recordings are kept.'):
            window.store.command('install-update')
    elif selected==2:
        repository=keyboard(updates.repo(),'Public GitHub release repository: owner/name')
        if repository:
            from .ota import UpdateError
            try:updates.set_repo(repository.strip());window.store.command('check-update')
            except UpdateError as exc:xbmcgui.Dialog().ok('Update source',str(exc))
    elif selected==3:
        if xbmcgui.Dialog().yesno('Restore previous app?','The app will restart using the saved previous version. Recordings and settings stay on the box.'):
            window.store.command('rollback-update')
    elif selected==4:
        enable=not policy.auto_install_enabled()
        if not enable or xbmcgui.Dialog().yesno('Automatic app updates?',
            'Signed updates install when playback is stopped and no recording is active or due within ten minutes. The app restarts. Settings and USB recordings stay on the box.'):
            policy.set_auto_install(enable)
    elif selected==5:
        channel=xbmcgui.Dialog().select('Release channel',['Stable · qualified releases','Beta · release candidates'],preselect=1 if updates.channel()=='beta' else 0)
        if channel>=0 and (channel==0 or xbmcgui.Dialog().yesno('Enable beta releases?',
            'Beta builds include features still undergoing hardware validation. Signed updates and rollback remain required.')):
            updates.set_channel('stable' if channel==0 else 'beta');window.store.command('check-update')
    elif selected==6:
        choice=xbmcgui.Dialog().select('Automatic-update hours',['Any time when idle','Choose a local-time window'])
        if choice==0:policy.set_maintenance()
        elif choice==1:
            start=xbmcgui.Dialog().select('Start hour · box local time',['%02d:00'%i for i in range(24)],preselect=2)
            if start<0:return
            end=xbmcgui.Dialog().select('End hour · box local time',['%02d:00'%i for i in range(24)],preselect=5)
            if end>=0:
                try:policy.set_maintenance(start,end)
                except ValueError:xbmcgui.Dialog().ok('Choose different hours','The start and end hours must differ. Playback and recordings still block installation.')


def show_cloud(window):
    cloud=Cloud(window.store,Timers(window.store));options=cloud.options()
    choices=['Link / relink pCloud with computer',
             ('Pause uploads' if options['enabled'] else 'Enable uploads'),
             'Retry pending uploads now','Disconnect pCloud']
    selected=xbmcgui.Dialog().select('pCloud · '+options['status'],choices)
    try:
        if selected==0:
            window.store.command('pair-cloud')
            window.setProperty('sofatv.setup','true')
            window.setFocusId(406)
            xbmcgui.Dialog().ok('Link pCloud',
                'Use the pCloud linking tool on your computer.[CR]Enter this TV’s network address and the new six-digit setup code shown after closing this message.[CR]Finished recordings upload to SofaTV Recordings when idle. Keep your USB drive attached.')
        elif selected==1:
            cloud.set_enabled(not options['enabled'])
        elif selected==2:
            cloud.retry_now()
            xbmcgui.Dialog().notification('SofaTV','Uploads retry when playback and recordings are stopped.')
        elif selected==3 and xbmcgui.Dialog().yesno('Disconnect pCloud?',
                'Local recordings and cloud copies are kept. This removes the saved login from this box.'):
            cloud.disconnect()
    except CloudError as exc:
        xbmcgui.Dialog().ok('pCloud',str(exc))
