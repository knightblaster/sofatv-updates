#!/usr/bin/env python3
"""Restore and verify the pinned LibreELEC 12 ARM64 HLS replay dependency."""
import argparse
import hashlib
import io
import os
from pathlib import Path, PurePosixPath
import stat
import struct
import tempfile
from urllib.request import urlopen
import xml.etree.ElementTree as ET
import zipfile

URL = 'https://addons.libreelec.tv/12.2.0/ARMv8/aarch64/inputstream.adaptive/inputstream.adaptive-21.5.22.1.zip'
SHA256 = 'af998f0672d26464995014d26e4269dd28969b967184c3a970be92ccdedbd9b8'
TREE_SHA256 = '9d39f1e370a9be8fe9d8c7afffcb290e9fd57950e10ba288ec75360ab651cd26'
ADDON = 'inputstream.adaptive'
VERSION = '21.5.22.1'
LIBRARY = 'inputstream.adaptive.so.21.5.22'
ROOT = Path(__file__).resolve().parents[1] / 'addons'
MAX_ZIP = 4 * 1024 * 1024
MAX_EXPANDED = 16 * 1024 * 1024
MAX_FILE = 8 * 1024 * 1024
MAX_MEMBERS = 512


def _elf(data):
    if (len(data) < 64 or data[:7] != b'\x7fELF\x02\x01\x01'
            or struct.unpack_from('<HH', data, 16) != (3, 183)):
        raise ValueError('InputStream dependency must contain ARM64 ELF shared libraries.')


def _metadata(data):
    if len(data) > 65536 or b'<!DOCTYPE' in data.upper() or b'<!ENTITY' in data.upper():
        raise ValueError('Invalid InputStream metadata.')
    try:
        addon = ET.fromstring(data)
    except ET.ParseError as exc:
        raise ValueError('Invalid InputStream metadata.') from exc
    if addon.tag != 'addon' or addon.get('id') != ADDON or addon.get('version') != VERSION:
        raise ValueError('Pinned InputStream dependency version is missing or changed.')
    libraries = [e.get('library_linux') for e in addon.findall('extension')
                 if e.get('point') == 'kodi.inputstream']
    api = [e for e in addon.findall('requires/import')
           if e.get('addon') == 'kodi.binary.instance.inputstream']
    if libraries != [LIBRARY] or len(api) != 1 or api[0].get('version') != '3.3.0':
        raise ValueError('InputStream dependency is not the pinned Kodi 21 build.')


def _fingerprint(files):
    digest = hashlib.sha256()
    for name, data in sorted(files.items()):
        digest.update(name.encode('utf-8') + b'\0' + hashlib.sha256(data).digest())
    return digest.hexdigest()


def _validate_files(files):
    try:
        _metadata(files[ADDON + '/addon.xml'])
        _elf(files[ADDON + '/' + LIBRARY])
        _elf(files[ADDON + '/libcdm_aarch64_loader.so'])
    except KeyError as exc:
        raise ValueError('Incomplete InputStream dependency.') from exc
    if _fingerprint(files) != TREE_SHA256:
        raise ValueError('Pinned InputStream files changed; restore the official dependency.')


