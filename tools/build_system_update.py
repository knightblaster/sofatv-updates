#!/usr/bin/env python3
"""Sign a system-only A/B payload; persistent storage is never packaged."""
import argparse
import gzip
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess

SOURCE=Path(__file__).resolve().parents[1]


def digest(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        while block:=f.read(1024*1024):h.update(block)
    return h.hexdigest()


def build(work, out, version, tag, repository, key):
    if not re.fullmatch(r'\d{1,4}\.\d{1,4}\.\d{1,4}',version):raise ValueError('Invalid numeric version')
    if not re.fullmatch(r'v\d+\.\d+\.\d+(?:-rc\.\d+)?',tag):raise ValueError('Invalid release tag')
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+',repository):raise ValueError('Invalid repository')
    work,out=Path(work),Path(out);out.mkdir(parents=True,exist_ok=True)
    a,b=work/'boot-2.fat',work/'boot-3.fat'
    if not a.is_file() or not b.is_file() or a.stat().st_size!=512*1024**2 or b.stat().st_size!=512*1024**2:
        raise ValueError('Build the A/B image first')
    from fat_image import FatImage
    commands=FatImage(a).read('cmdline.txt').decode().split()
    storage=next(arg[10:] for arg in commands if arg.startswith('disk=UUID='))
    result=subprocess.run(['openssl','pkey','-in',str(key),'-pubout'],check=True,capture_output=True)
    if result.stdout.strip()!=(SOURCE/'tools/trusted-update.pem').read_bytes().strip():raise ValueError('Wrong signing key')
    payload=out/('SofaTV-system-'+version+'-rpi5-ab.img.gz')
    with a.open('rb') as src,payload.open('wb') as raw:
        with gzip.GzipFile(filename='',mode='wb',fileobj=raw,mtime=0,compresslevel=1) as dst:shutil.copyfileobj(src,dst,1024*1024)
    value={'schema':1,'helper':1,'target':'rpi5-ab-v1','version':version,'minimum_app':'1.99.1',
        'url':'https://github.com/'+repository+'/releases/download/'+tag+'/'+payload.name,
        'bytes':payload.stat().st_size,'uncompressed_bytes':a.stat().st_size,'sha256':digest(payload),
        'slot2_sha256':digest(a),'slot3_sha256':digest(b),'storage_uuid':storage}
    manifest=out/'sofatv-system.json';manifest.write_text(json.dumps(value,sort_keys=True,separators=(',',':'))+'\n')
    subprocess.run(['openssl','pkeyutl','-sign','-inkey',str(key),'-rawin','-in',str(manifest),'-out',str(out/'sofatv-system.sig')],check=True)
    return value


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('work','out','version','tag','repository','key'):parser.add_argument('--'+name,required=True)
    args=parser.parse_args();print(json.dumps(build(**vars(args)),indent=2))
