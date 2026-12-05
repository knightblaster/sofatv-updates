#!/usr/bin/env python3
"""Build an app-only GitHub Release and sign it using an offline Ed25519 key.

Example: python3 tools/build_update.py --version 0.2.1 --repo owner/sofatv-updates
         --key /private/path/key.pem --out /path/to/release-assets
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile

SOURCE=Path(__file__).resolve().parents[1]


def build(release, repository, key, destination, tag=None):
    if not re.fullmatch(r'\d{1,4}\.\d{1,4}\.\d{1,4}',release):
        raise ValueError('Use a version such as 0.2.1')
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,99}/[A-Za-z0-9][A-Za-z0-9_.-]{0,99}',repository):
        raise ValueError('Use owner/repository')
    tag=tag or 'v'+release
    if not re.fullmatch(r'v[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}(?:-rc\.[0-9]{1,4})?',tag):
        raise ValueError('Use a tag such as v1.0.0 or v1.0.0-rc.1')
    key=Path(key).resolve();destination=Path(destination).resolve();destination.mkdir(parents=True,exist_ok=True)
    # Reject a key that doesn't match the trust anchor burned into the images.
    result=subprocess.run(['openssl','pkey','-in',str(key),'-pubout'],check=True,capture_output=True)
    if result.stdout.strip()!=(SOURCE/'tools/trusted-update.pem').read_bytes().strip():
        raise ValueError('This signing key does not match the image trust anchor.')
    package=destination/('SofaTV-app-'+release+'-rpi5-aarch64.zip')
    with zipfile.ZipFile(package,'w',zipfile.ZIP_DEFLATED,compresslevel=6) as archive:
        for addon in ('script.sofatv','skin.sofatv'):
            root=SOURCE/'addons'/addon
            for file in sorted(root.rglob('*')):
                if not file.is_file() or '__pycache__' in file.parts or file.suffix=='.pyc':continue
                relative=file.relative_to(root)
                value=file.read_bytes()
                if str(relative)=='addon.xml':
                    node=ET.fromstring(value);node.set('version',release)
                    value=ET.tostring(node,encoding='utf-8',xml_declaration=True)
                elif addon=='script.sofatv' and str(relative)=='resources/lib/core.py':
                    value=re.sub(rb"VERSION = '[0-9.]+'",("VERSION = '"+release+"'").encode(),value)
                archive.writestr(addon+'/'+relative.as_posix(),value)
    digest=hashlib.sha256(package.read_bytes()).hexdigest()
    manifest={'version':release,'bootstrap':1,'target':'rpi5-aarch64','sha256':digest,
              'bytes':package.stat().st_size,
              'url':'https://github.com/'+repository+'/releases/download/'+tag+'/'+package.name}
    path=destination/'sofatv-update.json';path.write_text(json.dumps(manifest,sort_keys=True,separators=(',',':'))+'\n')
    subprocess.run(['openssl','pkeyutl','-sign','-inkey',str(key),'-rawin','-in',str(path),
                    '-out',str(destination/'sofatv-update.sig')],check=True)
    print('Built signed app update:',package)
    print('Manifest target:',manifest['url'])
    return manifest


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--version',required=True);parser.add_argument('--repo',required=True)
    parser.add_argument('--key',required=True);parser.add_argument('--out',required=True)
    parser.add_argument('--tag',help='Separate release tag for a hardware-unqualified candidate')
    args=parser.parse_args();build(args.version,args.repo,args.key,args.out,args.tag)
