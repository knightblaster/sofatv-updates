"""Signed app-only OTA. Also copied outside the add-on as the stable boot helper.

Trust stays in /storage/.config/sofatv/trusted-update.pem. Update archives may
replace only the two SofaTV add-ons, never the helper, key, account or timers.
"""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import tempfile
import time
from urllib.parse import urlsplit, unquote
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET
import zipfile

BOOTSTRAP_VERSION=1
TARGET='rpi5-aarch64'
ADDONS=('script.sofatv','skin.sofatv')
MAX_PACKAGE=32*1024*1024


class UpdateError(Exception):
    pass


def version(value):
    if not isinstance(value,str) or not re.fullmatch(r'\d{1,4}\.\d{1,4}\.\d{1,4}',value):
        raise UpdateError('The update version is invalid.')
    return tuple(map(int,value.split('.')))


def atomic(path, value):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    fd,name=tempfile.mkstemp(dir=path.parent,prefix='.ota-')
    try:
        with os.fdopen(fd,'w') as f:
            json.dump(value,f,sort_keys=True);f.flush();os.fsync(f.fileno())
        os.replace(name,path)
        directory=os.open(path.parent,os.O_RDONLY)
        try:os.fsync(directory)
        finally:os.close(directory)
    finally:
        if os.path.exists(name):os.unlink(name)


def read_json(path, default=None):
    try:return json.loads(Path(path).read_text())
    except (ValueError,OSError):return default


def file_hash(path):
    h=hashlib.sha256()
    with open(path,'rb') as f:
        for block in iter(lambda:f.read(1024*1024),b''):h.update(block)
    return h.hexdigest()


def installed_version(storage):
    try:return ET.parse(Path(storage)/'.kodi/addons/script.sofatv/addon.xml').getroot().get('version')
    except (OSError,ET.ParseError):return '0.0.0'


