"""Small, bounded FAT16/32 editor for regular image files, never block devices.

Used only for boot configuration files. Existing kernel/SYSTEM data is untouched.
No long-name creation, nested paths, links, mounts, or external FAT tools.
"""
import os
from pathlib import Path
import re
import stat
import struct

MAX_IMAGE_BYTES=512*1024*1024
MAX_FAT_BYTES=4*1024*1024
MAX_ROOT_BYTES=64*1024


class FatImage:
    def __init__(self, path):
        self.path=Path(path)
        info=self.path.stat()
        if not stat.S_ISREG(info.st_mode) or self.path.is_symlink():
            raise ValueError('A regular boot image is required')
        if not 512<=info.st_size<=MAX_IMAGE_BYTES:raise ValueError('Boot image exceeds supported bounds')
        with self.path.open('rb') as f:self.boot=bytearray(f.read(512))
        b=self.boot
        if len(b)!=512 or b[510:512]!=b'\x55\xaa':raise ValueError('Invalid FAT boot sector')
        self.bps=struct.unpack_from('<H',b,11)[0];self.spc=b[13]
        self.reserved=struct.unpack_from('<H',b,14)[0];self.fats=b[16]
        self.roots=struct.unpack_from('<H',b,17)[0]
        self.total=struct.unpack_from('<H',b,19)[0] or struct.unpack_from('<I',b,32)[0]
        self.fat_sectors=struct.unpack_from('<H',b,22)[0] or struct.unpack_from('<I',b,36)[0]
        if self.bps!=512 or self.spc not in (1,2,4,8,16,32,64,128) or self.fats not in (1,2) or not self.reserved:
            raise ValueError('Unsupported boot filesystem')
        root_sectors=(self.roots*32+self.bps-1)//self.bps
        self.root_offset=(self.reserved+self.fats*self.fat_sectors)*self.bps
        self.data_offset=self.root_offset+root_sectors*self.bps
        self.clusters=(self.total-self.data_offset//self.bps)//self.spc
        self.bits=16 if 4085<=self.clusters<65525 else 32 if self.clusters>=65525 else 0
        if (not self.bits or self.total*self.bps>info.st_size or
                self.fat_sectors*self.bps>MAX_FAT_BYTES or
                self.fat_sectors*self.bps<(self.clusters+2)*(self.bits//8) or
                self.roots*32>MAX_ROOT_BYTES or
                (self.bits==16 and not self.roots) or (self.bits==32 and self.roots)):
            raise ValueError('Invalid FAT image')
        self.cluster_bytes=self.spc*self.bps
        self.root_cluster=struct.unpack_from('<I',b,44)[0] if self.bits==32 else None
        with self.path.open('rb') as f:
            f.seek(self.reserved*self.bps);self.table=bytearray(f.read(self.fat_sectors*self.bps))

    def _entry(self, cluster):
        if not 2<=cluster<self.clusters+2:raise ValueError('Invalid FAT chain')
        return struct.unpack_from('<H' if self.bits==16 else '<I',self.table,cluster*(self.bits//8))[0] & (0xffff if self.bits==16 else 0xfffffff)

    def _set(self, cluster, value):
        if not 2<=cluster<self.clusters+2:raise ValueError('Invalid FAT chain')
        if self.bits==32:
            value|=struct.unpack_from('<I',self.table,cluster*4)[0]&0xf0000000
        struct.pack_into('<H' if self.bits==16 else '<I',self.table,cluster*(self.bits//8),value)

    def chain(self, first, maximum=None):
        if not first:return []
        result=[];seen=set();current=first
        while current<(0xfff8 if self.bits==16 else 0xffffff8):
            if current in seen or len(result)>=self.clusters:raise ValueError('Cyclic FAT chain')
            if maximum is not None and len(result)>=maximum:raise ValueError('Boot file chain exceeds supported bounds')
            seen.add(current);result.append(current);current=self._entry(current)
        return result

    def _offset(self, cluster):return self.data_offset+(cluster-2)*self.cluster_bytes

    def directory(self):
        with self.path.open('rb') as f:
            if self.bits==16:
                f.seek(self.root_offset);return [(self.root_offset+i*32,f.read(32)) for i in range(self.roots)]
            result=[]
            for cluster in self.chain(self.root_cluster,max(1,MAX_ROOT_BYTES//self.cluster_bytes)):
                if (len(result)+self.cluster_bytes//32)*32>MAX_ROOT_BYTES:
                    raise ValueError('Boot root directory exceeds supported bounds')
                start=self._offset(cluster);f.seek(start)
                result.extend((start+i*32,f.read(32)) for i in range(self.cluster_bytes//32))
            return result

    @staticmethod
    def name(value):
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,8}\.[A-Za-z0-9_-]{1,3}',value):raise ValueError('An 8.3 root filename is required')
        base,ext=value.upper().split('.');return (base.ljust(8)+ext.ljust(3)).encode('ascii')

    def find(self, name):
        wanted=self.name(name)
        for offset,entry in self.directory():
            if entry[0] not in (0,0xe5) and entry[11]!=0x0f and entry[:11]==wanted:return offset,bytearray(entry)
        return None

    def read(self, name, maximum=1024*1024):
        found=self.find(name)
        if not found:raise FileNotFoundError(name)
        _,entry=found;size=struct.unpack_from('<I',entry,28)[0]
        if size>maximum or entry[11]&0x18:raise ValueError('Boot file exceeds bounds')
        first=struct.unpack_from('<H',entry,26)[0] | (struct.unpack_from('<H',entry,20)[0]<<16 if self.bits==32 else 0)
        data=bytearray()
        with self.path.open('rb') as f:
            for cluster in self.chain(first,max(1,(size+self.cluster_bytes-1)//self.cluster_bytes)):
                f.seek(self._offset(cluster));data.extend(f.read(min(self.cluster_bytes,size-len(data))))
                if len(data)==size:break
        if len(data)!=size:raise ValueError('Truncated boot file')
        return bytes(data)

    def write(self, name, data):
        if not isinstance(data,bytes) or len(data)>65536:raise ValueError('Boot config must be at most 64 KiB')
        found=self.find(name)
        if found:
            offset,entry=found
            if entry[11]&0x18:raise ValueError('Boot config must be a regular file')
        else:
            available=next(((offset,entry) for offset,entry in self.directory() if entry[0] in (0,0xe5)),None)
            if not available:raise ValueError('Boot directory is full')
            offset,_=available;entry=bytearray(32);entry[:11]=self.name(name);entry[11]=0x20
        first=struct.unpack_from('<H',entry,26)[0] | (struct.unpack_from('<H',entry,20)[0]<<16 if self.bits==32 else 0)
        old=self.chain(first,max(1,(65536+self.cluster_bytes-1)//self.cluster_bytes));needed=max(1,(len(data)+self.cluster_bytes-1)//self.cluster_bytes)
        chosen=old[:needed]
        for cluster in range(2,self.clusters+2):
            if len(chosen)>=needed:break
            if self._entry(cluster)==0 and cluster not in chosen:chosen.append(cluster)
        if len(chosen)!=needed:raise ValueError('Boot filesystem is full')
        for cluster in old:
            if cluster not in chosen:self._set(cluster,0)
        for i,cluster in enumerate(chosen):self._set(cluster,chosen[i+1] if i+1<len(chosen) else (0xffff if self.bits==16 else 0xfffffff))
        struct.pack_into('<H',entry,26,chosen[0]&0xffff)
        if self.bits==32:struct.pack_into('<H',entry,20,chosen[0]>>16)
        struct.pack_into('<I',entry,28,len(data))
        with self.path.open('r+b') as f:
            for i,cluster in enumerate(chosen):
                f.seek(self._offset(cluster));f.write(data[i*self.cluster_bytes:(i+1)*self.cluster_bytes].ljust(self.cluster_bytes,b'\0'))
            for i in range(self.fats):f.seek((self.reserved+i*self.fat_sectors)*self.bps);f.write(self.table)
            if self.bits==32:
                # Cluster changes invalidate FAT32 allocation hints. Mark them
                # unknown in both FSInfo copies rather than preserving stale
                # counts that fsck/firmware would have to repair.
                fsinfo=struct.unpack_from('<H',self.boot,48)[0]
                backup=struct.unpack_from('<H',self.boot,50)[0]
                for sector in {fsinfo,backup+fsinfo}:
                    if 0<sector<self.reserved:
                        f.seek(sector*self.bps+488);f.write(b'\xff'*8)
            f.seek(offset);f.write(entry);f.flush();os.fsync(f.fileno())

    def serial(self, value):
        offset=39 if self.bits==16 else 67
        struct.pack_into('<I',self.boot,offset,int(value))
        with self.path.open('r+b') as f:
            f.seek(0);f.write(self.boot)
            if self.bits==32:
                backup=struct.unpack_from('<H',self.boot,50)[0]
                if 0<backup<self.reserved:f.seek(backup*self.bps);f.write(self.boot)
            f.flush();os.fsync(f.fileno())


SLOT_SERIALS={2:0x534f4602,3:0x534f4603}


def configure_slot(path, slot, storage_uuid):
    slot=int(slot)
    if slot not in SLOT_SERIALS:raise ValueError('Invalid system slot')
    if not re.fullmatch(r'[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}',str(storage_uuid)):
        raise ValueError('Invalid storage UUID')
    fat=FatImage(path);fat.serial(SLOT_SERIALS[slot])
    serial='%08X'%SLOT_SERIALS[slot];boot_uuid=serial[:4]+'-'+serial[4:]
    args=fat.read('cmdline.txt').decode('ascii').strip().split()
    args=[arg for arg in args if not arg.startswith(('boot=','disk=','sofatv_slot='))]
    args+=['boot=UUID='+boot_uuid,'disk=UUID='+storage_uuid,'sofatv_slot='+str(slot)]
    fat.write('cmdline.txt',(' '.join(args)+'\n').encode('ascii'))
    return boot_uuid
