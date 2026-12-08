"""Receive remote keys inside the long-lived service interpreter."""
import json
import time
import xbmc
import xbmcgui

from .shortcuts import COMMANDS,REMOTE_UI_COMMANDS,dispatch,route_ui


class RemoteCommands(xbmc.Monitor):
    def __init__(self,store,home):
        super().__init__();self.store=store;self.home=home;self.ui_recovery_until=0

    def detach(self):
        """Retire queued callbacks before the service releases its resources."""
        self.store=None;self.home=None

    def onNotification(self,sender,method,data):
        store=self.store;home=self.home
        if method not in ('Other.SofaTV.Remote','Other.SofaTV.RemoteUI') or not isinstance(data,str) or len(data)>128 or store is None or home is None:
            return False
        try:payload=json.loads(data)
        except (ValueError,TypeError):return False
        if not isinstance(payload,dict) or set(payload)!={'command'}:return False
        command=payload['command']
        if method=='Other.SofaTV.RemoteUI':
            if not isinstance(command,str) or command not in REMOTE_UI_COMMANDS:return False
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
