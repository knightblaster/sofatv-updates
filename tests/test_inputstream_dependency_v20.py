"""Pinned ARM dependency verification without loading code or launching Kodi."""
import hashlib
import importlib.util
import io
from pathlib import Path
import shutil
import sqlite3
import stat
import struct
import subprocess
import sys
import tempfile
import unittest
import warnings
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('inputstream_dependency', ROOT / 'tools/fetch_inputstream.py')
dep = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dep)


def official_blob():
    # The checkout may restore dependencies before running tests. Recreate the
    # archive only for installed-tree tests; the exact ZIP test uses local cache.
    candidate = ROOT.parents[2] / 'work/upstream/inputstream.adaptive-21.5.22.1-le12-arm64.zip'
    if candidate.is_file():
        return candidate.read_bytes()
    return None


def archive(entries):
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as z:
        for name, value, mode in entries:
            info = zipfile.ZipInfo(name)
            info.external_attr = mode << 16
            z.writestr(info, value)
    return output.getvalue()


class InputstreamDependencyTests(unittest.TestCase):
    def test_delivered_arm_dependency_has_exact_pinned_contents(self):
        self.assertEqual(dep.verify_installation()['version'], '21.5.22.1')

    def test_wrong_archive_checksum_cannot_replace_existing_dependency(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / dep.ADDON
            target.mkdir()
            (target / 'keep').write_text('old')
            with self.assertRaisesRegex(ValueError, 'checksum'):
                dep.install(b'bad archive', root)
            self.assertEqual((target / 'keep').read_text(), 'old')
            self.assertEqual(list(root.iterdir()), [target])

    def test_unsafe_paths_duplicate_and_special_members_rejected_before_install(self):
        cases = [('../escape', stat.S_IFREG), ('/inputstream.adaptive/escape', stat.S_IFREG),
                 ('inputstream.adaptive/../escape', stat.S_IFREG),
                 ('inputstream.adaptive/./escape', stat.S_IFREG),
                 ('inputstream.adaptive\\escape', stat.S_IFREG),
                 ('inputstream.adaptive/x:y', stat.S_IFREG),
                 ('inputstream.adaptive/link', stat.S_IFLNK),
                 ('inputstream.adaptive/fifo', stat.S_IFIFO)]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / 'addons'
            for name, mode in cases:
                blob = archive([(name, b'bad', mode | 0o644)])
                with self.subTest(name=name), patch.object(dep, 'SHA256', hashlib.sha256(blob).hexdigest()):
                    with self.assertRaisesRegex(ValueError, 'Unsafe'):
                        dep.install(blob, root)
                    self.assertFalse(root.exists())
            with warnings.catch_warnings():
                warnings.simplefilter('ignore', UserWarning)
                blob = archive([('inputstream.adaptive/item', b'a', stat.S_IFREG | 0o644)] * 2)
            with patch.object(dep, 'SHA256', hashlib.sha256(blob).hexdigest()):
                with self.assertRaisesRegex(ValueError, 'Unsafe'):
                    dep.install(blob, root)

    def test_archive_and_expansion_bounds(self):
        with patch.object(dep, 'MAX_ZIP', 2):
            with self.assertRaisesRegex(ValueError, 'size limit'):
                dep._archive(b'abc')
        blob = archive([('inputstream.adaptive/big', b'x' * 50, stat.S_IFREG | 0o644)])
        for setting in ('MAX_FILE', 'MAX_EXPANDED'):
            with self.subTest(setting=setting), patch.object(dep, 'SHA256', hashlib.sha256(blob).hexdigest()), patch.object(dep, setting, 10):
                with self.assertRaisesRegex(ValueError, 'expansion'):
                    dep._archive(blob)
        with patch.object(dep, 'SHA256', hashlib.sha256(blob).hexdigest()), patch.object(dep, 'MAX_MEMBERS', 0):
            with self.assertRaisesRegex(ValueError, 'Too many'):
                dep._archive(blob)

    def test_arm64_elf_and_exact_kodi_version_are_required(self):
        header = bytearray(64)
        header[:7] = b'\x7fELF\x02\x01\x01'
        struct.pack_into('<HH', header, 16, 3, 183)
        dep._elf(header)
        struct.pack_into('<H', header, 18, 62)
        with self.assertRaisesRegex(ValueError, 'ARM64'):
            dep._elf(header)
        metadata = (ROOT / 'addons/inputstream.adaptive/addon.xml').read_bytes()
        for changed in (metadata.replace(b'21.5.22.1', b'20.3.18'), metadata.replace(b'3.3.0', b'3.2.0'), b'<!DOCTYPE addon>' + metadata):
            with self.assertRaises(ValueError):
                dep._metadata(changed)

    def test_installed_extra_tamper_or_symlink_fails(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            shutil.copytree(ROOT / 'addons/inputstream.adaptive', root / dep.ADDON)
            target = root / dep.ADDON
            extra = target / 'unshipped-file'
            extra.write_text('unexpected')
            with self.assertRaisesRegex(ValueError, 'files changed'):
                dep.verify_installation(root)
            extra.unlink()
            extra.mkdir()
            with self.assertRaisesRegex(ValueError, 'directories'):
                dep.verify_installation(root)
            extra.rmdir()
            extra.symlink_to(ROOT / 'tools/prepare_seed.py')
            with self.assertRaisesRegex(ValueError, 'Unsafe'):
                dep.verify_installation(root)
            extra.unlink()
            library = target / dep.LIBRARY
            data = library.read_bytes()
            library.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
            with self.assertRaisesRegex(ValueError, 'files changed'):
                dep.verify_installation(root)

    def test_official_archive_installs_and_invalid_replacement_preserves_it(self):
        blob = official_blob()
        if blob is None:
            self.skipTest('Optional original download cache is absent.')
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.assertEqual(dep.install(blob, root)['sha256'], dep.SHA256)
            self.assertEqual((root / dep.ADDON / dep.LIBRARY).stat().st_mode & 0o777, 0o755)
            with self.assertRaises(ValueError):
                dep.install(blob[:-1], root)
            dep.verify_installation(root)

    def _seed_fixture(self, root, dependency=True):
        (root / 'tools').mkdir()
        for name in ('prepare_seed.py', 'fetch_inputstream.py'):
            shutil.copy2(ROOT / 'tools' / name, root / 'tools' / name)
        for name in ('ota_bootstrap.py', 'trusted-update.pem', 'system_ota.py', 'fat_image.py'):
            (root / 'tools' / name).write_text('test fixture')
        skin = root / 'addons/skin.sofatv'
        (skin / 'xml').mkdir(parents=True)
        (skin / 'addon.xml').write_text('<addon id="skin.sofatv"/>')
        app = root / 'addons/script.sofatv/resources/lib'
        app.mkdir(parents=True)
        (app / 'ota.py').write_text('test fixture')
        binaries = root / 'addons/tools.ffmpeg-tools/bin'
        binaries.mkdir(parents=True)
        (binaries / 'ffmpeg').write_text('test fixture')
        if dependency:
            shutil.copytree(ROOT / 'addons/inputstream.adaptive', root / 'addons/inputstream.adaptive')
        shutil.copytree(ROOT / 'licenses/inputstream.adaptive', root / 'licenses/inputstream.adaptive')

    def test_build_seed_enables_and_preserves_verified_dependency(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._seed_fixture(root)
            result = subprocess.run([sys.executable, str(root / 'tools/prepare_seed.py')], capture_output=True, text=True, timeout=20)
            self.assertEqual(result.returncode, 0, result.stderr)
            seed = root / 'image-seed/.kodi'
            self.assertEqual(dep.verify_installation(seed / 'addons')['version'], dep.VERSION)
            licenses = root / 'image-seed/.config/sofatv/licenses/inputstream.adaptive'
            self.assertEqual((licenses / 'Bento4/Documents/LICENSE.txt').read_bytes(),
                             (ROOT / 'licenses/inputstream.adaptive/Bento4/Documents/LICENSE.txt').read_bytes())
            with sqlite3.connect(seed / 'userdata/Database/Addons33.db') as db:
                self.assertEqual(db.execute('SELECT enabled FROM installed WHERE addonID=?', (dep.ADDON,)).fetchone(), (1,))

    def test_build_fails_before_mutation_when_dependency_missing_or_changed(self):
        for present in (False, True):
            with self.subTest(present=present), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                self._seed_fixture(root, present)
                if present:
                    (root / 'addons/inputstream.adaptive/icon.png').write_bytes(b'tampered')
                result = subprocess.run([sys.executable, str(root / 'tools/prepare_seed.py')], capture_output=True, text=True, timeout=20)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse((root / 'image-seed').exists())
                self.assertEqual((root / 'addons/skin.sofatv/addon.xml').read_text(), '<addon id="skin.sofatv"/>')


if __name__ == '__main__':
    unittest.main()
