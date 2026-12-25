#!/usr/bin/env python3
"""Image-installed A/B updater. Independent of replaceable app code.

Partition 1 is a small boot selector; 2/3 contain independent LibreELEC boot
files, kernel and squashfs SYSTEM. Partition 4 is persistent user storage.
Only the inactive slot is written. The Pi firmware's one-shot tryboot selects
it once; normal restart/power cycling returns to the committed slot until
this helper observes a healthy UI on the same boot for two minutes.
EEPROM updates are deliberately outside this protocol.
"""
import contextlib
import fcntl
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import time
from urllib.request import Request, urlopen
from urllib.parse import urlsplit

from ota import atomic, read_json, file_hash, repository_asset, version, UpdateError

HELPER_VERSION=1
SLOT_BYTES=512*1024*1024
MAX_DOWNLOAD=400*1024*1024
HEALTH_SECONDS=120


def selector(active):
    if active not in (2,3):raise UpdateError('Invalid committed system slot.')
    return '[all]\ntryboot_a_b=1\nboot_partition=%d\n[tryboot]\nboot_partition=%d\n'%(active,5-active)


def dt_integer(path):
    try:
        value=Path(path).read_bytes()
        return struct.unpack('>I',value)[0] if len(value)==4 else None
    except OSError:return None


