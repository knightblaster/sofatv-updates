"""Small local, schema-filtered operational events. Never stores arbitrary text.

The rotating log is diagnostic evidence, not an audit log. Writes deliberately
skip a busy lock so telemetry cannot hold up remote navigation or playback.
"""
import fcntl
import json
import math
import os
from pathlib import Path
import re
import time

NUMBER = object()
BOOLEAN = object()
VERSION = object()
SCHEMAS = {
    'startup': {'version': VERSION},
    'tune_requested': {'buffered': BOOLEAN, 'retry': NUMBER},
    'tune_started': {'elapsed_ms': NUMBER, 'buffered': BOOLEAN, 'retry': NUMBER},
    'tune_failed': {'retry': NUMBER},
    'buffer_failed': {'recording_active': BOOLEAN},
    'recording_state': {'state': {'scheduled','recording','interrupted','cancelling','cancelled','complete','partial','failed','missed'}, 'bytes': NUMBER, 'late_seconds': NUMBER},
    'cloud_state': {'state': {'queued','pending','uploading','uploaded','retry','removed','paused'}, 'verified': BOOLEAN, 'attempts': NUMBER},
    'update_check': {'outcome': {'available','current','failed'}, 'version': VERSION},
    'update_request': {'outcome': {'install','rollback','blocked'}},
    'operation': {'kind': {'backup-settings','restore-settings','diagnostics','play-cloud','download-cloud','delete-cloud','refresh-cloud-library','retention'}, 'outcome': {'complete','failed'}},
    'sample': {'rss_mib': NUMBER, 'free_mib': NUMBER, 'temperature_c': NUMBER, 'buffer_seconds': NUMBER, 'active_recordings': NUMBER},
    'ui': {'screen': {'home','live','guide','library','settings','setup','player'}, 'action': {'open','select','back','refresh'}, 'elapsed_ms': NUMBER},
}


def filtered(event, fields):
    schema = SCHEMAS.get(event)
    if schema is None or not isinstance(fields, dict):
        return None
    safe = {}
    for name, kind in schema.items():
        if name not in fields:
            continue
        value = fields[name]
        if kind is NUMBER:
            if type(value) not in (int, float) or not 0 <= value <= 10**12 or not math.isfinite(value):
                continue
        elif kind is BOOLEAN:
            if type(value) is not bool:
                continue
        elif kind is VERSION:
            if not isinstance(value, str) or not re.fullmatch(r'[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}', value):
                continue
        elif not isinstance(value, str) or value not in kind:
            continue
        safe[name] = value
    return safe


class EventLog:
    def __init__(self, directory, maximum=128*1024):
        self.directory = Path(directory)
        self.path = self.directory/'events.jsonl'
        self.previous = self.directory/'events.previous.jsonl'
        self.maximum = max(4096, min(1024*1024, int(maximum)))

    def emit(self, event, **fields):
        safe = filtered(event, fields)
        if safe is None:
            return False
        value = {'event': event, 'time': int(time.time()), 'fields': safe}
        raw = (json.dumps(value, separators=(',', ':'))+'\n').encode()
        try:
            self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            with (self.directory/'.events.lock').open('a+b') as lock:
                os.chmod(lock.name, 0o600)
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if self.path.exists() and self.path.stat().st_size+len(raw) > self.maximum:
                    os.replace(self.path, self.previous)
                fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, 'ab') as output:
                    os.fchmod(output.fileno(), 0o600)
                    output.write(raw)
            return True
        except OSError:
            return False

    def recent(self, limit=80):
        result = []
        for path in (self.previous, self.path):
            try:
                if path.is_symlink() or path.stat().st_size > self.maximum:
                    continue
                lines = path.read_bytes().splitlines()
            except OSError:
                continue
            for raw in lines:
                try:
                    value = json.loads(raw)
                    event = value['event']; safe = filtered(event, value['fields'])
                    timestamp = value['time']
                    if safe is not None and type(timestamp) is int and 0 <= timestamp <= 10**12:
                        result.append({'event': event, 'time': timestamp, 'fields': safe})
                except (ValueError, KeyError, TypeError):
                    continue
        return result[-max(1, min(500, int(limit))):]


def playback_timeline(mode='idle', position=0, total=0, buffer_seconds=0,
                      replay_total=0, replay_captured_at=0, paused=False, now=None):
    """Safe presentation snapshot; behind-live includes newly captured media.

    Frozen replay totals alone under-report distance from the current live edge.
    The age of the snapshot is added while the live producer continues running.
    """
    now = time.time() if now is None else now
    def bounded(value):
        try:
            value = float(value)
            return max(0, min(7*86400, value)) if math.isfinite(value) else 0
        except (ValueError, TypeError, OverflowError):
            return 0
    mode = mode if mode in ('idle','live','replay','recorded','cloud','vod','catchup') else 'idle'
    position, total, available = map(bounded, (position, total, buffer_seconds))
    if total:
        position = min(position, total)
    behind = 0
    if mode == 'replay':
        elapsed = bounded(now-replay_captured_at) if replay_captured_at else 0
        behind = max(0, bounded(replay_total or total)-position+elapsed)
    elif mode == 'live' and paused:
        # Live HLS has no stable Kodi timeline; do not invent a position.
        behind = None
    return {'mode': mode, 'position': position, 'total': total,
            'buffer_seconds': available, 'behind_live': behind,
            'seekable': bool(mode in ('recorded','cloud','replay','vod','catchup') and total),
            'paused': bool(paused), 'updated': int(now)}
