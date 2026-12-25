"""A/B verification uses temporary regular files and fake device boundaries only."""
import contextlib
import gzip
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'addons/script.sofatv/resources/lib'))
sys.path.insert(0, str(ROOT / 'tools'))
import system_ota as engine
import fat_image
import build_image


class SystemFixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.dt = self.root / 'device-tree'; self.dt.mkdir()
        self.set_slot(2, False)
        self.commands = []
        self.ota = engine.SystemOTA(self.root / 'helper', runner=lambda args, **kwargs: self.commands.append(args), device_tree=self.dt)
        engine.atomic(self.ota.root / 'update-source.json', {'repository': 'owner/repo'})
        engine.atomic(self.ota.root / 'system-version.json', {'version': '1.99.1', 'slot': 2})

    def set_slot(self, slot, trial):
        (self.dt / 'partition').write_bytes(struct.pack('>I', slot))
        (self.dt / 'tryboot').write_bytes(struct.pack('>I', int(trial)))

    def journal(self, phase='trial', slot=3):
        value = {'phase': phase, 'slot': slot, 'previous_slot': 2, 'version': '2.0.0'}
        engine.atomic(self.ota.data / 'journal.json', value)
        return value


@unittest.skipUnless(shutil.which('openssl'), 'OpenSSL required')
class SystemSignatureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temp.name)
        cls.private = cls.root / 'ephemeral-test-key.pem'; cls.public = cls.root / 'test-public.pem'
        subprocess.run(['openssl', 'genpkey', '-algorithm', 'ED25519', '-out', str(cls.private)], check=True, capture_output=True)
        subprocess.run(['openssl', 'pkey', '-in', str(cls.private), '-pubout', '-out', str(cls.public)], check=True, capture_output=True)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def manifest(self, **changes):
        meta = {'schema': 1, 'target': 'rpi5-ab-v1', 'helper': 1, 'version': '2.0.0', 'minimum_app': '1.99.1',
                'url': 'https://github.com/owner/repo/releases/download/v2/boot.img.gz', 'bytes': 100,
                'uncompressed_bytes': engine.SLOT_BYTES, 'sha256': 'a'*64, 'slot2_sha256': 'b'*64,
                'slot3_sha256': 'c'*64, 'storage_uuid': '12345678-1234-1234-1234-123456789abc'}
        meta.update(changes)
        raw = json.dumps(meta).encode(); path = self.root / 'manifest'; path.write_bytes(raw)
        result = subprocess.run(['openssl', 'pkeyutl', '-sign', '-inkey', str(self.private), '-rawin', '-in', str(path)], check=True, capture_output=True)
        return raw, result.stdout

    def test_real_signature_accepts_valid_manifest_and_rejects_any_tamper(self):
        raw, sig = self.manifest()
        self.assertEqual(engine.verify(raw, sig, self.public, 'owner/repo')['version'], '2.0.0')
        with self.assertRaises(engine.UpdateError):
            engine.verify(raw.replace(b'2.0.0', b'9.0.0'), sig, self.public, 'owner/repo')
        with self.assertRaises(engine.UpdateError):
            engine.verify(raw, bytes([sig[0] ^ 1]) + sig[1:], self.public, 'owner/repo')

    def test_signed_traversal_foreign_repository_and_invalid_bounds_are_rejected(self):
        invalid = [{'url': 'https://github.com/owner/repo/releases/download/v2/%2e%2e/boot.img.gz'},
                   {'url': 'https://github.com/attacker/repo/releases/download/v2/boot.img.gz'},
                   {'url': 'https://github.com@attacker.example/owner/repo/releases/download/v2/boot.img.gz'},
                   {'uncompressed_bytes': 2**50}, {'bytes': True}, {'bytes': 2**50}, {'helper': 2},
                   {'storage_uuid': '-'*36}, {'target': 'another-device'}]
        for changes in invalid:
            with self.subTest(changes=changes):
                raw, sig = self.manifest(**changes)
                with self.assertRaises(engine.UpdateError):
                    engine.verify(raw, sig, self.public, 'owner/repo')


