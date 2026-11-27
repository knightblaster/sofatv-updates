import hashlib
import io
import json
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
import zipfile
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'addons/script.sofatv'))
from resources.lib.ota import Updates, UpdateError, atomic, installed_version, verify_manifest, unpack


class UpdateTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.storage=self.root/'storage';self.helper=self.storage/'.config/sofatv';self.helper.mkdir(parents=True)
        self.private=self.root/'private.pem';self.public=self.helper/'trusted-update.pem'
        subprocess.run(['openssl','genpkey','-algorithm','ED25519','-out',str(self.private)],check=True,stderr=subprocess.DEVNULL)
        subprocess.run(['openssl','pkey','-in',str(self.private),'-pubout','-out',str(self.public)],check=True,stderr=subprocess.DEVNULL)
        self.updates=Updates(self.helper,self.storage)
        for name in ('script.sofatv','skin.sofatv'):
            path=self.storage/'.kodi/addons'/name;path.mkdir(parents=True)
            (path/'addon.xml').write_text('<addon id="%s" version="0.2.0"/>'%name)
            (path/'old.txt').write_text('original')
        profile=self.storage/'.kodi/userdata/addon_data/script.sofatv';profile.mkdir(parents=True)
        (profile/'keep.json').write_text('{"timers":"keep me"}')
    def tearDown(self):self.temp.cleanup()

    def package(self, extras=None):
        file=io.BytesIO()
        with zipfile.ZipFile(file,'w',zipfile.ZIP_DEFLATED) as z:
            for name in ('script.sofatv','skin.sofatv'):
                z.writestr(name+'/addon.xml','<addon id="%s" version="0.3.0"/>'%name)
                z.writestr(name+'/new.txt','replacement')
            for k,v in (extras or {}).items():z.writestr(k,v)
        return file.getvalue()

    def signed(self, blob=None, **kw):
        blob=self.package() if blob is None else blob
        meta={'version':'0.3.0','bootstrap':1,'target':'rpi5-aarch64',
              'sha256':hashlib.sha256(blob).hexdigest(),'bytes':len(blob),
              'url':'https://github.com/example/sofatv/releases/download/v0.3.0/SofaTV-app.zip'}
        meta.update(kw);raw=json.dumps(meta,sort_keys=True).encode()
        path=self.root/'manifest';sig=self.root/'sig';path.write_bytes(raw)
        subprocess.run(['openssl','pkeyutl','-sign','-inkey',str(self.private),'-rawin','-in',str(path),'-out',str(sig)],check=True)
        return raw,sig.read_bytes(),blob

    def test_signed_stage_and_successful_health_preserve_userdata(self):
        self.updates.stage(*self.signed(),'0.2.0')
        self.assertEqual(installed_version(self.storage),'0.2.0')
        self.updates.request_install('0.2.0',True)
        self.assertEqual(self.updates.preflight(),'activated')
        self.assertEqual(installed_version(self.storage),'0.3.0')
        self.updates.mark_healthy('0.3.0')
        self.assertTrue(self.updates.health_check(1))
        self.assertEqual(self.updates.preflight(),'unchanged')
        self.assertEqual((self.storage/'.kodi/userdata/addon_data/script.sofatv/keep.json').read_text(),'{"timers":"keep me"}')

    def test_failed_health_rolls_back_both_addons(self):
        self.updates.stage(*self.signed(),'0.2.0');self.updates.request_install('0.2.0',True)
        self.updates.preflight();self.assertFalse(self.updates.health_check(0))
        self.assertEqual(self.updates.preflight(),'rolled-back')
        self.assertEqual(installed_version(self.storage),'0.2.0')
        self.assertTrue((self.storage/'.kodi/addons/skin.sofatv/old.txt').exists())

    def test_manual_rollback_after_healthy_update(self):
        self.updates.stage(*self.signed(),'0.2.0');self.updates.request_install('0.2.0',True)
        self.updates.preflight();self.updates.mark_healthy('0.3.0');self.updates.health_check(1)
        self.updates.request_rollback(True);self.updates.preflight()
        self.assertEqual(installed_version(self.storage),'0.2.0')

    def test_busy_recordings_block_installation_and_rollback(self):
        self.updates.stage(*self.signed(),'0.2.0')
        with self.assertRaises(UpdateError):self.updates.request_install('0.2.0',False)
        self.assertFalse((self.updates.data/'install-request.json').exists())
        with self.assertRaises(UpdateError):self.updates.request_rollback(False)

    def test_signature_and_package_tampering_rejected(self):
        raw,sig,blob=self.signed()
        with self.assertRaises(UpdateError):self.updates.stage(raw+b' ',sig,blob,'0.2.0')
        with self.assertRaises(UpdateError):self.updates.stage(raw,sig,blob+b'corrupt','0.2.0')
        self.assertEqual(installed_version(self.storage),'0.2.0')

    def test_wrong_device_and_downgrade_rejected(self):
        with self.assertRaises(UpdateError):self.updates.stage(*self.signed(target='another-device'),'0.2.0')
        with self.assertRaises(UpdateError):self.updates.stage(*self.signed(),'0.3.0')
        with self.assertRaises(UpdateError):self.updates.stage(*self.signed(bootstrap=2),'0.2.0')

    def test_traversal_and_trust_key_replacement_rejected(self):
        for path in ('script.sofatv/../../escape.txt','/tmp/outside','trusted-update.pem','script.sofatv/evil\\file'):
            with self.subTest(path=path),self.assertRaises(UpdateError):
                self.updates.stage(*self.signed(self.package({path:'bad'})),'0.2.0')

    def test_symlinks_rejected(self):
        blob=io.BytesIO(self.package())
        with zipfile.ZipFile(blob,'a') as z:
            item=zipfile.ZipInfo('script.sofatv/link');item.create_system=3
            item.external_attr=(stat.S_IFLNK|0o777)<<16;z.writestr(item,'/etc/passwd')
        with self.assertRaises(UpdateError):self.updates.stage(*self.signed(blob.getvalue()),'0.2.0')

    def test_changed_staged_package_refused_before_activation(self):
        self.updates.stage(*self.signed(),'0.2.0');self.updates.request_install('0.2.0',True)
        (self.updates.data/'bundle-0.3.0.zip').write_bytes(b'changed')
        with self.assertRaises(UpdateError):self.updates.preflight()
        self.assertEqual(installed_version(self.storage),'0.2.0')

    def test_power_loss_during_activation_recovers_from_journal(self):
        self.updates.stage(*self.signed(),'0.2.0');self.updates.request_install('0.2.0',True)
        self.updates.preflight()
        journal=json.loads((self.updates.data/'activation.json').read_text());journal['phase']='activating'
        atomic(self.updates.data/'activation.json',journal)
        self.assertEqual(self.updates.preflight(),'rolled-back')
        self.assertEqual(installed_version(self.storage),'0.2.0')


if __name__=='__main__':unittest.main()
