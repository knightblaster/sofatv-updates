#!/usr/bin/env python3
"""Bounded screenshot comparison. New baselines always require visual review."""
from pathlib import Path
import argparse,hashlib,json,os
from PIL import Image,ImageChops,ImageDraw,ImageEnhance,ImageStat

DEFAULT_MASKS=((1380,0,1920,180),)
MAX_PIXELS=3840*2160


def compare(actual,baseline,masks=DEFAULT_MASKS,tolerance=12,max_fraction=.005,max_mean=1.0,diff_path=None):
    actual,baseline=Path(actual),Path(baseline)
    if os.path.samefile(actual,baseline):raise ValueError('A regression requires a separate new capture, not the baseline file itself.')
    if any(p.stat().st_size>20*1024*1024 for p in (actual,baseline)):raise ValueError('QA image exceeds file limit.')
    hashes={'actual_sha256':hashlib.sha256(actual.read_bytes()).hexdigest(),
            'baseline_sha256':hashlib.sha256(baseline.read_bytes()).hexdigest()}
    def read(path):
        path=Path(path)
        if path.stat().st_size>20*1024*1024:raise ValueError('QA image exceeds file limit.')
        with Image.open(path) as source:
            if source.width*source.height>MAX_PIXELS:raise ValueError('QA image exceeds pixel limit.')
            return source.convert('RGB')
    left,right=read(actual),read(baseline)
    if left.size!=right.size:return dict(hashes,passed=False,reason='image_size_changed',actual_size=left.size,baseline_size=right.size)
    allowed=Image.new('L',left.size,255);draw=ImageDraw.Draw(allowed)
    for box in masks:
        if len(box)!=4 or not all(isinstance(v,int) for v in box):raise ValueError('Invalid visual mask.')
        x1,y1,x2,y2=box
        if not (0<=x1<x2<=left.width and 0<=y1<y2<=left.height):raise ValueError('Visual mask lies outside the image.')
        draw.rectangle((x1,y1,x2-1,y2-1),fill=0)
    included=allowed.histogram()[255]
    if included<left.width*left.height*.5:raise ValueError('Visual masks cannot hide half the screen.')
    delta=ImageChops.difference(left,right)
    masked=ImageChops.multiply(delta,Image.merge('RGB',(allowed,allowed,allowed)))
    r,g,b=masked.split();largest=ImageChops.lighter(ImageChops.lighter(r,g),b)
    changed=largest.point(lambda v:255 if v>int(tolerance) else 0)
    fraction=changed.histogram()[255]/included
    mean=sum(ImageStat.Stat(masked).sum)/(included*3)
    passed=fraction<=float(max_fraction) and mean<=float(max_mean)
    if diff_path:
        Path(diff_path).parent.mkdir(parents=True,exist_ok=True)
        ImageEnhance.Brightness(masked).enhance(5).save(diff_path)
    return {**hashes,'passed':passed,'changed_fraction':round(fraction,6),'mean_channel_difference':round(mean,4),
            'channel_tolerance':int(tolerance),'max_changed_fraction':float(max_fraction),'max_mean_difference':float(max_mean),
            'masked_rectangles':[list(b) for b in masks],'pixels_compared':included,
            'scope':'Rendered pixels only; focus/actions and human readability require separate evidence.'}


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--actual',required=True);p.add_argument('--baseline',required=True);p.add_argument('--diff');p.add_argument('--output');args=p.parse_args()
    result=compare(args.actual,args.baseline,diff_path=args.diff)
    if args.output:Path(args.output).write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps(result,indent=2));raise SystemExit(0 if result['passed'] else 1)
