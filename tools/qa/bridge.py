"""File transport for a test-only Kodi service; it opens no network listener."""
from pathlib import Path
import fcntl
import json
import os
import secrets
import time

PURPOSE='SofaTV isolated UI QA'


def atomic(path,value):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    temporary=path.with_name('.'+path.name+'.tmp')
    fd=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600)
    with os.fdopen(fd,'w') as output:
        json.dump(value,output,ensure_ascii=False);output.flush();os.fsync(output.fileno())
    os.replace(temporary,path)


def marker(work):
    work=Path(work).resolve()
    value=json.loads((work/'.sofatv-qa-work.json').read_text())
    if value.get('purpose')!=PURPOSE or value.get('format')!=1:
        raise ValueError('An isolated QA work marker is required.')
    return work


class Bridge:
    def __init__(self,work,timeout=12):
        self.work=marker(work);self.timeout=max(.1,min(120,float(timeout)))
        (self.work/'requests').mkdir(exist_ok=True,mode=0o700)
        (self.work/'responses').mkdir(exist_ok=True,mode=0o700)

    def request(self,command,timeout=None):
        ident='qa-'+secrets.token_hex(16)
        value={'id':ident,'command':command}
        if len(json.dumps(value))>65536:raise ValueError('QA command is too large.')
        path=self.work/'responses'/(ident+'.json')
        atomic(self.work/'requests'/(ident+'.json'),value)
        limit=self.timeout if timeout is None else max(.1,min(120,float(timeout)))
        deadline=time.monotonic()+limit
        try:
            while time.monotonic()<deadline:
                if path.exists():
                    response=json.loads(path.read_text())
                    if response.get('id')!=ident:raise RuntimeError('QA response identity mismatch.')
                    if response.get('error'):raise RuntimeError('Isolated Kodi QA operation failed: '+response['error'])
                    return response['result']
                time.sleep(.01)
            raise TimeoutError('Isolated Kodi did not answer the QA request.')
        finally:
            path.unlink(missing_ok=True)
            (self.work/'requests'/(ident+'.json')).unlink(missing_ok=True)

    def rpc(self,method,params=None):
        result=self.request({'op':'rpc','method':method,'params':params or {}})
        if 'error' in result:raise RuntimeError('Kodi JSON-RPC rejected '+method)
        return result.get('result')

    def builtin(self,value):return self.request({'op':'builtin','value':value})
    def state(self,controls=()):return self.request({'op':'state','controls':list(controls)})

    def wait(self,predicate,timeout=8,controls=(),stable=1):
        deadline=time.monotonic()+timeout;last=None;previous=None;count=0
        while time.monotonic()<deadline:
            last=self.state(controls)
            fingerprint=(last.get('screen'),last.get('window_id'),last.get('focus'),last.get('selected_label'))
            if predicate(last):
                count=count+1 if fingerprint==previous else 1
                if count>=stable:return last
            else:count=0
            previous=fingerprint;time.sleep(.04)
        raise AssertionError('Expected UI state was not reached: '+json.dumps(last,ensure_ascii=False))

    def key(self,key):
        allowed={'left':'Input.Left','right':'Input.Right','up':'Input.Up','down':'Input.Down',
                 'ok':'Input.Select','back':'Input.Back','home':'Input.Home','info':'Input.Info'}
        if key not in allowed:raise ValueError('Use a basic remote key.')
        return self.rpc(allowed[key])