def verify_manifest(raw, signature, key, expected_target=TARGET):
    if len(raw)>65536 or len(signature)!=64:
        raise UpdateError('The update signature or manifest is invalid.')
    with tempfile.TemporaryDirectory() as d:
        manifest=Path(d)/'manifest';sig=Path(d)/'signature'
        manifest.write_bytes(raw);sig.write_bytes(signature)
        result=subprocess.run(['openssl','pkeyutl','-verify','-pubin','-inkey',str(key),
            '-rawin','-in',str(manifest),'-sigfile',str(sig)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        if result.returncode:
            raise UpdateError('Update signature verification failed. Nothing was installed.')
    try:
        value=json.loads(raw)
        if not isinstance(value,dict) or value['target']!=expected_target:
            raise ValueError()
        version(value['version'])
        if int(value['bootstrap'])>BOOTSTRAP_VERSION:
            raise UpdateError('This update needs a newer boot helper and a one-time image upgrade.')
        if not re.fullmatch('[a-f0-9]{64}',value['sha256']) or not 1<=int(value['bytes'])<=MAX_PACKAGE:
            raise ValueError()
        address=urlsplit(value['url'])
        if address.scheme!='https' or address.hostname!='github.com' or address.username or address.password:
            raise ValueError()
    except (KeyError,ValueError,TypeError):
        raise UpdateError('The signed update does not match this device or has invalid metadata.') from None
    return value


def unpack(package, destination, expected_version):
    """Inspect all entries before writing anything; disallow links and traversal."""
    destination=Path(destination)
    with zipfile.ZipFile(package) as archive:
        entries=archive.infolist()
        if len(entries)>4000 or sum(i.file_size for i in entries)>128*1024*1024:
            raise UpdateError('The update archive is too large.')
        seen=set()
        for item in entries:
            path=PurePosixPath(item.filename)
            mode=item.external_attr>>16
            if (not path.parts or path.parts[0] not in ADDONS or path.is_absolute()
                or '..' in path.parts or '\\' in item.filename or '\x00' in item.filename
                or stat.S_ISLNK(mode) or item.flag_bits&1 or item.filename in seen):
                raise UpdateError('The update archive contains an unsafe path or link.')
            seen.add(item.filename)
        for addon in ADDONS:
            try:
                node=ET.fromstring(archive.read(addon+'/addon.xml'))
            except (KeyError,ET.ParseError):
                raise UpdateError('The update is missing required add-on metadata.') from None
            if node.get('id')!=addon or node.get('version')!=expected_version:
                raise UpdateError('The update add-on identity or version does not match.')
        archive.extractall(destination)


def repository_asset(repository, address, name=None):
    """Pin every API-discovered asset/package to a canonical release path."""
    try:
        parsed=urlsplit(address)
        parts=unquote(parsed.path).split('/')
        owner,repo=repository.split('/')
        if (parsed.scheme!='https' or parsed.hostname!='github.com' or parsed.port not in (None,443)
            or parsed.username or parsed.password or parsed.query or parsed.fragment or any(p in ('.','..') for p in parts)
            or len(parts)<7 or parts[1].lower()!=owner.lower() or parts[2].lower()!=repo.lower()
            or parts[3:5]!=['releases','download'] or not parts[5]
            or (name is not None and (parts[-1]!=name or len(parts)!=7))):
            raise ValueError()
        return True
    except (ValueError,TypeError,AttributeError):return False


class Updates:
    def __init__(self, helper_root, storage=None, opener=urlopen):
        self.root=Path(helper_root)
        self.data=self.root/'ota';self.data.mkdir(parents=True,exist_ok=True)
        self.key=self.root/'trusted-update.pem'
        self.storage=Path(storage) if storage else self.root.parents[1]
        self.opener=opener

    def repo(self):
        value=read_json(self.root/'update-source.json',{})
        repo=value.get('repository','') if isinstance(value,dict) else ''
        return repo if isinstance(repo,str) else ''

    def channel(self):
        value=read_json(self.root/'update-source.json',{})
        return 'beta' if isinstance(value,dict) and value.get('channel')=='beta' else 'stable'

    def set_channel(self, channel):
        if channel not in ('stable','beta'):
            raise UpdateError('Choose the Stable or Beta update channel.')
        changed=channel!=self.channel()
        atomic(self.root/'update-source.json',{'repository':self.repo(),'channel':channel})
        if changed:self._invalidate_selection()

    def set_repo(self, repo):
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,99}/[A-Za-z0-9][A-Za-z0-9_.-]{0,99}',repo):
            raise UpdateError('Use a GitHub repository in owner/repository format.')
        changed=repo!=self.repo()
        atomic(self.root/'update-source.json',{'repository':repo,'channel':self.channel()})
        if changed:self._invalidate_selection()

    def _invalidate_selection(self):
        # Opting out of beta must also cancel a previously downloaded beta install.
        # Archive bytes remain a harmless cache; the next signed channel check stages it again.
        (self.data/'staged.json').unlink(missing_ok=True)
        (self.data/'install-request.json').unlink(missing_ok=True)

    def fetch(self, address, limit):
        if urlsplit(address).scheme!='https':
            raise UpdateError('Updates require an HTTPS address.')
        try:
            with self.opener(Request(address,headers={'User-Agent':'SofaTV-Updater/1','Cache-Control':'no-cache'}),timeout=20) as response:
                if urlsplit(response.geturl()).scheme!='https':
                    raise UpdateError('The update server redirected to an insecure address.')
                value=response.read(limit+1)
            if len(value)>limit:
                raise UpdateError('The update download exceeds its allowed size.')
            return value
        except UpdateError:
            raise
        except Exception:
            raise UpdateError('Cannot reach the GitHub release feed. No installed files were changed.') from None

    def check_and_stage(self, current):
        repo=self.repo()
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,99}/[A-Za-z0-9][A-Za-z0-9_.-]{0,99}',repo):
            raise UpdateError('Choose a valid GitHub update repository in Updates first.')
        if self.channel()=='beta':
            raw,signature,meta=self._beta_release(repo,current)
            if meta is None:return None
        else:
            base='https://github.com/'+repo+'/releases/latest/download/'
            raw=self.fetch(base+'sofatv-update.json',65536)
            signature=self.fetch(base+'sofatv-update.sig',64)
            meta=verify_manifest(raw,signature,self.key)
            if not repository_asset(repo,meta['url']):
                raise UpdateError('The package belongs to a different update repository.')
            if version(meta['version'])<=version(current):return None
        # Polling must not fetch the same multi-megabyte ZIP every time. Trust
        # the freshly fetched signed manifest, then check the local bytes. The
        # unchanged v0.2 boot helper still re-verifies these files on activation.
        package=self.data/('bundle-'+meta['version']+'.zip')
        staged=self.staged()
        if isinstance(staged,dict) and staged.get('version')==meta['version']:
            try:
                reusable=(package.stat().st_size==int(meta['bytes'])
                          and file_hash(package)==meta['sha256'])
            except OSError:
                reusable=False
            if reusable:
                (self.data/'manifest.json').write_bytes(raw)
                (self.data/'manifest.sig').write_bytes(signature)
                return meta
        blob=self.fetch(meta['url'],int(meta['bytes']))
        return self.stage(raw,signature,blob,current)

    def _beta_release(self, repo, current):
        """Inspect a bounded public release listing; trust only signed manifests.

        Tags may name release candidates, but the bootstrap's signed app version
        deliberately remains three numeric components for v0.2 compatibility.
        """
        try:
            rows=json.loads(self.fetch('https://api.github.com/repos/'+repo+'/releases?per_page=20',2*1024*1024))
            if not isinstance(rows,list) or len(rows)>20:raise ValueError()
        except (ValueError,TypeError):
            raise UpdateError('GitHub returned an invalid beta release listing.') from None
        best=None;invalid=False;valid=False;published=False
        for release in rows:
            if not isinstance(release,dict) or release.get('draft') is not False:continue
            published=True
            assets=release.get('assets',[])
            if not isinstance(assets,list) or len(assets)>100:continue
            found={}
            for asset in assets:
                if not isinstance(asset,dict) or asset.get('state','uploaded')!='uploaded':continue
                name=asset.get('name');url=asset.get('browser_download_url')
                if name in ('sofatv-update.json','sofatv-update.sig'):
                    if name in found or not repository_asset(repo,url,name):
                        invalid=True;found={};break
                    found[name]=url
            if len(found)!=2:continue
            try:
                raw=self.fetch(found['sofatv-update.json'],65536)
                signature=self.fetch(found['sofatv-update.sig'],64)
                meta=verify_manifest(raw,signature,self.key)
                if not repository_asset(repo,meta['url']):raise UpdateError('The beta package belongs to a different repository.')
                valid=True
                if version(meta['version'])<=version(current):continue
                if best is None or version(meta['version'])>version(best[2]['version']):best=(raw,signature,meta)
            except UpdateError:invalid=True
        if best:return best
        if invalid:raise UpdateError('A beta release could not be verified. No installed files were changed.')
        if not valid and published:raise UpdateError('No compatible signed app release is available on the Beta channel.')
        return None,None,None

    def stage(self, raw, signature, blob, current):
        meta=verify_manifest(raw,signature,self.key)
        if version(meta['version'])<=version(current):
            raise UpdateError('An update must be newer than the installed version.')
        if len(blob)!=int(meta['bytes']) or hashlib.sha256(blob).hexdigest()!=meta['sha256']:
            raise UpdateError('The update download is incomplete or its checksum is incorrect.')
        if shutil.disk_usage(self.data).free<len(blob)*3+64*1024*1024:
            raise UpdateError('There is not enough free space to stage and back up this update.')
        with tempfile.TemporaryDirectory(dir=self.data,prefix='inspect-') as d:
            package=Path(d)/'package.zip';package.write_bytes(blob)
            unpack(package,Path(d)/'app',meta['version'])
        # Write package first, then its signed metadata. A partial staging operation is never installable.
        package=self.data/('bundle-'+meta['version']+'.zip')
        with tempfile.NamedTemporaryFile(dir=self.data,delete=False) as f:
            temporary=Path(f.name);f.write(blob);f.flush();os.fsync(f.fileno())
        os.replace(temporary,package)
        (self.data/'manifest.json').write_bytes(raw)
        (self.data/'manifest.sig').write_bytes(signature)
        atomic(self.data/'staged.json',{'version':meta['version'],'package':package.name})
        return meta

    def staged(self):
        return read_json(self.data/'staged.json')

    def request_install(self, current, safe):
        if not safe:
            raise UpdateError('Installation waits until playback is stopped and no recording is active or due within ten minutes.')
        staged=self.staged()
        if not staged or version(staged['version'])<=version(current):
            raise UpdateError('There is no newer downloaded update to install.')
        atomic(self.data/'install-request.json',{'version':staged['version']})

    def restore(self, journal):
        addons=self.storage/'.kodi/addons'
        for item in journal['addons']:
            addon=item['id'];backup=self.data/'backup'/addon
            if addon not in ADDONS:
                raise UpdateError('Invalid rollback journal.')
            if item['existed']:
                if not backup.is_dir():
                    raise UpdateError('A rollback backup is missing.')
                replacement=addons/(addon+'.restore')
                shutil.rmtree(replacement,ignore_errors=True)
                shutil.copytree(backup,replacement)
                shutil.rmtree(addons/addon,ignore_errors=True)
                os.replace(replacement,addons/addon)
            else:
                shutil.rmtree(addons/addon,ignore_errors=True)
        journal['phase']='rolled-back'
        atomic(self.data/'activation.json',journal)
        (self.data/'install-request.json').unlink(missing_ok=True)
        (self.data/'rollback-request.json').unlink(missing_ok=True)

    def preflight(self):
        """Called with Kodi stopped by systemd ExecStartPre."""
        journal=read_json(self.data/'activation.json')
        if journal and (self.data/'rollback-request.json').exists():
            self.restore(journal);return 'rolled-back'
        if journal and journal['phase'] in ('activating','awaiting-health'):
            health=read_json(self.data/'healthy.json',{})
            if journal['phase']=='awaiting-health' and health.get('version')==journal['version']:
                journal['phase']='confirmed';atomic(self.data/'activation.json',journal)
            else:
                self.restore(journal);return 'rolled-back'
        request=read_json(self.data/'install-request.json')
        if not request:
            return 'unchanged'
        raw=(self.data/'manifest.json').read_bytes();signature=(self.data/'manifest.sig').read_bytes()
        meta=verify_manifest(raw,signature,self.key)
        if meta['version']!=request['version'] or version(meta['version'])<=version(installed_version(self.storage)):
            raise UpdateError('The pending update is not newer than this installation.')
        package=self.data/('bundle-'+meta['version']+'.zip')
        if file_hash(package)!=meta['sha256']:
            raise UpdateError('The staged update checksum changed. Installation was refused.')
        addons=self.storage/'.kodi/addons';addons.mkdir(parents=True,exist_ok=True)
        temporary=self.data/'install-files'
        shutil.rmtree(temporary,ignore_errors=True);unpack(package,temporary,meta['version'])
        backup=self.data/'backup';shutil.rmtree(backup,ignore_errors=True);backup.mkdir()
        items=[]
        for addon in ADDONS:
            exists=(addons/addon).is_dir();items.append({'id':addon,'existed':exists})
            if exists:shutil.copytree(addons/addon,backup/addon)
        journal={'version':meta['version'],'previous':installed_version(self.storage),'phase':'activating','addons':items}
        atomic(self.data/'activation.json',journal)
        (self.data/'healthy.json').unlink(missing_ok=True)
        for addon in ADDONS:
            shutil.rmtree(addons/addon,ignore_errors=True)
            os.replace(temporary/addon,addons/addon)
        journal['phase']='awaiting-health';atomic(self.data/'activation.json',journal)
        (self.data/'install-request.json').unlink(missing_ok=True)
        return 'activated'

    def health_check(self, timeout=120):
        journal=read_json(self.data/'activation.json')
        if not journal or journal['phase']!='awaiting-health':return True
        end=time.monotonic()+timeout
        while time.monotonic()<end:
            if read_json(self.data/'healthy.json',{}).get('version')==journal['version']:
                journal['phase']='confirmed';atomic(self.data/'activation.json',journal)
                return True
            time.sleep(1)
        return False  # systemd stops/restarts Kodi; preflight restores the previous app.

    def mark_healthy(self, current):
        journal=read_json(self.data/'activation.json')
        if journal and journal['phase']=='awaiting-health' and journal['version']==current:
            atomic(self.data/'healthy.json',{'version':current,'time':int(time.time())})

    def request_rollback(self, safe):
        journal=read_json(self.data/'activation.json')
        if not safe or not journal or journal['phase']!='confirmed':
            raise UpdateError('Rollback needs a previous installed version, stopped playback, and no imminent recording.')
        atomic(self.data/'rollback-request.json',{'version':journal['version']})
