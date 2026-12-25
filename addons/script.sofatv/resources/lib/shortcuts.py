"""Durable remote commands, without importing native window subclasses."""

SIMPLE={'stop':('stop',''),'pause':('timeshift-pause',''),'live':('go-live',''),
        'rewind':('timeshift-seek','-10'),'forward':('timeshift-seek','10')}
COMMANDS=frozenset(SIMPLE)|{'next','previous','record'}
UI_COMMANDS=frozenset(('controls','guide','recordings'))
REMOTE_UI_COMMANDS=UI_COMMANDS|{'home'}


def route_ui(command,home):
    """Service-only router: forward UI requests, never create a modal here."""
    if command not in REMOTE_UI_COMMANDS:return False
    import xbmc
    if publish_ui(command):return True
    if command in UI_COMMANDS:
        xbmc.executebuiltin('RunScript(script.sofatv,'+command+')')
        return True
    xbmc.executebuiltin('RunScript(script.sofatv)')
    return True


def publish_ui(command):
    """Use the existing Home interpreter; retirement consumes, never spawns."""
    if command not in REMOTE_UI_COMMANDS:return False
    import xbmc
    if not xbmc.getInfoLabel('Window(10000).Property(sofatv.running)'):return False
    if xbmc.getInfoLabel('Window(10000).Property(sofatv.ui.ready)')!='true':return True
    generation=xbmc.getInfoLabel('Window(10000).Property(sofatv.ui.generation)')
    window=xbmc.getInfoLabel('Window(10000).Property(sofatv.window)')
    if not (generation.isascii() and generation.isdecimal() and 1<=len(generation)<=20
            and window.isascii() and window.isdecimal() and 1<=len(window)<=5 and 13000<=int(window)<=13099):return True
    import time
    data=command+'|'+generation+'|'+str(time.monotonic_ns())
    xbmc.executebuiltin('NotifyAll(SofaTV,SofaTV.OpenUI,{"request":"'+data+'"})')
    return True



def valid_ui_identity(generation,window):
    return (isinstance(generation,str) and generation.isascii() and generation.isdecimal() and 1<=len(generation)<=20
            and isinstance(window,str) and window.isascii() and window.isdecimal() and 1<=len(window)<=5 and 13000<=int(window)<=13099)


def publish_ready_ui(command,generation,window):
    """Emit only to this ready owner; False never starts another interpreter.

    A retained intent has its own original TTL in RemoteCommands. Its delivery
    envelope needs a fresh timestamp after any intervening modal-close marker.
    """
    if command not in REMOTE_UI_COMMANDS or not valid_ui_identity(generation,window):return False
    import xbmc
    if not xbmc.getInfoLabel('Window(10000).Property(sofatv.running)'):return False
    if xbmc.getInfoLabel('Window(10000).Property(sofatv.ui.generation)')!=generation:return False
    if xbmc.getInfoLabel('Window(10000).Property(sofatv.window)')!=window:return False
    if xbmc.getInfoLabel('Window(10000).Property(sofatv.ui.initializing)'):return False
    if xbmc.getInfoLabel('Window(10000).Property(sofatv.ui.ready)')!='true':return False
    # Recheck the transition marker after ready: onInit publishes it before
    # clearing ready, so the previous epoch's true cannot release this intent.
    if xbmc.getInfoLabel('Window(10000).Property(sofatv.ui.initializing)'):return False
    import time
    data=command+'|'+generation+'|'+str(time.monotonic_ns())
    xbmc.executebuiltin('NotifyAll(SofaTV,SofaTV.OpenUI,{"request":"'+data+'"})')
    return True

def publish(command):
    """Forward old RunScript keymaps without loading another storage graph."""
    if command not in COMMANDS:return False
    import xbmc
    if xbmc.getInfoLabel('Window(10000).Property(sofatv.service)')!='ready':return False
    xbmc.executebuiltin('NotifyAll(SofaTV,SofaTV.Remote,{"command":"'+command+'"})')
    return True


def open_store():
    import xbmcvfs
    from .core import Store
    return Store(xbmcvfs.translatePath('special://profile/addon_data/script.sofatv'))


def dispatch(command,store=None):
    if command not in COMMANDS:return False
    store=open_store() if store is None else store
    if command in SIMPLE:
        kind,payload=SIMPLE[command]
        store.command(kind,payload);return True
    if command in ('next','previous'):
        import json
        from .experience import Experience
        try:context=json.loads(store.meta('zap_context','{}'))
        except ValueError:context={}
        if not isinstance(context,dict):context={}
        channels=Experience(store).channels(context.get('category'),context.get('favourite',False),context.get('search',''),limit=100000)
        if channels:
            current=store.meta('last_channel');pos=next((i for i,c in enumerate(channels) if c['id']==current),-1)
            store.command('play',channels[(pos+(1 if command=='next' else -1))%len(channels)]['id'])
        return True
    import xbmcgui
    channel=xbmcgui.Window(10000).getProperty('sofatv.current-channel')
    if channel:store.command('record-now',channel)
    else:
        from .ui_screens import error
        error('Record Now is available while watching live TV. Choose a channel in Guide to schedule another recording.')
    return True
