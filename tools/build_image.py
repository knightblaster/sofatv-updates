#!/usr/bin/env python3
"""Rootless image assembly. Never opens a block device or flashes a card.

Run under nice -n 10 ionice -c 3. Requires e2fsprogs, Python 3.9+.
The official FAT boot partition, kernel and SYSTEM are copied byte-for-byte.
Only a new preconfigured ext4 STORAGE partition and its MBR size are supplied.
"""
import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import uuid

BASE_SHA256='b250112d494e5c0305ad72faf4f6d35588aa68f5ea1536f520766aebb4184485'
BASE_NAME='LibreELEC-RPi5.aarch64-12.2.1.img.gz'
SOURCE=Path(__file__).resolve().parents[1]


def digest(path):
    h=hashlib.sha256()
    with open(path,'rb') as f:
        for block in iter(lambda:f.read(1024*1024),b''):h.update(block)
    return h.hexdigest()


def regular_file(path):
    if path.exists() and not path.is_file():
        raise ValueError('Only regular workspace files are accepted; devices are never opened.')


def build(base,output,work,private_pcloud=None):
    base,output,work=Path(base).resolve(),Path(output).resolve(),Path(work).resolve()
    regular_file(base);regular_file(output)
    if not output.name.endswith('.img.gz'):
        raise ValueError('The output must end in .img.gz')
    if digest(base)!=BASE_SHA256:
        raise ValueError('The official base image does not match the pinned SHA256 checksum.')
    output.parent.mkdir(parents=True,exist_ok=True)
    work.mkdir(parents=True,exist_ok=True)
    if private_pcloud:
        output.parent.chmod(0o700);work.chmod(0o700)
    image=work/'sofatv.img'
    storage=work/'storage.ext4'
    regular_file(image);regular_file(storage)
    with gzip.open(base,'rb') as src,open(image,'wb') as dst:shutil.copyfileobj(src,dst,1024*1024)
    with open(image,'rb') as f:
        mbr=bytearray(f.read(512))
        assert mbr[510:512]==b'\x55\xaa'
        boot_start,boot_size=struct.unpack_from('<II',mbr,446+8)
        storage_start,original_size=struct.unpack_from('<II',mbr,462+8)
        assert boot_start==8192 and boot_size==1048576 and storage_start==1056768
        f.seek(storage_start*512+1024+104)
        storage_uuid=str(uuid.UUID(bytes=f.read(16)))
        f.seek(boot_start*512)
        h=hashlib.sha256()
        left=boot_size*512
        while left:
            data=f.read(min(left,1024*1024));h.update(data);left-=len(data)
        boot_hash=h.hexdigest()
    subprocess.run(['python3',str(SOURCE/'tools/prepare_seed.py')],check=True)
    seed=SOURCE/'image-seed'
    assert not (seed/'.please_resize_me').exists()
    assert not list(seed.rglob('provider.json')),'Release seed must not contain credentials'
    assert not list(seed.rglob('pcloud.json')),'Public seed must not contain pCloud credentials'
    if private_pcloud:
        # Personalized images are local-only. Never put secrets in the reusable source seed.
        if 'private' not in output.name.lower():
            raise ValueError('A personalized image filename must contain private.')
        import sys
        sys.path.insert(0,str(SOURCE/'addons/script.sofatv'))
        from resources.lib.cloud import validate_config
        values=json.loads(Path(private_pcloud).read_text())
        config=validate_config(values);config['userid']=int(values['userid'])
        if config['userid']<=0:raise ValueError('Verified pCloud identity required')
        private_seed=work/'private-seed'
        shutil.rmtree(private_seed,ignore_errors=True)
        shutil.copytree(seed,private_seed)
        private_seed.chmod(0o700)
        seed=private_seed
        profile=seed/'.kodi/userdata/addon_data/script.sofatv'
        profile.mkdir(parents=True,exist_ok=True,mode=0o700)
        fd=os.open(profile/'pcloud.json',os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600)
        with os.fdopen(fd,'w') as f:json.dump(config,f)
    size=2*1024**3
    with open(storage,'wb') as f:f.truncate(size)
    subprocess.run(['mkfs.ext4','-F','-q','-m','0','-L','STORAGE','-U',storage_uuid,
                    '-E','lazy_itable_init=0,lazy_journal_init=0','-d',str(seed),str(storage)],check=True)
    subprocess.run(['e2fsck','-fn',str(storage)],check=True)
    sectors=size//512
    # MBR start/type are retained. LBA size is authoritative; saturated CHS is standard.
    struct.pack_into('<I',mbr,462+12,sectors)
    mbr[462+5:462+8]=b'\xfe\xff\xff'
    with open(image,'r+b') as dst:
        dst.seek(0);dst.write(mbr)
        dst.truncate(storage_start*512+size)
        dst.seek(storage_start*512)
        with open(storage,'rb') as src:shutil.copyfileobj(src,dst,1024*1024)
        dst.flush();os.fsync(dst.fileno())
    with open(image,'rb') as f:
        f.seek(boot_start*512)
        h=hashlib.sha256();left=boot_size*512
        while left:
            data=f.read(min(left,1024*1024));h.update(data);left-=len(data)
    assert h.hexdigest()==boot_hash,'Upstream boot partition was changed'
    print('Verified: official boot partition is byte-for-byte unchanged',flush=True)
    # Fixed 2 GiB storage deliberately skips LibreELEC's destructive first-boot mkfs.
    # This is enough for live-TV metadata. Recordings must use a separately selected drive.
    with open(image,'rb') as src,open(output,'wb') as raw:
        with gzip.GzipFile(filename='',mode='wb',fileobj=raw,compresslevel=1,mtime=0) as dst:
            shutil.copyfileobj(src,dst,1024*1024)
    checksum=digest(output)
    output.with_name(output.name+'.sha256').write_text(checksum+'  '+output.name+'\n')
    manifest={'name':'SofaTV','version':'1.5.0-rc.2','app_version':'1.4.92','target':'Raspberry Pi 5',
              'base':BASE_NAME,'base_sha256':BASE_SHA256,'boot_partition_sha256':boot_hash,
              'image_sha256':checksum,'compressed_bytes':output.stat().st_size,
              'image_bytes':image.stat().st_size,'storage_bytes':size,
              'credentials_included':bool(private_pcloud),'hardware_boot_tested':False,
              'storage_expands_to_card':False,'minimum_card':'8 GB recommended; 16 GB or larger preferred',
              'kodi_startup_environment':{'MALLOC_MMAP_THRESHOLD_':'8192'},
              'allocator_profile':'Unmodified LibreELEC ARM startup defaults',
              'additional_allocator_overrides':{},
              'startup_environment_updated_by_app_ota':False}
    output.with_name('build-manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
    if private_pcloud:
        output.chmod(0o600)
        shutil.rmtree(private_seed)
    print(json.dumps(manifest,indent=2),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base',required=True)
    parser.add_argument('--output',required=True)
    parser.add_argument('--work',required=True)
    parser.add_argument('--private-pcloud-config',help='Local-only verified credentials; output filename must contain private')
    args=parser.parse_args()
    build(args.base,args.output,args.work,args.private_pcloud_config)