class SystemDownloadTests(SystemFixture):
    def test_bounded_download_hash_size_and_busy_failures_keep_previous_asset(self):
        good = b'verified boot asset'
        meta = {'url': 'https://github.com/owner/repo/releases/download/v2/boot.img.gz', 'bytes': len(good), 'sha256': hashlib.sha256(good).hexdigest()}
        class Response(io.BytesIO):
            def geturl(self):
                return meta['url']
        for body, allowed in [(good + b'excess', lambda: True), (b'bad hash!!!!!!!!!!!', lambda: True), (good, lambda: False)]:
            with self.subTest(body=body):
                self.ota.opener = lambda *args, **kwargs: Response(body)
                with patch.object(engine.shutil, 'disk_usage', return_value=SimpleNamespace(free=2**40)):
                    with self.assertRaises(engine.UpdateError):
                        self.ota.download(meta, allowed)
                self.assertFalse((self.ota.data / 'boot.download').exists())
                self.assertFalse((self.ota.data / 'boot.img.gz').exists())
        self.ota.opener = lambda *args, **kwargs: Response(good)
        with patch.object(engine.shutil, 'disk_usage', return_value=SimpleNamespace(free=2**40)):
            self.assertEqual(self.ota.download(meta).read_bytes(), good)

    def test_initial_and_redirected_insecure_urls_are_rejected(self):
        with self.assertRaises(engine.UpdateError):
            self.ota.download({'url': 'http://insecure.example/asset'})
        class Response(io.BytesIO):
            def geturl(self):
                return 'http://downgrade.example/asset'
        self.ota.opener = lambda *args, **kwargs: Response(b'data')
        with self.assertRaises(engine.UpdateError):
            self.ota.fetch('https://github.com/owner/repo/releases/download/v2/manifest', 100)


