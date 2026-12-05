"""Cached production-shaped synthetic recordings, built once with stream copy."""
from pathlib import Path
import csv,fcntl,hashlib,json,math,os,re,shutil,subprocess,tempfile

SHAPE_VERSION=2
SEGMENT_SECONDS=15
MAX_CLIP=32*1024*1024
MAX_PARTS=256


def digest(path):
    value=hashlib.sha256()
    with Path(path).open('rb') as source:
        for block in iter(lambda:source.read(1024*1024),b''):value.update(block)
    return value.hexdigest()


def csv_parts(directory,clip_size):
    directory=Path(directory);path=directory/'parts.csv'
    if path.is_symlink() or not path.is_file() or path.stat().st_size>65536:raise ValueError('Invalid synthetic segment list.')
    result=[];seen=set();last=None;total_size=0
    with path.open(newline='') as source:
        for row in csv.reader(source):
            if len(row)!=3 or len(result)>=MAX_PARTS:raise ValueError('Invalid synthetic segment count or row.')
            name,start,end=row
            if not re.fullmatch(r'part-[0-9]{4,8}\.ts',name) or name in seen:raise ValueError('Unsafe synthetic segment filename.')
            first,stop=float(start),float(end);duration=stop-first
            if (not all(math.isfinite(v) for v in (first,stop,duration)) or first<0 or not 0<duration<=60
                or (last is not None and abs(first-last)>.05)):
                raise ValueError('Invalid synthetic segment timing.')
            file=directory/name
            if file.is_symlink() or not file.is_file() or not 0<file.stat().st_size<=64*1024*1024:
                raise ValueError('Invalid synthetic segment file.')
            size=file.stat().st_size;total_size+=size;seen.add(name);last=stop
            result.append({'filename':name,'duration':duration,'size':size,'sha256':digest(file),'closed':True,'estimated':False})
    if not result or sum(p['duration'] for p in result)>3600 or total_size>clip_size*2+16*1024*1024:
        raise ValueError('Synthetic segmented clip exceeds its limits.')
    if {p.name for p in directory.glob('part-*.ts')}!=seen:raise ValueError('Unlisted synthetic segments were found.')
    return result


def cached_media(media,work):
    media=Path(media).resolve();work=Path(work).resolve()
    if not media.is_file() or media.suffix.lower()!='.ts' or not 0<media.stat().st_size<=MAX_CLIP:
        raise ValueError('Use a synthetic TS clip of at most 32 MiB.')
    before=media.stat();source_hash=digest(media);size=before.st_size
    root=work/'media-cache'
    if root.is_symlink():raise ValueError('The synthetic media cache is not a regular directory.')
    root.mkdir(parents=True,exist_ok=True,mode=0o700)
    directory=root/(source_hash+'-shape'+str(SHAPE_VERSION))
    if directory.is_symlink() or (directory.exists() and not directory.is_dir()):raise ValueError('Invalid synthetic cache directory.')
    with (root/'.build.lock').open('a+b') as lock:
        os.chmod(lock.name,0o600);fcntl.flock(lock,fcntl.LOCK_EX)
        try:
            saved=json.loads((directory/'manifest.json').read_text())
            parts=csv_parts(directory,size)
            if (saved['shape_version']!=SHAPE_VERSION or saved['source_sha256']!=source_hash
                or saved['source_bytes']!=size or saved['parts']!=parts):raise ValueError()
            return {'directory':directory,'parts':parts,'duration':sum(p['duration'] for p in parts),
                    'source_sha256':source_hash,'cache_hit':True,'shape_version':SHAPE_VERSION}
        except (OSError,ValueError,KeyError,TypeError):pass
        temporary=Path(tempfile.mkdtemp(dir=root,prefix='.segments-'))
        try:
            command=['nice','-n','10','ionice','-c','3','ffmpeg','-nostdin','-hide_banner','-loglevel','error',
                '-i',str(media),'-map','0','-c','copy','-f','segment','-segment_time',str(SEGMENT_SECONDS),
                '-segment_format','mpegts','-reset_timestamps','0','-output_ts_offset','0.000000',
                '-segment_list',str(temporary/'parts.csv'),str(temporary/'part-%04d.ts')]
            try:subprocess.run(command,check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=60)
            except (OSError,subprocess.SubprocessError):raise ValueError('Synthetic clip could not be stream-copy segmented.') from None
            after=media.stat()
            if (after.st_size,after.st_mtime_ns)!=(before.st_size,before.st_mtime_ns):raise ValueError('The synthetic source clip changed while segmenting.')
            parts=csv_parts(temporary,size)
            manifest={'shape_version':SHAPE_VERSION,'source_sha256':source_hash,'source_bytes':size,'parts':parts}
            (temporary/'manifest.json').write_text(json.dumps(manifest,sort_keys=True)+'\n')
            for p in temporary.iterdir():p.chmod(0o600)
            if directory.exists():shutil.rmtree(directory)
            os.replace(temporary,directory)
            return {'directory':directory,'parts':parts,'duration':sum(p['duration'] for p in parts),
                    'source_sha256':source_hash,'cache_hit':False,'shape_version':SHAPE_VERSION}
        finally:
            if temporary.exists():shutil.rmtree(temporary)
