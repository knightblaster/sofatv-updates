"""Outbound update polling, persistent notices and optional idle installation.

GitHub Releases has no device push channel. Checking at startup and about every
15 minutes discovers a newly published release without opening an inbound port.
The Kodi service owns downloads/UI and supplies the playback/recording safety
gate at the moment an installation is requested.
"""
import random
import time

from .core import atomic_json
from .ota import read_json, version, UpdateError


class UpdatePolicy:
    INTERVAL=15*60
    JITTER=60

    def __init__(self, store, current, clock=time.monotonic, uniform=random.uniform):
        self.store=store
        self.current=version(current)
        self.clock,self.uniform=clock,uniform
        self.next_check=0
        self.failures=0
        self.settings=store.directory/'update-options.json'

    def due(self, requested=False, blocked=False):
        """Defer network work near recordings without losing a manual request."""
        return not blocked and (requested or self.clock()>=self.next_check)

    def checked(self, success=True):
        if success:
            self.failures=0
            delay=self.INTERVAL+self.uniform(-self.JITTER,self.JITTER)
        else:
            self.failures=min(self.failures+1,4)
            # Retry a transient outage sooner; avoid busy retries while offline.
            delay=min(self.INTERVAL,120*2**(self.failures-1))
        self.next_check=self.clock()+delay

    def notify_once(self, candidate):
        """Persist before displaying a notice, so restarts do not repeat it."""
        if version(candidate)<=self.current:
            return False
        if self.store.meta('update_notified_version')==candidate:
            return False
        self.store.set_meta('update_notified_version',candidate)
        return True

    def auto_install_enabled(self):
        settings=read_json(self.settings,{})
        return isinstance(settings,dict) and settings.get('auto_install') is True

    def preferences(self):
        settings=read_json(self.settings,{})
        return dict(settings) if isinstance(settings,dict) else {}

    def maintenance(self):
        settings=self.preferences();window=settings.get('maintenance')
        if window is None:return None
        if (not isinstance(window,dict) or set(window)!={'start','end'}
            or any(isinstance(window[k],bool) or not isinstance(window[k],int) or not 0<=window[k]<=23 for k in window)
            or window['start']==window['end']):
            return {'invalid':True}
        return dict(window)

    def set_maintenance(self, start_hour=None, end_hour=None):
        settings=self.preferences()
        if start_hour is None and end_hour is None:settings.pop('maintenance',None)
        else:
            if (any(isinstance(value,bool) or not isinstance(value,int) or not 0<=value<=23 for value in (start_hour,end_hour))
                or start_hour==end_hour):
                raise ValueError('Choose different start/end hours between 0 and 23, or Anytime.')
            settings['maintenance']={'start':start_hour,'end':end_hour}
        atomic_json(self.settings,settings)

    def within_maintenance(self, local_hour=None):
        window=self.maintenance()
        if window is None:return True
        if window.get('invalid'):return False
        hour=time.localtime().tm_hour if local_hour is None else local_hour
        if isinstance(hour,bool) or not isinstance(hour,int) or not 0<=hour<=23:return False
        start,end=window['start'],window['end']
        return start<=hour<end if start<end else hour>=start or hour<end

    def set_auto_install(self, enabled):
        if not isinstance(enabled,bool):
            raise ValueError('Automatic update installation must be on or off.')
        settings=self.preferences();settings['auto_install']=enabled
        atomic_json(self.settings,settings)

    def should_auto_install(self, staged, safe, activation=None):
        """A rolled-back release requires a deliberate manual retry.

        The stable helper leaves the candidate staged after recovery. Without
        checking its activation journal, an opt-in automatic install would keep
        reinstalling that release on every successful rollback/restart.
        """
        if not safe or not self.auto_install_enabled() or not self.within_maintenance() or not isinstance(staged,dict):
            return False
        try:
            candidate=version(staged.get('version'))
            if activation is not None:
                if not isinstance(activation,dict):
                    return False
                if activation.get('phase') in ('activating','awaiting-health'):
                    return False
                if (activation.get('phase')=='rolled-back'
                    and candidate==version(activation.get('version'))):
                    return False
            return candidate>self.current
        except UpdateError:
            return False