class SystemTrialTests(SystemFixture):
    def run_health(self, ready=True, timeout=20, heartbeat_time=None):
        tick = [0.0]
        self.set_slot(3, True)
        real_read = Path.read_text
        boot_id = 'synthetic-boot-id'
        def read(path, *args, **kwargs):
            return boot_id if str(path) == '/proc/sys/kernel/random/boot_id' else real_read(path, *args, **kwargs)
        def heartbeat():
            engine.atomic(self.ota.root / 'system-heartbeat.json', {'boot_id': boot_id, 'ui_ready': ready,
                          'time': heartbeat_time if heartbeat_time is not None else 1000 + tick[0]})
        def sleep(seconds):
            tick[0] += seconds; heartbeat()
        heartbeat()
        selections = []
        with patch.object(Path, 'read_text', read), patch.object(engine.time, 'time', lambda: 1000 + tick[0]), patch.object(engine, 'HEALTH_SECONDS', 6), patch.object(self.ota, '_selector', side_effect=lambda prefix, active: selections.append(active)), patch.object(self.ota, 'layout', return_value=(3, '/dev/fakep')):
            result = self.ota.health(clock=lambda: tick[0], sleep=sleep, timeout=timeout)
        return result, selections

    def test_trial_commit_requires_continuous_fresh_ui_and_updates_only_selector_after_health(self):
        self.journal()
        engine.atomic(self.ota.data / 'staged.json', {'version': '2.0.0'})
        (self.ota.data / 'boot.img.gz').write_bytes(b'staged')
        result, selections = self.run_health()
        self.assertTrue(result); self.assertEqual(selections, [3]); self.assertEqual(self.commands, [])
        self.assertEqual(engine.read_json(self.ota.data / 'journal.json')['phase'], 'committed')
        self.assertEqual(engine.read_json(self.ota.root / 'system-version.json')['version'], '2.0.0')
        self.assertFalse((self.ota.data / 'boot.img.gz').exists())
        self.assertFalse((self.ota.data / 'staged.json').exists())

    def test_failed_stale_or_malformed_heartbeat_reboots_without_changing_committed_selector(self):
        for ready, stamp in [(False, None), (True, 1), (True, 'malformed'), (True, True), (True, float('nan'))]:
            with self.subTest(ready=ready, time=stamp):
                self.commands.clear(); self.journal()
                result, selections = self.run_health(ready=ready, timeout=8, heartbeat_time=stamp)
                self.assertFalse(result); self.assertEqual(selections, []); self.assertEqual(self.commands, [['reboot']])
                self.assertEqual(engine.read_json(self.ota.root / 'system-version.json')['slot'], 2)

    def test_unverified_partial_write_can_never_commit_even_if_ui_starts(self):
        self.journal('writing')
        result, selections = self.run_health()
        self.assertFalse(result); self.assertEqual(selections, []); self.assertEqual(self.commands, [['reboot']])

    def test_normal_boot_after_failed_tryboot_records_fallback_without_writing_selector(self):
        self.journal()
        with patch.object(self.ota, 'layout', return_value=(2, '/dev/fakep')), patch.object(self.ota, '_selector') as selector:
            self.assertTrue(self.ota.health())
        selector.assert_not_called()
        self.assertEqual(engine.read_json(self.ota.data / 'journal.json')['phase'], 'rolled-back')
        self.assertEqual(self.commands, [])

    def test_rollback_arms_previous_slot_only_and_reboot_uses_one_shot_tryboot(self):
        self.journal('committed', slot=3)
        with patch.object(self.ota, 'layout', return_value=(3, '/dev/fakep')),patch.object(self.ota,'_prepared_hash',return_value='a'*64):
            self.assertTrue(self.ota.rollback())
        journal = engine.read_json(self.ota.data / 'journal.json')
        self.assertEqual((journal['phase'], journal['slot'], journal['previous_slot']), ('trial', 2, 3))
        self.ota.reboot_trial(); self.assertEqual(self.commands, [['reboot', '0 tryboot']])

    def test_interrupted_commit_reconciles_metadata_only_after_normal_boot_proves_selector(self):
        journal = self.journal('committing')
        journal['previous_version'] = '1.99.1'
        engine.atomic(self.ota.data / 'journal.json', journal)
        self.set_slot(3, False)
        with patch.object(self.ota, 'layout', return_value=(3, '/dev/fakep')), patch.object(self.ota, '_selector') as selector:
            self.assertTrue(self.ota.health())
        selector.assert_not_called()
        self.assertEqual(engine.read_json(self.ota.root / 'system-version.json'), {'slot': 3, 'version': '2.0.0'})
        self.assertEqual(engine.read_json(self.ota.data / 'journal.json')['previous_version'], '1.99.1')
        self.assertEqual(engine.read_json(self.ota.data / 'journal.json')['phase'], 'committed')

    def test_interrupted_commit_that_boots_old_slot_restores_old_metadata(self):
        journal = self.journal('committing')
        journal['previous_version'] = '1.99.1'
        engine.atomic(self.ota.data / 'journal.json', journal)
        engine.atomic(self.ota.root / 'system-version.json', {'slot': 3, 'version': '2.0.0'})
        with patch.object(self.ota, 'layout', return_value=(2, '/dev/fakep')), patch.object(self.ota, '_selector') as selector:
            self.assertTrue(self.ota.health())
        selector.assert_not_called()
        self.assertEqual(engine.read_json(self.ota.root / 'system-version.json'), {'slot': 2, 'version': '1.99.1'})
        self.assertEqual(engine.read_json(self.ota.data / 'journal.json')['phase'], 'rolled-back')