def _archive(blob):
    if len(blob) > MAX_ZIP:
        raise ValueError('InputStream archive exceeded its size limit.')
    if hashlib.sha256(blob).hexdigest() != SHA256:
        raise ValueError('Official InputStream checksum mismatch; nothing was installed.')
    files, seen, expanded = {}, set(), 0
    try:
        with zipfile.ZipFile(io.BytesIO(blob)) as archive:
            if len(archive.infolist()) > MAX_MEMBERS:
                raise ValueError('Too many InputStream archive members.')
            for item in archive.infolist():
                name = item.filename
                path = PurePosixPath(name)
                mode = item.external_attr >> 16
                parts = name.rstrip('/').split('/')
                if (not parts or parts[0] != ADDON or path.is_absolute() or name != item.orig_filename
                        or any(p in ('', '.', '..') for p in parts)
                        or '\\' in name or ':' in name or len(name) > 512
                        or any(ord(c) < 32 for c in name) or str(path) in seen
                        or item.flag_bits & 1 or stat.S_ISLNK(mode)
                        or stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR)
                        or (item.is_dir() and stat.S_ISREG(mode))
                        or (not item.is_dir() and stat.S_ISDIR(mode))):
                    raise ValueError('Unsafe path or type in InputStream archive.')
                seen.add(str(path))
                expanded += item.file_size
                if (item.file_size > MAX_FILE or expanded > MAX_EXPANDED
                        or item.file_size > max(1024, item.compress_size * 256)):
                    raise ValueError('InputStream archive exceeded its expansion limit.')
                if not item.is_dir():
                    files[name] = archive.read(item)
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError) as exc:
        raise ValueError('Invalid InputStream dependency archive.') from exc
    _validate_files(files)
    return files


def verify_installation(root=None):
    """Bounded, offline verification for image creation; never loads ARM code."""
    addons = Path(root) if root is not None else ROOT
    if addons.is_symlink():
        raise ValueError('Unsafe InputStream installation root.')
    target = addons / ADDON
    if target.is_symlink() or not target.is_dir():
        raise ValueError('Pinned InputStream dependency is required; run tools/fetch_inputstream.py.')
    files, directories, total, count = {}, set(), 0, 0
    for directory, dirs, names in os.walk(target, followlinks=False):
        for name in dirs + names:
            entry = Path(directory) / name
            info = entry.lstat()
            count += 1
            if count > MAX_MEMBERS or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
                raise ValueError('Unsafe installed InputStream dependency.')
            if stat.S_ISDIR(info.st_mode):
                directories.add(entry.relative_to(addons).as_posix())
            if stat.S_ISREG(info.st_mode):
                total += info.st_size
                if info.st_size > MAX_FILE or total > MAX_EXPANDED:
                    raise ValueError('Installed InputStream dependency exceeded its size limit.')
                files[entry.relative_to(addons).as_posix()] = entry.read_bytes()
    expected_dirs = {str(parent) for name in files for parent in PurePosixPath(name).parents
                     if str(parent) not in ('.', ADDON)}
    if directories != expected_dirs:
        raise ValueError('Unexpected installed InputStream directories.')
    _validate_files(files)
    return {'id': ADDON, 'version': VERSION, 'sha256': SHA256, 'tree_sha256': TREE_SHA256}


def install(blob, root=None):
    """Validate everything before replacing an existing dependency directory."""
    files = _archive(blob)
    addons = Path(root) if root is not None else ROOT
    if addons.is_symlink():
        raise ValueError('Unsafe InputStream installation root.')
    addons.mkdir(parents=True, exist_ok=True)
    target = addons / ADDON
    if target.is_symlink() or (target.exists() and not target.is_dir()):
        raise ValueError('Unsafe InputStream installation target.')
    with tempfile.TemporaryDirectory(prefix='.inputstream-', dir=addons) as temporary:
        stage = Path(temporary)
        for name, data in files.items():
            output = stage / name
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(data)
            output.chmod(0o755 if name.endswith(('/' + LIBRARY, '/libcdm_aarch64_loader.so')) else 0o644)
        verify_installation(stage)
        backup = stage / 'previous'
        if target.exists():
            target.rename(backup)
        try:
            (stage / ADDON).rename(target)
        except BaseException:
            if backup.exists():
                backup.rename(target)
            raise
    return verify_installation(addons)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', type=Path, help='Use an already downloaded official ZIP.')
    args = parser.parse_args()
    if args.archive:
        with args.archive.open('rb') as source:
            blob = source.read(MAX_ZIP + 1)
    else:
        with urlopen(URL, timeout=60) as response:
            blob = response.read(MAX_ZIP + 1)
    install(blob)
    print('Verified and installed InputStream Adaptive ' + VERSION + ' for LibreELEC ARM64.')


if __name__ == '__main__':
    main()
