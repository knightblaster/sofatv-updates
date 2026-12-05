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

    def set_auto_install(self, enabled):
        if not isinstance(enabled,bool):
            raise ValueError('Automatic update installation must be on or off.')
        atomic_json(self.settings,{'auto_install':enabled})

    def should_auto_install(self, staged, safe, activation=None):
        """A rolled-back release requires a deliberate manual retry.

        The stable helper leaves the candidate staged after recovery. Without
        checking its activation journal, an opt-in automatic install would keep
        reinstalling that release on every successful rollback/restart.
        """
        if not safe or not self.auto_install_enabled() or not isinstance(staged,dict):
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
