#!/usr/bin/env python3
"""Silent replay acceptance in already-running, marked desktop Kodi.

The designated native-test owner starts Kodi and the existing loopback fixture
with a 120-second synthetic TS clip. This tool never starts Kodi or a provider.
Use nice -n 10 ionice -c 3. It qualifies desktop native playback, not Pi/USB
hardware. The selected recording directory is the fixture's marked drive.
"""
from pathlib import Path
import argparse
import copy
import hashlib
import json
import math
import sys
import time
from urllib.parse import urlsplit
import urllib.request

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tools.qa.bridge import Bridge, atomic, marker

REPLAY_FILES=('service.py','resources/lib/player.py','resources/lib/timeshift.py',
              'resources/lib/remote.py','resources/lib/shortcuts.py')


def replay_source_identity(runtime, source):
    result={}
    for name in REPLAY_FILES:
        current=source/'addons/script.sofatv'/name
        installed=runtime/'addons/script.sofatv'/name
        expected=hashlib.sha256(current.read_bytes()).hexdigest()
        if installed.is_symlink() or hashlib.sha256(installed.read_bytes()).hexdigest()!=expected:
            raise ValueError('The isolated runtime replay code differs from current source: '+name)
        result[name]=expected
    return result


def loopback_url(value):
    parsed = urlsplit(str(value))
    if (parsed.scheme != 'http' or parsed.hostname not in ('127.0.0.1', '::1') or
            parsed.username or parsed.password or parsed.fragment or not parsed.port):
        raise ValueError('Only an explicit loopback synthetic HTTP endpoint is accepted.')
    return str(value)


def native_loopback_url(value):
    """Kodi appends protocol options; an empty item is a lifecycle transition."""
    if value in (None, ''):
        return None
    # Protocol options belong to Kodi, not to the HTTP URL fetched by this QA
    # process. Validate the underlying URL before any observation request.
    return loopback_url(str(value).partition('|')[0])


def fetch_bytes(url, maximum=1024 * 1024):
    # Disable redirects: a loopback endpoint must never redirect a QA read out.
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            raise ValueError('The synthetic fixture cannot redirect HTTP requests.')
    request = urllib.request.Request(loopback_url(url))
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    with opener.open(request, timeout=5) as response:
        value = response.read(maximum + 1)
    if len(value) > maximum:
        raise ValueError('Synthetic fixture output exceeds its bound.')
    return value


def event_manifest(raw):
    if len(raw) > 1024 * 1024:
        raise ValueError('Replay manifest exceeds its bound.')
    lines = raw.decode('utf-8').splitlines()
    if (not lines or lines[0] != '#EXTM3U' or
            '#EXT-X-PLAYLIST-TYPE:EVENT' not in lines or '#EXT-X-ENDLIST' in lines):
        raise AssertionError('Native replay is not a growing EVENT playlist.')
    durations = []
    segments = []
    for line in lines:
        if line.startswith('#EXTINF:'):
            value = float(line[8:].split(',', 1)[0])
            if not math.isfinite(value) or not 0 < value <= 60:
                raise ValueError('Invalid EVENT segment duration.')
            durations.append(value)
        elif line and not line.startswith('#'):
            if '/' in line or '\\' in line or not line.startswith('part-') or not line.endswith('.ts'):
                raise ValueError('Unexpected EVENT segment path.')
            segments.append(line)
    if not segments or len(segments) != len(durations) or len(set(segments)) != len(segments):
        raise ValueError('Invalid EVENT segment inventory.')
    return {'seconds': sum(durations), 'segments': segments}


