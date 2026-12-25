"""Receive remote keys inside the long-lived service interpreter."""
import json
import time
import threading
import xbmc
import xbmcgui

from .shortcuts import COMMANDS,REMOTE_UI_COMMANDS,dispatch,route_ui,publish_ready_ui,valid_ui_identity


class RemoteCommands(xbmc.Monitor):
    def __init__(self,store,home):
        super().__init__();self.store=store;self.home=home;self.ui_recovery_until=0
        self._ui_lock=threading.RLock();self._pending_home=None

    def detach(self):
        """Retire queued callbacks before the service releases its resources."""
        with self._ui_lock:self._pending_home=None;self.store=None;self.home=None

    def _ui_state(self):
        home=self.home
        if home is None:return {'phase':'retiring','generation':'','window':'','running':False,'ready':False}
        running=home.getProperty('sofatv.running')
        generation=home.getProperty('sofatv.ui.generation');window=home.getProperty('sofatv.window')
        initializing=home.getProperty('sofatv.ui.initializing');ready=home.getProperty('sofatv.ui.ready')
        valid=bool(running and valid_ui_identity(generation,window))
        phase=('initializing' if valid and initializing==generation else
               'ready' if valid and not initializing and ready=='true' else 'retiring')
        return {'phase':phase,'generation':generation,'window':window,'running':bool(running),'ready':ready=='true'}

    def _discard_pending(self,state,now):
        pending=self._pending_home
        if pending and (state['phase']=='retiring' or pending['generation']!=state['generation'] or pending['window']!=state['window']
                        or now<pending['received_ns'] or now-pending['received_ns']>5_000_000_000):
            self._pending_home=None

    def flush_ui(self):
        """Service-loop hook: deliver one fresh retained Home when its owner is ready."""
        with self._ui_lock:
            if self.store is None or self.home is None:self._pending_home=None;return False
            if self._pending_home is None:return False
            now=time.monotonic_ns();state=self._ui_state();self._discard_pending(state,now)
            pending=self._pending_home
            if pending is None or state['phase']!='ready':return False
            if publish_ready_ui('home',pending['generation'],pending['window']):
                self._pending_home=None;return True
            # A new initialization may have begun between the state sample and
            # publication. Keep the same bounded intent only for that owner.
            self._discard_pending(self._ui_state(),time.monotonic_ns())
            return False

    def _reject_ui(self,method):
        if method=='Other.SofaTV.RemoteUI':
            with self._ui_lock:self._pending_home=None
        return False

    def onNotification(self,sender,method,data):
        store=self.store;home=self.home
        if method not in ('Other.SofaTV.Remote','Other.SofaTV.RemoteUI') or not isinstance(data,str) or len(data)>128 or store is None or home is None:
            return self._reject_ui(method)
        try:payload=json.loads(data)
        except (ValueError,TypeError):return self._reject_ui(method)
        if not isinstance(payload,dict) or set(payload)!={'command'}:return self._reject_ui(method)
        command=payload['command']
        if method=='Other.SofaTV.RemoteUI':
            if not isinstance(command,str) or command not in REMOTE_UI_COMMANDS:return self._reject_ui(method)
            if command=='home':
                with self._ui_lock:
                    if self.store is None or self.home is None:self._pending_home=None;return False
                    state=self._ui_state()
                    if state['running']:self.ui_recovery_until=0
                    if state['phase']=='initializing' or self._pending_home is not None:
                        now=time.monotonic_ns();self._discard_pending(state,now)
                    if state['phase']=='initializing':
                        if self._pending_home is None:self._pending_home={'generation':state['generation'],'window':state['window'],'received_ns':now}
                        return True
                    self._pending_home=None
                    if state['phase']=='retiring' and state['running']:return True
            if home.getProperty('sofatv.running'):
                self.ui_recovery_until=0
            else:
                now=time.monotonic()
                if now<self.ui_recovery_until:return True
                self.ui_recovery_until=now+2
            return route_ui(command,home)
        if not isinstance(command,str) or command not in COMMANDS:return False
        if command=='record':
            channel=home.getProperty('sofatv.current-channel')
            if channel:store.command('record-now',channel)
            else:xbmcgui.Dialog().notification('SofaTV','Choose a live channel before using Record Now.',time=5000)
            return True
        return dispatch(command,store)