class SystemInstallTests(SystemFixture):
    def fixture(self):
        body = b'boot-system-data' * 256
        compressed = self.root / 'fixture.gz'; compressed.write_bytes(gzip.compress(body))
        target = self.root / 'inactive-slot'; target.write_bytes(b'old-inactive')
        digest = hashlib.sha256(body).hexdigest()
        meta = {'version': '2.0.0', 'storage_uuid': '12345678-1234-1234-1234-123456789abc', 'slot3_sha256': digest}
        return body, compressed, target, meta

    def test_install_streams_regular_fixture_into_inactive_boundary_and_readback_verifies(self):
        body, compressed, target, meta = self.fixture(); opened = []
        real_open = Path.open
        def readback(path, *args, **kwargs):
            if str(path) == '/dev/fakep3':
                return real_open(target, *args, **kwargs)
            return real_open(path, *args, **kwargs)
        @contextlib.contextmanager
        def inactive(prefix, active, slot):
            opened.append((prefix, active, slot))
            with target.open('r+b') as output:
                yield output
        with patch.object(engine, 'SLOT_BYTES', len(body)), patch.object(self.ota, '_validated', return_value=meta), patch.object(self.ota, 'download', return_value=compressed), patch.object(self.ota, 'layout', return_value=(2, '/dev/fakep')), patch.object(self.ota, '_inactive_target', inactive), patch.object(fat_image, 'configure_slot'), patch.object(Path, 'open', readback):
            self.assertTrue(self.ota.install('1.99.1'))
        self.assertEqual(opened, [('/dev/fakep', 2, 3)])
        self.assertEqual(target.read_bytes(), body)
        self.assertEqual(engine.read_json(self.ota.data / 'journal.json')['phase'], 'trial')
        self.assertFalse((self.ota.data / 'prepared.fat').exists())

    def test_hash_busy_or_changed_active_slot_prevents_any_target_open(self):
        for failure in ('hash', 'busy', 'layout'):
            with self.subTest(failure=failure):
                body, compressed, target, meta = self.fixture()
                if failure == 'hash':
                    meta['slot3_sha256'] = '0' * 64
                allowed = iter([True, failure != 'busy'])
                layouts = [(2, '/dev/fakep'), (3 if failure == 'layout' else 2, '/dev/fakep')]
                with patch.object(engine, 'SLOT_BYTES', len(body)), patch.object(self.ota, '_validated', return_value=meta), patch.object(self.ota, 'download', return_value=compressed), patch.object(self.ota, 'layout', side_effect=layouts), patch.object(self.ota, '_inactive_target') as opened, patch.object(fat_image, 'configure_slot'):
                    with self.assertRaises(engine.UpdateError):
                        self.ota.install('1.99.1', lambda: next(allowed))
                    opened.assert_not_called()
                self.assertEqual(target.read_bytes(), b'old-inactive')
                self.assertFalse((self.ota.data / 'prepared.fat').exists())

    def test_prepared_trial_retry_revalidates_inactive_readback_without_download_or_write(self):
        body,compressed,target,meta=self.fixture();target.write_bytes(body);self.journal()
        opened=[]
        @contextlib.contextmanager
        def inactive(prefix,active,slot,read_only=False):
            opened.append((active,slot,read_only));self.assertTrue(read_only)
            with target.open('rb') as source:yield source
        with patch.object(engine,'SLOT_BYTES',len(body)),patch.object(self.ota,'_validated',return_value=meta) as validated,patch.object(self.ota,'layout',return_value=(2,'/dev/fakep')),patch.object(self.ota,'download') as download,patch.object(self.ota,'_inactive_target',inactive),patch.object(fat_image,'configure_slot') as configure:
            self.assertTrue(self.ota.install('1.99.1'))
        self.assertEqual(opened,[(2,3,True)]);validated.assert_called_once_with('1.99.1')
        download.assert_not_called();configure.assert_not_called();self.assertEqual(target.read_bytes(),body)
        state=self.ota.status();self.assertTrue(state['restart_ready']);self.assertTrue(state['can_install']);self.assertEqual(state['available'],'2.0.0')
        self.assertEqual(self.commands,[]);self.assertEqual(engine.read_json(self.ota.data/'journal.json')['phase'],'trial')

    def test_prepared_trial_with_corrupt_bytes_or_wrong_identity_never_rewrites_target(self):
        for failure in ('bytes','previous_slot','version'):
            with self.subTest(failure=failure):
                body,compressed,target,meta=self.fixture();target.write_bytes(body);journal=self.journal()
                if failure=='bytes':target.write_bytes(b'changed'+body[7:])
                elif failure=='previous_slot':journal['previous_slot']=3
                else:journal['version']='9.0.0'
                engine.atomic(self.ota.data/'journal.json',journal);before=target.read_bytes()
                @contextlib.contextmanager
                def inactive(prefix,active,slot,read_only=False):
                    self.assertTrue(read_only)
                    with target.open('rb') as source:yield source
                with patch.object(engine,'SLOT_BYTES',len(body)),patch.object(self.ota,'_validated',return_value=meta),patch.object(self.ota,'layout',return_value=(2,'/dev/fakep')),patch.object(self.ota,'download') as download,patch.object(self.ota,'_inactive_target',inactive):
                    with self.assertRaises(engine.UpdateError):self.ota.install('1.99.1')
                    download.assert_not_called()
                self.assertEqual(target.read_bytes(),before);self.assertEqual(self.commands,[])

    def test_busy_during_prepared_readback_keeps_retry_available_without_reboot(self):
        body,compressed,target,meta=self.fixture();target.write_bytes(body);self.journal();allowed=iter((True,False))
        @contextlib.contextmanager
        def inactive(prefix,active,slot,read_only=False):
            self.assertTrue(read_only)
            with target.open('rb') as source:yield source
        with patch.object(engine,'SLOT_BYTES',len(body)),patch.object(self.ota,'_validated',return_value=meta),patch.object(self.ota,'layout',return_value=(2,'/dev/fakep')),patch.object(self.ota,'_inactive_target',inactive):
            with self.assertRaisesRegex(engine.UpdateError,'Restart was deferred'):self.ota.install('1.99.1',lambda:next(allowed))
        self.assertEqual(engine.read_json(self.ota.data/'journal.json')['phase'],'trial');self.assertTrue(self.ota.status()['can_install'])
        self.assertEqual(target.read_bytes(),body);self.assertEqual(self.commands,[])

    def test_check_does_not_replace_signed_metadata_bound_to_a_prepared_trial(self):
        self.journal();meta={'version':'2.0.0'}
        with patch.object(self.ota,'_validated',return_value=meta) as validated,patch.object(self.ota,'fetch') as fetch:
            self.assertEqual(self.ota.check('1.99.1'),meta)
        validated.assert_called_once_with('1.99.1');fetch.assert_not_called()

    def test_prepared_rollback_can_retry_through_install_after_readonly_verification(self):
        body,compressed,target,meta=self.fixture();target.write_bytes(body)
        journal=self.journal();journal.update(operation='rollback',target_sha256=hashlib.sha256(body).hexdigest())
        engine.atomic(self.ota.data/'journal.json',journal)
        @contextlib.contextmanager
        def inactive(prefix,active,slot,read_only=False):
            self.assertTrue(read_only)
            with target.open('rb') as source:yield source
        with patch.object(engine,'SLOT_BYTES',len(body)),patch.object(self.ota,'layout',return_value=(2,'/dev/fakep')),patch.object(self.ota,'_inactive_target',inactive),patch.object(self.ota,'_validated') as validated:
            self.assertTrue(self.ota.install('1.99.1'));validated.assert_not_called()
        self.assertTrue(self.ota.status()['restart_ready']);self.assertEqual(self.ota.status()['prepared_operation'],'rollback')
        self.assertEqual(target.read_bytes(),body);self.assertEqual(self.commands,[])

    def test_active_slot_alias_and_mounted_target_are_rejected_before_yield(self):
        block = lambda device: SimpleNamespace(st_mode=stat.S_IFBLK, st_rdev=device)
        for mounted, alias in [(False, True), (True, False)]:
            real_stat = os.stat
            def device_stat(path, *args, **kwargs):
                path = str(path)
                if path == '/dev/fakep2':
                    return block(2)
                if path == '/dev/mounted':
                    return block(3)
                return real_stat(path, *args, **kwargs)
            real_text = Path.read_text
            def mounts(path, *args, **kwargs):
                return '/dev/mounted /elsewhere vfat rw 0 0\n' if str(path) == '/proc/mounts' and mounted else real_text(path, *args, **kwargs)
            with self.subTest(mounted=mounted, alias=alias), patch.object(Path, 'is_symlink', return_value=False), patch.object(engine.os, 'open', return_value=99), patch.object(engine.os, 'close') as closed, patch.object(engine.os, 'fstat', return_value=block(2 if alias else 3)), patch.object(engine.os, 'stat', device_stat), patch.object(Path, 'read_text', mounts):
                with self.assertRaises(engine.UpdateError):
                    with self.ota._inactive_target('/dev/fakep', 2, 3):
                        self.fail('An active or mounted device must never be yielded for writing')
                closed.assert_called_once_with(99)