def fixture_context(work, base_url=None):
    work = marker(work)
    prepared = json.loads((work / 'prepare-result.json').read_text())
    declaration = json.loads((work / '.sofatv-qa-work.json').read_text())
    runtime = Path(prepared['runtime']).resolve()
    source = Path(__file__).resolve().parents[2]
    if (runtime.name != 'portable_data' or runtime in (Path('/storage'), Path.home() / '.kodi') or
            runtime.is_relative_to(source) or runtime != Path(declaration['runtime']).resolve()):
        raise ValueError('A consistently marked isolated portable runtime is required.')
    profile = runtime / 'userdata/addon_data/script.sofatv'
    if not (profile / '.sofatv-qa-profile').is_file() or (profile / 'pcloud.json').exists():
        raise ValueError('An unlinked, marked synthetic profile is required.')
    from tools.qa.fixtures import Store
    from resources.lib.experience import Experience
    from resources.lib.recording import Timers
    store = Store(profile)
    config = store.config() or {}
    configured = loopback_url(config.get('server', '')).rstrip('/')
    parsed = urlsplit(configured)
    if (config.get('username') != 'qa' or config.get('password') != 'qa' or
            parsed.path or parsed.query or (base_url and base_url.rstrip('/') != configured)):
        raise ValueError('Only the configured qa/qa loopback provider is accepted.')
    fixture = json.loads((work / 'fixture.json').read_text())
    duration = (fixture.get('recording_media') or {}).get('duration', 0)
    if (fixture.get('synthetic_only') is not True or fixture.get('scenario') != 'standard' or
            fixture.get('port') != parsed.port or not 119 <= float(duration) <= 122):
        raise ValueError('Prepare the standard fixture with a 120-second synthetic media clip.')
    experience = Experience(store)
    channels = experience.channels(limit=1)
    if not channels:
        raise ValueError('The replay fixture needs a synthetic live channel.')
    timers = Timers(store)
    options = timers.options()
    folder = timers.check_volume(options['folder'], options['volume'])
    return {'store': store, 'experience': experience, 'folder': Path(folder),
            'base_url': configured, 'channel': str(channels[0]['id']), 'clip_seconds': float(duration),
            'runtime':runtime,'source':source,'source_identity':replay_source_identity(runtime,source)}


def seconds(value):
    return sum(float(value.get(key, 0)) * factor for key, factor in
               (('hours', 3600), ('minutes', 60), ('seconds', 1), ('milliseconds', .001)))


