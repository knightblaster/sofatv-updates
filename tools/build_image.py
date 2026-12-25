#!/usr/bin/env python3
"""Rootless image assembly. Never opens a block device or flashes a card.

Run under nice -n 10 ionice -c 3. Requires e2fsprogs, Python 3.9+.
Official kernel, firmware and SYSTEM files are retained; boot configuration is
adapted for a dedicated selector and independent A/B system slots.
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
from fat_image import FatImage, configure_slot

BASE_SHA256='b250112d494e5c0305ad72faf4f6d35588aa68f5ea1536f520766aebb4184485'
BASE_NAME='LibreELEC-RPi5.aarch64-12.2.1.img.gz'
SOURCE=Path(__file__).resolve().parents[1]


def digest(path):
    h=hashlib.sha256()
    with open(path,'rb') as f:
        for block in iter(lambda:f.read(1024*1024),b''):h.update(block)
    return h.hexdigest()


def regular_file(path):
    path=Path(path)
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError('Only regular workspace files are accepted; devices are never opened.')


def copy_private_seed(seed,work):
    private_seed=Path(work)/'private-seed'
    shutil.rmtree(private_seed,ignore_errors=True)
    # Preserve relative systemd enablement links when cloning the public seed.
    shutil.copytree(seed,private_seed,symlinks=True)
    private_seed.chmod(0o700)
    return private_seed


def build(base,output,work,private_pcloud=None):
    base,output,work=Path(base),Path(output),Path(work)
    regular_file(base);regular_file(output)
    if work.is_symlink():raise ValueError('The build work directory must not be a link.')
    base,output,work=base.resolve(),output.resolve(),work.resolve()
    if base==output or work==base or work==output:
        raise ValueError('Source, output, and work paths must be distinct.')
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
    # Validate every fixed intermediate before opening any destination. Resolving
    # these paths first would silently follow a pre-existing workspace symlink.
    for name in ('sofatv.img','storage.ext4','boot-template.fat','boot-2.fat','boot-3.fat','selector.fat'):
        regular_file(work/name)
    for destination in (output.with_name(output.name+'.sha256'),output.with_name('build-manifest.json')):
        regular_file(destination)
    if base.parent==work and base.name in ('sofatv.img','storage.ext4','boot-template.fat','boot-2.fat','boot-3.fat','selector.fat'):
        raise ValueError('The source image cannot be a build intermediate.')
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
    template=work/'boot-template.fat'
    with image.open('rb') as src,template.open('wb') as dst:
        src.seek(boot_start*512);left=boot_size*512
        while left:
            block=src.read(min(left,1024*1024));dst.write(block);left-=len(block)
    slots={}
    for slot in (2,3):
        path=work/('boot-%d.fat'%slot);shutil.copyfile(template,path)
        boot_uuid=configure_slot(path,slot,storage_uuid)
        slots[slot]={'file':path,'uuid':boot_uuid,'sha256':digest(path)}
        subprocess.run(['fsck.fat','-n',str(path)],check=True)
    selector=work/'selector.fat'
    with selector.open('wb') as f:f.truncate(16*1024**2)
    subprocess.run(['mkfs.vfat','-F','16','-s','4','-n','SOFASELECT','-i','534f4601',str(selector)],check=True)
    fat=FatImage(selector)
    fat.write('autoboot.txt',b'[all]\ntryboot_a_b=1\nboot_partition=2\n[tryboot]\nboot_partition=3\n')
    fat.write('config.txt',b'# SofaTV A/B selector. System boots from partition 2 or 3.\n')
    subprocess.run(['fsck.fat','-n',str(selector)],check=True)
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
        private_seed=copy_private_seed(seed,work)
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
    # Four primary partitions; selector never overlaps either replaceable slot.
    partitions=[(8192,32768,0x0e,selector),(40960,1048576,0x0e,slots[2]['file']),
                (1089536,1048576,0x0e,slots[3]['file']),(2138112,size//512,0x83,storage)]
    mbr[446:510]=b'\0'*64
    for i,(start,sectors,kind,path) in enumerate(partitions):
        struct.pack_into('<B3sB3sII',mbr,446+i*16,0,b'\xfe\xff\xff',kind,b'\xfe\xff\xff',start,sectors)
    with open(image,'r+b') as dst:
        dst.seek(0);dst.write(mbr)
        dst.truncate(partitions[-1][0]*512+size)
        for start,sectors,kind,path in partitions:
            dst.seek(start*512)
            with open(path,'rb') as src:shutil.copyfileobj(src,dst,1024*1024)
        dst.flush();os.fsync(dst.fileno())
    print('Built dedicated selector, two independent system slots and persistent storage',flush=True)
    # Fixed 2 GiB storage deliberately skips LibreELEC's destructive first-boot mkfs.
    # This is enough for live-TV metadata. Recordings must use a separately selected drive.
    with open(image,'rb') as src,open(output,'wb') as raw:
        with gzip.GzipFile(filename='',mode='wb',fileobj=raw,compresslevel=1,mtime=0) as dst:
            shutil.copyfileobj(src,dst,1024*1024)
    checksum=digest(output)
    output.with_name(output.name+'.sha256').write_text(checksum+'  '+output.name+'\n')
    manifest={'name':'SofaTV','version':'2.0.0-rc.1','app_version':'1.99.1','target':'Raspberry Pi 5',
              'base':BASE_NAME,'base_sha256':BASE_SHA256,'upstream_boot_partition_sha256':boot_hash,
              'layout':'rpi5-ab-v1','storage_uuid':storage_uuid,
              'system_slots':{str(k):{key:value for key,value in v.items() if key!='file'} for k,v in slots.items()},
              'partitions':[{'number':i+1,'start_sector':start,'sectors':sectors,'type':kind} for i,(start,sectors,kind,path) in enumerate(partitions)],
              'image_sha256':checksum,'compressed_bytes':output.stat().st_size,
              'image_bytes':image.stat().st_size,'storage_bytes':size,
              'credentials_included':bool(private_pcloud),'hardware_boot_tested':False,
              'storage_expands_to_card':False,'minimum_card':'8 GB recommended; 16 GB or larger preferred',
              'kodi_startup_environment':{'MALLOC_MMAP_THRESHOLD_':'8192'},
              'allocator_profile':'Unmodified LibreELEC ARM startup defaults',
              'additional_allocator_overrides':{},
              'startup_environment_updated_by_app_ota':False,
              'system_ota_supported':True,'system_rollback_hardware_tested':False,
              'eeprom_updates_included':False}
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
