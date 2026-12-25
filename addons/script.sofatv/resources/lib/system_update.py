"""TV/service facade for the image-installed, signed A/B update helper."""
import importlib.util
import os
from pathlib import Path
import sys

from .ota import UpdateError, atomic


class SystemUpdates:
    def __init__(self, store, helper=None):
        self.store=store
        self.helper=Path(helper or os.environ.get('SOFATV_HELPER_ROOT','/storage/.config/sofatv'))

    def engine(self):
        path=self.helper/'system_ota.py'
        if not path.is_file():raise UpdateError('System updates require the SofaTV 2.0 image. Reflash once to enable them.')
        name='_sofatv_image_system_ota'
        module=sys.modules.get(name)
        if module is None:
            location=str(self.helper)
            if location not in sys.path:sys.path.append(location)
            spec=importlib.util.spec_from_file_location(name,path);module=importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module);sys.modules[name]=module
        return module.SystemOTA(self.helper)

    def status(self):
        try:return self.engine().status()
        except Exception:
            return {'state':'unavailable','message':'System updates require the SofaTV 2.0 A/B image.',
                    'current_slot':None,'version':'unknown','available':'','can_install':False,'rollback_available':False}

    def check(self, app_version):
        result=self.engine().check(app_version)
        self.store.set_meta('system_update_status','System '+result['version']+' available; install when idle.' if result else 'System is up to date.')
        return result

    def install(self, app_version, allowed=lambda:True):return self.engine().install(app_version,allowed)
    def rollback(self):return self.engine().rollback()
    def reboot_trial(self):return self.engine().reboot_trial()

    def heartbeat(self, ui_ready):
        if not (self.helper/'system_ota.py').exists():return
        try:
            import time
            boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip()
            atomic(self.helper/'system-heartbeat.json',{'boot_id':boot_id,'time':time.time(),'ui_ready':bool(ui_ready)})
        except OSError:pass