class ReplayJourney:
    def __init__(self, work, report=None, base_url=None, pause_seconds=15, *,
                 bridge=None, context=None, fetch=None, clock=None, sleep=None):
        self.work = marker(work)
        self.context = context if context is not None else fixture_context(self.work, base_url)
        self.bridge = bridge if bridge is not None else Bridge(self.work)
        self.fetch = fetch or fetch_bytes
        self.clock = clock or time.monotonic
        self.sleep = sleep or time.sleep
        self.pause_seconds = float(pause_seconds)
        if not math.isfinite(self.pause_seconds) or not 12 <= self.pause_seconds <= 120:
            raise ValueError('Use a 12–120 second pause observation.')
        self.report = Path(report).resolve() if report else self.work / 'replay-v20.json'
        self.samples = []
        self.phase = 'initial'
        self.started = self.clock()

    def remote(self, command):
        if command not in ('pause', 'rewind', 'forward', 'live', 'stop'):
            raise ValueError('Unsupported production replay command.')
        return self.bridge.builtin('NotifyAll(SofaTV,SofaTV.Remote,' +
                                   json.dumps({'command': command}, separators=(',', ':')) + ')')

    def quiet(self):
        self.bridge.rpc('Settings.SetSettingValue', {'setting': 'lookandfeel.soundskin', 'value': ''})
        self.bridge.rpc('Application.SetVolume', {'volume': 0})
        stable = 0
        reset = False
        deadline = self.clock() + 3
        while self.clock() < deadline:
            audio = self.bridge.rpc('Application.GetProperties', {'properties': ['muted', 'volume']})
            if audio.get('volume') == 0:
                if not reset or audio.get('muted') is not True:
                    self.bridge.rpc('Application.SetMute', {'mute': False})
                    self.bridge.rpc('Application.SetMute', {'mute': True})
                    reset = True
                    stable = 0
                else:
                    stable += 1
                    sound = self.bridge.rpc('Settings.GetSettingValue', {'setting': 'lookandfeel.soundskin'})
                    if stable >= 2 and sound.get('value') == '':
                        return {'muted': True, 'volume': 0, 'interface_sounds': 'disabled'}
            else:
                self.bridge.rpc('Application.SetVolume', {'volume': 0})
                stable = 0
            self.sleep(.1)
        raise AssertionError('Mute, zero volume and disabled interface sounds were not confirmed.')

    def stats(self):
        value = json.loads(self.fetch(self.context['base_url'] + '/stats', 65536))
        if any(type(value.get(key)) is not int or value[key] < 0 for key in ('active', 'peak', 'opened')):
            raise ValueError('Invalid synthetic provider counters.')
        return value

    def buffers(self):
        root = self.context['folder'] / '.sofatv-timeshift'
        if root.is_symlink():
            raise ValueError('The fixture buffer directory cannot be a symbolic link.')
        return [path for path in root.rglob('*')] if root.exists() else []

    def sample(self, event=False):
        if len(self.samples) >= 2400:
            raise AssertionError('Replay observation exceeded its sample bound.')
        active = self.bridge.rpc('Player.GetActivePlayers')
        ids = [value['playerid'] for value in active if value.get('type') == 'video']
        state = self.bridge.state()
        timeline = json.loads(state.get('properties', {}).get('playback-timeline') or '{}')
        sample = {'phase': self.phase, 'at': round(self.clock() - self.started, 3),
                  'channel': state.get('properties', {}).get('current-channel', ''),
                  'timeline': timeline, 'player': None}
        if ids:
            if len(ids) != 1:
                raise AssertionError('More than one native video player is active.')
            try:
                native = self.bridge.rpc('Player.GetProperties', {'playerid': ids[0],
                                        'properties': ['speed', 'time', 'totaltime', 'canseek']})
                item = self.bridge.rpc('Player.GetItem', {'playerid': ids[0], 'properties': ['file']})
            except RuntimeError:
                remaining = self.bridge.rpc('Player.GetActivePlayers')
                if any(value.get('playerid') == ids[0] and value.get('type') == 'video' for value in remaining):
                    raise
                self.samples.append(sample)
                return sample
            url = native_loopback_url(item.get('item', {}).get('file'))
            # GetActivePlayers and GetItem are separate native snapshots. Stop
            # can remove the player between them, so confirm that transition.
            if url is None:
                remaining = self.bridge.rpc('Player.GetActivePlayers')
                if not any(value.get('playerid') == ids[0] and value.get('type') == 'video' for value in remaining):
                    self.samples.append(sample)
                    return sample
            sample['player'] = {'id': ids[0], 'speed': native['speed'],
                                'position': seconds(native['time']), 'total': seconds(native['totaltime']),
                                'canseek': native['canseek'], 'url': url}
            if event:
                if url is None:
                    raise AssertionError('Native replay has no media item URL.')
                sample['event'] = event_manifest(self.fetch(url, 1024 * 1024))
        self.samples.append(sample)
        return sample

    def wait(self, predicate, timeout=30, event=False):
        deadline = self.clock() + timeout
        while self.clock() < deadline:
            value = self.sample(event)
            if predicate(value):
                return value
            self.sleep(.25)
        raise AssertionError('Native replay state did not settle during ' + self.phase + '.')

    def no_new_connections(self, baseline):
        stats = self.stats()
        if stats['opened'] - baseline['opened'] != 1 or stats['active'] != 1 or stats['peak'] != 1:
            raise AssertionError('Replay reopened or overlapped the single provider connection.')
        return stats

    def stop_cleanly(self):
        self.quiet()  # Stop also remains behind the silent-runtime guard.
        self.remote('stop')
        self.phase = 'stop-cleanup'
        self.wait(lambda value: value['player'] is None and not value['channel'], timeout=15)
        deadline = self.clock() + 10
        while self.clock() < deadline:
            stats = self.stats()
            if stats['active'] == 0 and not self.buffers():
                return {'provider_active': 0, 'buffer_entries': 0, 'native_player_stopped': True}
            self.sleep(.25)
        raise AssertionError('Stop did not release the provider and remove its buffer files.')

    def exercise(self):
        self.phase = 'initial-stop'
        self.stop_cleanly()
        baseline = self.stats()
        if baseline['peak'] > 1:
            raise AssertionError('Use a fresh synthetic provider with a peak connection count at most one.')
        self.phase = 'buffer-warmup'
        self.context['store'].command('play', self.context['channel'])
        before=self.wait(lambda value: value['player'] is not None and value['player']['speed'] == 1 and
                  value['channel'] == self.context['channel'] and
                  value['timeline'].get('mode') == 'live' and value['timeline'].get('buffer_seconds', 0) >= 24 and
                  value['player']['position']>=15,
                  timeout=45)
        self.no_new_connections(baseline)
        self.phase = 'pause-handoff'
        self.remote('pause')
        first = self.wait(lambda value: value['player'] is not None and value['player']['speed'] == 0 and
                          value['timeline'].get('mode') == 'replay' and value['timeline'].get('paused') is True,
                          timeout=20)
        first = self.sample(event=True)
        if first['player']['url']!=before['player']['url']:
            raise AssertionError('Pause replaced the native live source instead of freezing its current frame.')
        native_origin=before['timeline'].get('native_origin');replay_origin=first['timeline'].get('replay_origin')
        if (not isinstance(native_origin,(int,float)) or not isinstance(replay_origin,(int,float)) or
                abs(native_origin+before['player']['position']-replay_origin-first['player']['position'])>1):
            raise AssertionError('Pause did not preserve the watched live position in the EVENT timeline.')
        if not first['player']['canseek'] or first['player']['position'] < 12:
            raise AssertionError('Native replay did not start at a seekable buffered position.')
        self.phase = 'paused-event-growth'
        deadline = self.clock() + self.pause_seconds
        paused = [first]
        while self.clock() < deadline:
            self.sleep(.5)
            value = self.sample(event=True)
            player = value['player']
            if (not player or player['speed'] != 0 or value['channel'] != self.context['channel'] or
                    value['timeline'].get('mode') != 'replay' or player['url'] != first['player']['url'] or
                    abs(player['position'] - first['player']['position']) > .75):
                raise AssertionError('Paused native replay moved, restarted or silently jumped to live.')
            if value['event']['segments'][:len(first['event']['segments'])] != first['event']['segments']:
                raise AssertionError('The paused EVENT replay lost its stable segment origin.')
            self.no_new_connections(baseline)
            paused.append(value)
        last = paused[-1]
        if (last['event']['seconds'] - first['event']['seconds'] < 5 or
                len(last['event']['segments']) - len(first['event']['segments']) < 2 or
                last['timeline'].get('buffer_seconds', 0) - first['timeline'].get('buffer_seconds', 0) < 5):
            raise AssertionError('The pause producer or growing EVENT playlist stopped capturing media.')
        if last['player']['total'] - first['player']['total'] < 3:
            raise AssertionError('Native Kodi total duration did not grow with the paused EVENT playlist.')
        self.phase = 'resume'
        self.remote('pause')
        resume_at = self.clock()
        resumed = self.wait(lambda value: value['player'] is not None and value['player']['speed'] == 1 and
                            value['player']['position'] - last['player']['position'] >= 1, timeout=10, event=True)
        if (resumed['player']['url'] != first['player']['url'] or resumed['timeline'].get('mode') != 'replay' or
                resumed['player']['position'] - last['player']['position'] > self.clock() - resume_at + 3):
            raise AssertionError('Resume silently jumped away from the saved replay position.')
        self.phase = 'remote-rewind'
        self.remote('rewind')
        rewound = self.wait(lambda value: value['player'] is not None and value['player']['speed'] == 1 and
                            value['player']['position'] <= resumed['player']['position'] - 5, timeout=8, event=True)
        self.phase = 'remote-forward'
        self.remote('forward')
        forwarded = self.wait(lambda value: value['player'] is not None and value['player']['speed'] == 1 and
                              value['player']['position'] >= rewound['player']['position'] + 5, timeout=8, event=True)
        for value in (rewound, forwarded):
            if value['player']['url'] != first['player']['url'] or value['timeline'].get('mode') != 'replay':
                raise AssertionError('Native seek replaced the replay instead of seeking within it.')
        self.no_new_connections(baseline)
        self.phase = 'go-live'
        self.remote('live')
        live = self.wait(lambda value: value['player'] is not None and value['player']['speed'] == 1 and
                         value['timeline'].get('mode') == 'live' and value['channel'] == self.context['channel'], timeout=20)
        if live['player']['url'] == first['player']['url']:
            raise AssertionError('Go Live retained the EVENT replay media URL.')
        stats = self.no_new_connections(baseline)
        return {'paused_seconds': self.pause_seconds, 'paused_position_drift':
                max(v['player']['position'] for v in paused) - min(v['player']['position'] for v in paused),
                'event_duration_growth': last['event']['seconds'] - first['event']['seconds'],
                'native_total_growth': last['player']['total'] - first['player']['total'],
                'buffer_duration_growth': last['timeline']['buffer_seconds'] - first['timeline']['buffer_seconds'],
                'provider_opened_delta': stats['opened'] - baseline['opened'], 'provider_peak': stats['peak'],
                'production_remote_pause_resume_seek_live': True, 'stable_event_origin': True}

    def run(self):
        result = {'format': 1, 'status': 'failed', 'synthetic_only': True,
                  'runtime': 'already-running isolated desktop Kodi', 'hardware_boot_tested': False,
                  'usb_hardware_tested': False, 'clip_seconds': self.context['clip_seconds']}
        if self.context.get('source_identity'):result['runtime_source_sha256']=self.context['source_identity']
        original = copy.deepcopy(self.context['experience'].prefs())
        try:
            result['silence'] = self.quiet()
            self.context['experience'].set_prefs(timeshift=True, timeshift_minutes=180,
                                                timeshift_megabytes=2048, startup_last=False)
            result['checks'] = self.exercise()
            result['status'] = 'passed'
        except Exception as exc:
            result['error'] = type(exc).__name__ + ': ' + str(exc)[:1000]
        finally:
            try:
                result['cleanup'] = self.stop_cleanly()
            except Exception as exc:
                result['status'] = 'failed'
                result['cleanup_error'] = type(exc).__name__ + ': ' + str(exc)[:1000]
            try:
                self.context['experience'].set_prefs(**original)
                result['original_preferences_restored'] = self.context['experience'].prefs() == original
                if not result['original_preferences_restored']:
                    result['status'] = 'failed'
            except Exception as exc:
                result['status'] = 'failed'
                result['restore_error'] = type(exc).__name__
            if self.context.get('source_identity'):
                try:
                    unchanged=replay_source_identity(self.context['runtime'],self.context['source'])==self.context['source_identity']
                    result['source_unchanged_during_journey']=unchanged
                    if not unchanged:result['status']='failed'
                except Exception:
                    result['source_unchanged_during_journey']=False;result['status']='failed'
        result['samples'] = self.samples
        result['elapsed_seconds'] = round(self.clock() - self.started, 3)
        atomic(self.report, result)
        return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--work', required=True)
    parser.add_argument('--report')
    parser.add_argument('--base-url')
    parser.add_argument('--pause-seconds', type=float, default=15)
    args = vars(parser.parse_args())
    result = ReplayJourney(**args).run()
    print(json.dumps({key: value for key, value in result.items() if key != 'samples'}, indent=2))
    raise SystemExit(0 if result['status'] == 'passed' else 1)
