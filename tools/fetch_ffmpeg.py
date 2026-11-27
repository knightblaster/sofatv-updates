#!/usr/bin/env python3
"""Restore the pinned official LibreELEC ARM recording tools in a Git checkout."""
import hashlib
import io
from pathlib import Path, PurePosixPath
import stat
from urllib.request import urlopen
import zipfile

URL='https://addons.libreelec.tv/12.2.0/ARMv8/aarch64/tools.ffmpeg-tools/tools.ffmpeg-tools-12.2.0.3.zip'
SHA256='022db02237d0bf71a20baabbc82f3759bb3bbcd560429aeaafa8874436e10fb3'
ROOT=Path(__file__).resolve().parents[1]/'addons'


def install(blob):
    if hashlib.sha256(blob).hexdigest()!=SHA256:
        raise ValueError('Official FFmpeg Tools checksum mismatch; nothing was installed.')
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        for item in archive.infolist():
            path=PurePosixPath(item.filename)
            if (not path.parts or path.parts[0]!='tools.ffmpeg-tools' or path.is_absolute()
                or '..' in path.parts or '\\' in item.filename or stat.S_ISLNK(item.external_attr>>16)):
                raise ValueError('Unexpected path in the official dependency archive.')
        archive.extractall(ROOT)
    for name in ('ffmpeg','ffprobe'):
        (ROOT/'tools.ffmpeg-tools/bin'/name).chmod(0o755)
    print('Verified and installed FFmpeg Tools 12.2.0.3 for LibreELEC ARMv8/aarch64.')


if __name__=='__main__':
    with urlopen(URL,timeout=60) as response:
        blob=response.read(64*1024*1024+1)
    if len(blob)>64*1024*1024:
        raise ValueError('Dependency archive exceeded its size limit.')
    install(blob)
