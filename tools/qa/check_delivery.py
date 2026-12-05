#!/usr/bin/env python3
"""Reject accidental credentials/test-runtime files in reusable release source."""
from pathlib import Path
import argparse,json,re


def check(source):
    root=Path(source).resolve();errors=[]
    if (root/'addons/service.sofatv.qa').exists():errors.append('Test-only QA add-on is inside delivery add-ons.')
    for p in root.rglob('*'):
        relative=p.relative_to(root)
        if any(part in ('.git','__pycache__','image-seed') for part in relative.parts):continue
        if not p.is_file():continue
        if p.name in ('provider.json','pcloud.json','catalog.sqlite','.sofatv-qa-profile','.sofatv-qa-work.json'):
            errors.append('Runtime/account file: '+relative.as_posix());continue
        if p.suffix.lower() in ('.pem','.key') and b'PRIVATE KEY' in p.read_bytes():errors.append('Private key: '+relative.as_posix())
    if errors:raise ValueError('\n'.join(errors))
    return {'source_delivery_boundary_passed':True,'scope':'File names and PEM private keys; release packaging must additionally scan actual secret values and decompressed image/ZIP contents.'}


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--source',required=True);args=p.parse_args();print(json.dumps(check(args.source),indent=2))
