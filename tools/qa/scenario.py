#!/usr/bin/env python3
"""Reseed an isolated synthetic UI scenario; no production account is accepted.

Use with Kodi stopped for complete startup cases. --notify is a render-fixture
refresh for the active QA profile, not proof of real network/storage failure.
"""
from pathlib import Path
import argparse,json,sys
if __package__ in (None,''):sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from tools.qa.bridge import Bridge,marker,atomic
from tools.qa.fixtures import seed,SCENARIOS


def apply(work,scenario,notify=False,**overrides):
    work=marker(work);prepared=json.loads((work/'prepare-result.json').read_text());old=json.loads((work/'fixture.json').read_text())
    options={'channels':old['channels'] or 12,'recordings':old['recordings'] or 8,'at':old['at'],'port':old['port']}
    options.update({key:value for key,value in overrides.items() if value is not None})
    if notify:
        bridge=Bridge(work)
        if bridge.rpc('Player.GetActivePlayers'):raise ValueError('Stop QA playback before replacing a render fixture.')
        from tools.qa.fixtures import Store,Timers
        profile=Path(prepared['runtime'])/'userdata/addon_data/script.sofatv'
        if any(row['state'] in ('recording','interrupted','cancelling') for row in Timers(Store(profile)).list()):
            raise ValueError('Stop QA capture before replacing a render fixture.')
    result=seed(Path(prepared['runtime'])/'userdata/addon_data/script.sofatv',work,scenario=scenario,**options)
    if notify:
        bridge=Bridge(work);bridge.builtin('NotifyAll(SofaTV,SofaTV.Refresh)')
        result['render_only_refresh']=True
    return result


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--work',required=True);p.add_argument('--scenario',choices=SCENARIOS,required=True)
    p.add_argument('--notify',action='store_true');p.add_argument('--media');p.add_argument('--channels',type=int);p.add_argument('--recordings',type=int);p.add_argument('--days',type=int);p.add_argument('--epg-channels',type=int);p.add_argument('--at',type=int)
    print(json.dumps(apply(**vars(p.parse_args())),indent=2))