@unittest.skipUnless(shutil.which('mkfs.vfat') and shutil.which('fsck.fat'), 'dosfstools required')
class FatEditorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup); self.root = Path(self.temp.name)

    def image(self, bits=16):
        path = self.root / ('fat%d.img' % bits)
        with path.open('wb') as output:
            output.truncate((16 if bits == 16 else 64) * 1024**2)
        subprocess.run(['mkfs.vfat', '-F', str(bits), str(path)], check=True, capture_output=True)
        return path

    def test_actual_fat16_and_fat32_create_replace_shrink_and_mirrored_tables_pass_fsck(self):
        for bits in (16, 32):
            with self.subTest(bits=bits):
                path = self.image(bits); fat = fat_image.FatImage(path)
                fat.write('config.txt', b'first config\n' * 500)
                self.assertEqual(fat_image.FatImage(path).read('config.txt'), b'first config\n' * 500)
                fat.write('config.txt', b'short\n'); fat.write('cmdline.txt', b'quiet boot=LABEL=BOOT disk=LABEL=STORAGE\n')
                uuid = fat_image.configure_slot(path, 3, '12345678-1234-1234-1234-123456789abc')
                self.assertEqual(uuid, '534F-4603')
                result = fat_image.FatImage(path)
                self.assertEqual(result.read('config.txt'), b'short\n')
                args = result.read('cmdline.txt').decode().split()
                self.assertEqual([arg for arg in args if arg.startswith('boot=')], ['boot=UUID=534F-4603'])
                self.assertIn('sofatv_slot=3', args)
                subprocess.run(['fsck.fat', '-n', str(path)], check=True, capture_output=True)

    def test_traversal_symlinks_devices_oversize_images_and_directory_overwrite_are_rejected(self):
        path = self.image(); fat = fat_image.FatImage(path); fat.write('config.txt', b'keep')
        for name in ('../config.txt', '/config.txt', 'dir/config.txt', 'longfilename.txt'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                fat.write(name, b'bad')
        link = self.root / 'link'; link.symlink_to(path)
        with self.assertRaises(ValueError):
            fat_image.FatImage(link)
        with self.assertRaises(ValueError):
            fat_image.FatImage('/dev/null')
        huge = self.root / 'sparse.img'
        with huge.open('wb') as output:
            output.truncate(2**40)
        with self.assertRaises(ValueError):
            fat_image.FatImage(huge)
        offset, entry = fat.find('config.txt'); entry[11] = 0x10
        with path.open('r+b') as output:
            output.seek(offset); output.write(entry)
        with self.assertRaises(ValueError):
            fat_image.FatImage(path).write('config.txt', b'must not corrupt a directory')

    def test_invalid_geometry_and_cyclic_chains_fail_before_writing(self):
        path = self.image(); fat = fat_image.FatImage(path); fat.write('config.txt', b'keep')
        _, entry = fat.find('config.txt'); cluster = struct.unpack_from('<H', entry, 26)[0]
        fat._set(cluster, cluster)
        with path.open('r+b') as output:
            output.seek(fat.reserved * fat.bps); output.write(fat.table)
        with self.assertRaises(ValueError):
            fat_image.FatImage(path).read('config.txt')
        with path.open('r+b') as output:
            output.seek(22); output.write(struct.pack('<H', 1))
        with self.assertRaises(ValueError):
            fat_image.FatImage(path)


class RootlessPathTests(unittest.TestCase):
    def test_private_seed_keeps_relative_system_service_enablement(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); seed = root / 'public-seed'; work = root / 'work'
            unit = seed / '.config/system.d/sofatv-system-health.service'
            unit.parent.mkdir(parents=True); work.mkdir()
            unit.write_bytes(b'[Unit]\nDescription=SofaTV system update health\n')
            link = unit.parent / 'kodi.target.wants/sofatv-system-health.service'
            link.parent.mkdir(); link.symlink_to('../sofatv-system-health.service')
            clone = build_image.copy_private_seed(seed, work)
            installed = clone / link.relative_to(seed)
            self.assertTrue(installed.is_symlink())
            self.assertEqual(os.readlink(installed), '../sofatv-system-health.service')
            self.assertEqual(installed.resolve(), clone / unit.relative_to(seed))
            self.assertEqual(stat.S_IMODE(clone.stat().st_mode), 0o700)
            shutil.rmtree(seed)
            self.assertEqual(installed.read_bytes(), b'[Unit]\nDescription=SofaTV system update health\n')

    def test_build_rejects_symlink_intermediates_before_decompression_or_destination_write(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); base = root / 'base.gz'; base.write_bytes(b'fake base')
            work = root / 'work'; work.mkdir(); protected = root / 'protected'; protected.write_bytes(b'untouched')
            (work / 'boot-3.fat').symlink_to(protected)
            with patch.object(build_image, 'BASE_SHA256', build_image.digest(base)), patch.object(build_image.gzip, 'open') as decompress:
                with self.assertRaises(ValueError):
                    build_image.build(base, root / 'out.img.gz', work)
                decompress.assert_not_called()
            self.assertEqual(protected.read_bytes(), b'untouched')


if __name__ == '__main__':
    unittest.main()