def verify(raw, signature, key, repository):
    if len(raw)>65536 or len(signature)!=64:raise UpdateError('Invalid system signature.')
    with tempfile.TemporaryDirectory() as directory:
        root=Path(directory);(root/'manifest').write_bytes(raw);(root/'sig').write_bytes(signature)
        result=subprocess.run(['openssl','pkeyutl','-verify','-pubin','-inkey',str(key),'-rawin',
            '-in',str(root/'manifest'),'-sigfile',str(root/'sig')],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        if result.returncode:raise UpdateError('System signature verification failed. The running system was kept.')
    try:
        value=json.loads(raw)
        if value['schema']!=1 or value['target']!='rpi5-ab-v1' or type(value['helper']) is not int or not 1<=value['helper']<=HELPER_VERSION:raise ValueError()
        version(value['version'])
        if not repository_asset(repository,value['url']):raise ValueError()
        if type(value['bytes']) is not int or not 1<=value['bytes']<=MAX_DOWNLOAD or type(value['uncompressed_bytes']) is not int or value['uncompressed_bytes']!=SLOT_BYTES:raise ValueError()
        for field in ('sha256','slot2_sha256','slot3_sha256'):
            if not re.fullmatch('[a-f0-9]{64}',value[field]):raise ValueError()
        if not re.fullmatch(r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}',value['storage_uuid']):raise ValueError()
        if not isinstance(value['minimum_app'],str):raise ValueError()
        version(value['minimum_app'])
        return value
    except (ValueError,KeyError,TypeError,OverflowError):raise UpdateError('This system update is incompatible or invalid.') from None


class SystemOTA:
    def __init__(self, root='/storage/.config/sofatv', opener=urlopen, runner=subprocess.run, device_tree='/proc/device-tree/chosen/bootloader'):
        self.root=Path(root);self.data=self.root/'system-ota';self.data.mkdir(parents=True,exist_ok=True)
        self.opener=opener;self.runner=runner;self.dt=Path(device_tree)
        self.key=self.root/'trusted-update.pem'

    def repository(self):
        source=read_json(self.root/'update-source.json',{})
        value=source.get('repository','')
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,99}/[A-Za-z0-9][A-Za-z0-9_.-]{0,99}',value):raise UpdateError('Set the GitHub update repository first.')
        return value

    def fetch(self, url, maximum):
        if urlsplit(url).scheme!='https':raise UpdateError('System updates require HTTPS.')
        try:
            with self.opener(Request(url,headers={'User-Agent':'SofaTV-System/1'}),timeout=30) as response:
                if urlsplit(response.geturl()).scheme!='https':raise UpdateError('Insecure system update redirect.')
                data=response.read(maximum+1)
                if len(data)>maximum:raise UpdateError('System metadata is too large.')
                return data
        except UpdateError:raise
        except Exception:raise UpdateError('System update check failed. Your running system was kept.') from None

    def status(self):
        journal=read_json(self.data/'journal.json',{})
        staged=read_json(self.data/'staged.json',{})
        current=read_json(self.root/'system-version.json',{})
        slot=dt_integer(self.dt/'partition')
        ready=bool(slot in (2,3) and journal.get('phase')=='trial' and journal.get('previous_slot')==slot and journal.get('slot')==5-slot)
        return {'state':journal.get('phase','idle'),'message':journal.get('message','Signed system updates use an inactive boot slot.'),
            'current_slot':slot,'version':current.get('version','unknown'),'available':journal.get('version','') if ready else staged.get('version',''),
            'restart_ready':ready,'prepared_operation':journal.get('operation','install') if ready else '',
            'can_install':ready or bool(staged and slot in (2,3) and journal.get('phase') not in ('writing','trial','committing')),
            'rollback_available':bool(journal.get('phase')=='committed' and journal.get('previous_slot') in (2,3))}

    def check(self, app_version):
        journal=read_json(self.data/'journal.json',{})
        if journal.get('phase') in ('writing','trial','committing'):
            if journal.get('phase')=='trial' and journal.get('operation','install')=='install':
                # Keep the exact signed metadata bound to a prepared slot. A
                # later feed check must not strand its safe restart retry.
                return self._validated(app_version)
            raise UpdateError('A prepared system is waiting for restart or recovery. Open System updates when both televisions are idle.')
        repository=self.repository();source=read_json(self.root/'update-source.json',{})
        if source.get('channel')=='beta':
            rows=json.loads(self.fetch('https://api.github.com/repos/'+repository+'/releases?per_page=20',2*1024*1024))
            if not isinstance(rows,list) or len(rows)>20:raise UpdateError('Invalid system release listing.')
            pairs=[]
            for row in rows:
                if not isinstance(row,dict) or row.get('draft') is not False:continue
                assets={a.get('name'):a.get('browser_download_url') for a in row.get('assets',[]) if isinstance(a,dict)}
                if all(name in assets for name in ('sofatv-system.json','sofatv-system.sig')):
                    if all(repository_asset(repository,assets[name],name) for name in ('sofatv-system.json','sofatv-system.sig')):
                        pairs.append((assets['sofatv-system.json'],assets['sofatv-system.sig']))
        else:
            base='https://github.com/'+repository+'/releases/latest/download/'
            pairs=[(base+'sofatv-system.json',base+'sofatv-system.sig')]
        best=None
        for address,sig_address in pairs:
            raw=self.fetch(address,65536);sig=self.fetch(sig_address,64);meta=verify(raw,sig,self.key,repository)
            if version(meta['minimum_app'])>version(app_version):continue
            if not best or version(meta['version'])>version(best[0]['version']):best=(meta,raw,sig)
        current=read_json(self.root/'system-version.json',{}).get('version','0.0.0')
        if not best or version(best[0]['version'])<=version(current):return None
        meta,raw,sig=best
        # A source/channel change cannot silently select stale metadata.
        (self.data/'manifest.json').write_bytes(raw);(self.data/'manifest.sig').write_bytes(sig)
        atomic(self.data/'staged.json',dict(meta,repository=repository,channel=source.get('channel','stable')))
        return meta

    def _validated(self, app_version):
        meta=verify((self.data/'manifest.json').read_bytes(),(self.data/'manifest.sig').read_bytes(),self.key,self.repository())
        staged=read_json(self.data/'staged.json',{})
        source=read_json(self.root/'update-source.json',{})
        if staged.get('repository')!=self.repository() or staged.get('channel')!=source.get('channel','stable') or staged.get('sha256')!=meta['sha256']:
            raise UpdateError('Check for system updates again after changing the update source.')
        if version(app_version)<version(meta['minimum_app']):raise UpdateError('Install the required app update first.')
        return meta

    def download(self, meta, allowed=lambda:True):
        if urlsplit(meta['url']).scheme!='https':raise UpdateError('System updates require HTTPS.')
        target=self.data/'boot.img.gz'
        if target.exists() and target.stat().st_size==meta['bytes'] and file_hash(target)==meta['sha256']:return target
        partial=self.data/'boot.download'
        try:
            if shutil.disk_usage(self.data).free<SLOT_BYTES+meta['bytes']+128*1024*1024:raise UpdateError('Free at least 1 GB of internal space for the system update.')
            h=hashlib.sha256();size=0
            with self.opener(Request(meta['url'],headers={'User-Agent':'SofaTV-System/1'}),timeout=30) as response,partial.open('wb') as output:
                if urlsplit(response.geturl()).scheme!='https':raise UpdateError('Insecure system download redirect.')
                while block:=response.read(1024*1024):
                    if not allowed():raise UpdateError('System update paused because the box is busy. Check again when idle.')
                    size+=len(block)
                    if size>meta['bytes']:raise UpdateError('The system download exceeds its signed size.')
                    h.update(block);output.write(block)
                output.flush();os.fsync(output.fileno())
            if size!=meta['bytes'] or h.hexdigest()!=meta['sha256']:raise UpdateError('System download verification failed.')
            os.replace(partial,target);return target
        except UpdateError:raise
        except Exception:raise UpdateError('System download interrupted. Your running system was kept.') from None
        finally:partial.unlink(missing_ok=True)

    @contextlib.contextmanager
    def lock(self):
        with (self.data/'operation.lock').open('a+b') as lock:
            try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:raise UpdateError('A system update is already running.') from None
            yield

    def layout(self):
        slot=dt_integer(self.dt/'partition')
        if slot not in (2,3):raise UpdateError('System OTA requires a SofaTV 2.0 A/B image. Reflash once to enable it.')
        # /flash is the currently mounted slot. Never accept a caller-provided disk.
        mounts=Path('/proc/mounts').read_text().splitlines()
        source=next((line.split()[0] for line in mounts if line.split()[1]=='/flash'),'')
        match=re.fullmatch(r'(/dev/mmcblk[0-9]+p|/dev/sd[a-z])([23])',source)
        if not match or int(match[2])!=slot:raise UpdateError('The running system disk could not be identified safely.')
        prefix=match[1];disk=prefix[:-1] if prefix.endswith('p') else prefix
        if not stat.S_ISBLK(Path(disk).stat().st_mode):raise UpdateError('Invalid system disk.')
        with open(disk,'rb') as f:mbr=f.read(512)
        if mbr[510:512]!=b'\x55\xaa':raise UpdateError('Invalid system partition layout.')
        expected=[(8192,32768,0x0e),(40960,1048576,0x0e),(1089536,1048576,0x0e),(2138112,4194304,0x83)]
        for i,(start,size,kind) in enumerate(expected):
            entry=mbr[446+i*16:462+i*16]
            if entry[4]!=kind or struct.unpack_from('<II',entry,8)!=(start,size):raise UpdateError('Unsupported system partition layout. Reflash the current image.')
        return slot,prefix

    def _selector(self, prefix, active):
        mount=Path('/run/sofatv-selector');mount.mkdir(exist_ok=True)
        self.runner(['mount','-t','vfat','-o','rw,nosuid,nodev,noexec',prefix+'1',str(mount)],check=True,capture_output=True)
        try:
            path=mount/'autoboot.txt';temporary=mount/'autoboot.new'
            with temporary.open('w') as f:f.write(selector(active));f.flush();os.fsync(f.fileno())
            os.replace(temporary,path)
            fd=os.open(mount,os.O_RDONLY)
            try:os.fsync(fd)
            finally:os.close(fd)
        finally:self.runner(['umount',str(mount)],check=True,capture_output=True)

    @contextlib.contextmanager
    def _inactive_target(self, prefix, active, inactive, read_only=False):
        """Open only an unmounted inactive block node, rejecting device aliases."""
        if active not in (2,3) or inactive!=5-active:
            raise UpdateError('Refusing to write the running system slot.')
        target=Path(prefix+str(inactive))
        if target.is_symlink():raise UpdateError('The inactive slot must be a direct block device.')
        fd=os.open(target,(os.O_RDONLY if read_only else os.O_RDWR)|getattr(os,'O_NOFOLLOW',0))
        try:
            actual=os.fstat(fd);running=os.stat(prefix+str(active))
            if not stat.S_ISBLK(actual.st_mode) or not stat.S_ISBLK(running.st_mode) or actual.st_rdev==running.st_rdev:
                raise UpdateError('Refusing to write an active or invalid system device.')
            for line in Path('/proc/mounts').read_text().splitlines():
                fields=line.split()
                if not fields:continue
                try:mounted=os.stat(fields[0])
                except OSError:continue
                if stat.S_ISBLK(mounted.st_mode) and mounted.st_rdev==actual.st_rdev:
                    raise UpdateError('The inactive system slot is mounted. Unmount it before updating.')
            with os.fdopen(fd,'rb' if read_only else 'r+b',buffering=0) as output:
                fd=None;yield output
        finally:
            if fd is not None:os.close(fd)

    def _prepared_hash(self,prefix,active,inactive,allowed=lambda:True):
        digest=hashlib.sha256();remaining=SLOT_BYTES
        with self._inactive_target(prefix,active,inactive,read_only=True) as source:
            while remaining:
                if not allowed():raise UpdateError('The verified system is kept ready. Restart was deferred because a television became busy.')
                block=source.read(min(1024*1024,remaining))
                if not block:raise UpdateError('The prepared inactive system is incomplete.')
                digest.update(block);remaining-=len(block)
        return digest.hexdigest()

    def _reuse_trial(self,journal,slot,prefix,expected,allowed):
        if (journal.get('phase')!='trial' or journal.get('previous_slot')!=slot or
                journal.get('slot')!=5-slot or not isinstance(expected,str) or not re.fullmatch('[a-f0-9]{64}',expected)):
            raise UpdateError('The prepared system does not match this running slot. No restart was requested.')
        if self._prepared_hash(prefix,slot,5-slot,allowed)!=expected:
            raise UpdateError('The prepared system failed read-back verification. The running system was kept.')
        if self.layout()!=(slot,prefix):raise UpdateError('The running disk changed. No restart was requested.')
        return True

    def install(self, app_version, allowed=lambda:True):
        from fat_image import configure_slot
        with self.lock():
            if not allowed():raise UpdateError('Stop watching and wait for recordings or uploads before installing.')
            slot,prefix=self.layout();inactive=5-slot
            journal=read_json(self.data/'journal.json',{})
            if journal.get('phase')=='trial' and journal.get('operation')=='rollback':
                return self._reuse_trial(journal,slot,prefix,journal.get('target_sha256'),allowed)
            meta=self._validated(app_version)
            if journal.get('phase')=='trial':
                expected=meta['slot%d_sha256'%inactive]
                if (journal.get('version')!=meta['version'] or
                        journal.get('source_sha256',meta.get('sha256'))!=meta.get('sha256') or
                        journal.get('target_sha256',expected)!=expected):
                    raise UpdateError('The prepared system differs from the signed update. No restart was requested.')
                return self._reuse_trial(journal,slot,prefix,expected,allowed)
            if journal.get('phase') in ('writing','trial','committing'):raise UpdateError('Finish or recover the pending system update first.')
            compressed=self.download(meta,allowed);prepared=self.data/'prepared.fat'
            try:
                size=0
                with gzip.open(compressed,'rb') as src,prepared.open('wb') as dst:
                    while block:=src.read(1024*1024):
                        size+=len(block)
                        if size>SLOT_BYTES:raise UpdateError('The system image exceeds its signed size.')
                        dst.write(block)
                if size!=SLOT_BYTES:raise UpdateError('The system image is incomplete.')
                configure_slot(prepared,inactive,meta['storage_uuid'])
                expected=meta['slot%d_sha256'%inactive]
                if file_hash(prepared)!=expected:raise UpdateError('The prepared system slot does not match its signed checksum.')
                if not allowed():raise UpdateError('System installation deferred because the box is busy.')
                # Recheck the live slot immediately before any block-device write.
                if self.layout()!=(slot,prefix):raise UpdateError('The running disk changed. No update was installed.')
                target=Path(prefix+str(inactive))
                with self._inactive_target(prefix,slot,inactive) as dst,prepared.open('rb') as src:
                    atomic(self.data/'journal.json',{'phase':'writing','operation':'install','slot':inactive,'previous_slot':slot,'version':meta['version'],
                        'source_sha256':meta.get('sha256'),'target_sha256':expected,'message':'Writing inactive system slot.'})
                    shutil.copyfileobj(src,dst,1024*1024);os.fsync(dst.fileno())
                h=hashlib.sha256()
                with target.open('rb',buffering=0) as f:
                    remaining=SLOT_BYTES
                    while remaining:
                        block=f.read(min(1024*1024,remaining))
                        if not block:raise UpdateError('The written system slot is incomplete.')
                        h.update(block);remaining-=len(block)
                if h.hexdigest()!=expected:raise UpdateError('The inactive slot failed read-back verification.')
                atomic(self.data/'journal.json',{'phase':'trial','operation':'install','slot':inactive,'previous_slot':slot,'version':meta['version'],
                    'source_sha256':meta.get('sha256'),'target_sha256':expected,
                    'message':'Verified system update is ready. Choose Restart prepared system when both televisions are idle.'})
                return True
            except Exception:
                current=read_json(self.data/'journal.json',{})
                if current.get('phase')=='writing':atomic(self.data/'journal.json',dict(current,phase='failed',message='Inactive slot write failed. The committed system was kept.'))
                raise
            finally:prepared.unlink(missing_ok=True)

    def reboot_trial(self):
        if read_json(self.data/'journal.json',{}).get('phase')!='trial':raise UpdateError('No verified test boot is ready.')
        self.runner(['reboot','0 tryboot'],check=True)

    def rollback(self):
        with self.lock():
            journal=read_json(self.data/'journal.json',{});slot,prefix=self.layout()
            if journal.get('phase')=='trial' and journal.get('operation')=='rollback':
                return self._reuse_trial(journal,slot,prefix,journal.get('target_sha256'),lambda:True)
            previous=journal.get('previous_slot')
            if journal.get('phase')!='committed' or previous not in (2,3) or previous==slot:raise UpdateError('A previous committed system is unavailable.')
            # The previous slot is tested once, with automatic fallback to current.
            previous_hash=self._prepared_hash(prefix,slot,previous)
            atomic(self.data/'journal.json',{'phase':'trial','operation':'rollback','slot':previous,'previous_slot':slot,'version':journal.get('previous_version','0.0.0'),
                'target_sha256':previous_hash,'message':'The previous system is ready. Choose Restart prepared system when both televisions are idle.'})
            return True

    def health(self, clock=time.monotonic, sleep=time.sleep, timeout=240):
        journal=read_json(self.data/'journal.json',{})
        if journal.get('phase') not in ('trial','writing','committing'):return True
        slot,prefix=self.layout();trial=dt_integer(self.dt/'tryboot')==1
        if journal.get('phase')=='committing' and slot==journal.get('slot') and not trial:
            # The selector already survived a normal boot into the new slot.
            # Finish bookkeeping after a power cut between selector/version/
            # journal writes; do not rewrite FAT or claim those writes atomic.
            self._finish_commit(journal,slot);return True
        if slot!=journal.get('slot') or not trial:
            if journal.get('phase')=='committing' and journal.get('previous_version'):
                atomic(self.root/'system-version.json',{'version':journal['previous_version'],'slot':slot})
            atomic(self.data/'journal.json',dict(journal,phase='rolled-back',message='The previous system was restored; the test update was not committed.'))
            return True
        if journal.get('phase')=='writing':
            # A partially written slot was never read-back verified. Even a
            # manually requested test boot must not turn it into a commit.
            atomic(self.data/'journal.json',dict(journal,phase='failed',message='An unverified system slot was not committed; returning to the previous system.'))
            self.runner(['reboot'],check=True);return False
        boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip()
        start=clock();healthy_since=None
        while clock()-start<timeout:
            heartbeat=read_json(self.root/'system-heartbeat.json',{})
            try:
                okay=(isinstance(heartbeat,dict) and heartbeat.get('boot_id')==boot_id and heartbeat.get('ui_ready') is True
                      and isinstance(heartbeat.get('time'),(int,float)) and not isinstance(heartbeat.get('time'),bool)
                      and 0<=time.time()-heartbeat['time']<15)
            except (TypeError,ValueError,OverflowError):okay=False
            if okay:
                if healthy_since is None:healthy_since=clock()
                if clock()-healthy_since>=HEALTH_SECONDS:
                    previous=journal.get('previous_version') or read_json(self.root/'system-version.json',{}).get('version','0.0.0')
                    journal=dict(journal,phase='committing',previous_version=previous,
                        message='Healthy system verified; committing boot selection.')
                    atomic(self.data/'journal.json',journal)
                    self._selector(prefix,slot)
                    self._finish_commit(journal,slot)
                    return True
            else:healthy_since=None
            sleep(2)
        # Never change the selector on failure. A normal reboot clears tryboot.
        atomic(self.data/'journal.json',dict(journal,phase='failed',message='System health check failed; returning to the previous system.'))
        self.runner(['reboot'],check=True);return False

    def _finish_commit(self,journal,slot):
        atomic(self.root/'system-version.json',{'version':journal['version'],'slot':slot})
        atomic(self.data/'journal.json',dict(journal,phase='committed',message='System update verified and committed.'))
        (self.data/'staged.json').unlink(missing_ok=True)
        (self.data/'boot.img.gz').unlink(missing_ok=True)


def bootstrap_health(engine):
    """A test boot must recover even if health validation itself raises."""
    try:
        return engine.health()
    except Exception:
        journal=read_json(engine.data/'journal.json',{})
        if (isinstance(journal,dict) and journal.get('phase') in ('trial','writing','committing')
            and dt_integer(engine.dt/'tryboot')==1 and dt_integer(engine.dt/'partition')==journal.get('slot')):
            engine.runner(['reboot'],check=False)
        return False


if __name__=='__main__':
    if len(sys.argv)!=2 or sys.argv[1]!='health':sys.exit(1)
    engine=SystemOTA(Path(__file__).resolve().parent)
    sys.exit(0 if bootstrap_health(engine) else 1)
