"""Replay QA contract with a deterministic fake bridge; no native process/network."""
from pathlib import Path
import copy
import json
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.qa.bridge import PURPOSE
from tools.qa.replay_v20 import ReplayJourney, event_manifest, loopback_url,native_loopback_url,replay_source_identity,REPLAY_FILES


class FakeExperience:
    def __init__(self):
        self.value = {'timeshift': False, 'timeshift_minutes': 30, 'timeshift_megabytes': 128,
                      'startup_last': True, 'home_rows': ['live', 'favourites']}
        self.original = copy.deepcopy(self.value)

    def prefs(self):
        return copy.deepcopy(self.value)

    def set_prefs(self, **values):
        self.value.update(copy.deepcopy(values))


class FakeBridge:
    def __init__(self, folder):
        self.folder = folder
        self.now = 0
        self.mode = 'idle'
        self.position = 0
        self.buffer = 30
        self.total = 30
        self.speed = 0
        self.audio = {'volume': 15, 'muted': False}
        self.sound = 'resource.uisounds.kodi'
        self.calls = []
        self.opened = self.active = self.peak = 0
        self.freeze_total = False
        self.freeze_capture = False
        self.slide_origin = False
        self.move_while_paused = False
        self.reconnect_pause = False
        self.jump_resume = False
        self.keep_buffer = False
        self.refuse_mute = False
        self.first_segment = 0
        self.source_selection=1
        self.jump_on_pause=False;self.replace_on_pause=False

    def sleep(self, seconds):
        self.now += seconds
        if self.mode != 'idle':
            if not self.freeze_capture:
                self.buffer += seconds
            if self.slide_origin and self.mode == 'replay' and self.speed == 0:
                self.first_segment += 1
            if not self.freeze_total:
                self.total += seconds
            if self.speed == 1 or self.move_while_paused:
                self.position += seconds

    def command(self, kind, payload=''):
        self.assert_silent()
        self.calls.append(('store', kind, payload))
        if kind != 'play' or payload != '1':
            raise AssertionError('Unsupported store operation')
        self.mode = 'live'
        self.speed = 1
        self.position = 20
        self.opened += 1
        self.active = self.peak = 1
        directory = self.folder / '.sofatv-timeshift/session'
        directory.mkdir(parents=True, exist_ok=True)
        (directory / 'part-00000000.ts').write_bytes(b'synthetic-only')

    def assert_silent(self):
        if self.audio != {'volume': 0, 'muted': True} or self.sound != '':
            raise AssertionError('Playback/navigation before confirmed silent audio')

    def builtin(self, value):
        self.assert_silent()
        prefix = 'NotifyAll(SofaTV,SofaTV.Remote,'
        if not value.startswith(prefix) or not value.endswith(')'):
            raise AssertionError('Unsupported builtin')
        command = json.loads(value[len(prefix):-1])
        if set(command) != {'command'}:
            raise AssertionError('Not the production remote envelope')
        command = command['command']
        self.calls.append(('remote', command))
        if command == 'stop':
            self.mode = 'idle'
            self.speed = self.active = 0
            if not self.keep_buffer:
                root = self.folder / '.sofatv-timeshift'
                if root.exists():
                    for path in sorted(root.rglob('*'), reverse=True):
                        path.unlink() if path.is_file() else path.rmdir()
        elif command == 'pause':
            if self.mode == 'live':
                self.mode = 'replay'
                self.speed = 0
                if self.jump_on_pause:self.position+=15
                if self.replace_on_pause:self.source_selection+=1
                if self.reconnect_pause:
                    self.opened += 1
            else:
                self.speed = 1 if self.speed == 0 else 0
                if self.jump_resume and self.speed == 1:
                    self.position += 80
        elif command == 'rewind':
            self.position -= 10
        elif command == 'forward':
            self.position += 10
        elif command == 'live':
            self.mode = 'live'
            self.speed = 1
            self.source_selection+=1
        else:
            raise AssertionError('Unsupported production remote command')
        return {'queued': True}

    @staticmethod
    def stamp(value):
        return {'hours': 0, 'minutes': int(value) // 60, 'seconds': int(value) % 60,
                'milliseconds': int(round((value % 1) * 1000))}

    def rpc(self, method, params=None):
        params = params or {}
        self.calls.append(('rpc', method))
        if method == 'Application.GetProperties':
            return dict(self.audio)
        if method == 'Application.SetVolume':
            self.audio['volume'] = params['volume']
            self.audio['muted'] = False  # Kodi may unmute while setting volume.
            return params['volume']
        if method == 'Application.SetMute':
            self.audio['muted'] = False if self.refuse_mute else params['mute']
            return self.audio['muted']
        if method == 'Settings.GetSettingValue':
            if params['setting'] != 'lookandfeel.soundskin':
                raise AssertionError('Unexpected setting')
            return {'value': self.sound}
        if method == 'Settings.SetSettingValue':
            if params['setting'] != 'lookandfeel.soundskin':
                raise AssertionError('Unexpected setting')
            self.sound = params['value']
            return True
        if method == 'Player.GetActivePlayers':
            return [] if self.mode == 'idle' else [{'type': 'video', 'playerid': 1}]
        if method == 'Player.GetProperties':
            self.assert_silent()
            if set(params['properties']) != {'speed', 'time', 'totaltime', 'canseek'}:
                raise AssertionError('Unexpected native property request')
            return {'speed': self.speed, 'time': self.stamp(self.position),
                    'totaltime': self.stamp(self.total), 'canseek': True}
        if method == 'Player.GetItem':
            if params['properties'] != ['file']:
                raise AssertionError('Unexpected item request')
            return {'item': {'file': 'http://127.0.0.1:19000/live-%04d.m3u8'%self.source_selection}}
        raise AssertionError('Unsupported Kodi RPC: ' + method)

    def state(self):
        return {'properties': {'current-channel': '' if self.mode == 'idle' else '1',
                               'playback-timeline': json.dumps({'mode': self.mode,
                                   'buffer_seconds': self.buffer, 'paused': self.speed == 0,
                                   'position': self.position, 'total': self.total,
                                   'native_origin':1000,'replay_origin':1000})}}

    def fetch(self, url, maximum):
        if url == 'http://127.0.0.1:18776/stats':
            return json.dumps({'opened': self.opened, 'active': self.active, 'peak': self.peak}).encode()
        if url != 'http://127.0.0.1:19000/live-%04d.m3u8'%self.source_selection:
            raise AssertionError('Nonfixture network operation: ' + url)
        count = int(self.buffer // 3)
        text = '#EXTM3U\n#EXT-X-PLAYLIST-TYPE:EVENT\n'
        text += ''.join('#EXTINF:3.000000,\npart-%08d.ts\n' % i
                        for i in range(self.first_segment, self.first_segment + count))
        return text.encode()


class ReplayContractTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.work = Path(self.temp.name)
        (self.work / '.sofatv-qa-work.json').write_text(json.dumps({'format': 1, 'purpose': PURPOSE}))
        self.folder = self.work / 'recording-drive'
        self.folder.mkdir()
        self.bridge = FakeBridge(self.folder)
        self.experience = FakeExperience()

    def journey(self, **kwargs):
        context = {'store': self.bridge, 'experience': self.experience, 'folder': self.folder,
                   'base_url': 'http://127.0.0.1:18776', 'channel': '1', 'clip_seconds': 120}
        return ReplayJourney(self.work, context=context, bridge=self.bridge, fetch=self.bridge.fetch,
                             clock=lambda: self.bridge.now, sleep=self.bridge.sleep, **kwargs)

    def test_complete_journey_uses_production_remote_and_native_player_observations(self):
        result = self.journey().run()
        self.assertEqual(result['status'], 'passed', result)
        self.assertEqual(result['checks']['provider_opened_delta'], 1)
        self.assertEqual(result['checks']['provider_peak'], 1)
        self.assertGreaterEqual(result['checks']['native_total_growth'], 3)
        self.assertEqual(result['checks']['paused_position_drift'], 0)
        self.assertEqual(result['cleanup'], {'provider_active': 0, 'buffer_entries': 0,
                                            'native_player_stopped': True})
        self.assertEqual([call[1] for call in self.bridge.calls if call[0] == 'remote'],
                         ['stop', 'pause', 'pause', 'rewind', 'forward', 'live', 'stop'])
        self.assertIn(('rpc', 'Player.GetItem'), self.bridge.calls)
        self.assertEqual(self.experience.prefs(), self.experience.original)
        self.assertEqual(json.loads((self.work / 'replay-v20.json').read_text())['status'], 'passed')

    def check_failure(self, expected):
        result = self.journey().run()
        self.assertEqual(result['status'], 'failed')
        self.assertIn(expected, result.get('error', ''))
        self.assertEqual(self.experience.prefs(), self.experience.original)
        self.assertEqual(self.bridge.active, 0)
        self.assertEqual(self.bridge.mode, 'idle')
        self.assertEqual([call[1] for call in self.bridge.calls if call[0] == 'remote'][-1], 'stop')
        return result

    def test_growing_http_event_with_frozen_native_total_fails(self):
        self.bridge.freeze_total = True
        self.check_failure('Native Kodi total duration did not grow')

    def test_pause_must_keep_the_previously_watched_frame_not_a_new_stable_position(self):
        self.bridge.jump_on_pause=True
        self.check_failure('preserve the watched live position')

    def test_pause_must_not_replace_the_native_media_uri(self):
        self.bridge.replace_on_pause=True
        self.check_failure('Pause replaced the native live source')

    def test_native_pause_position_motion_fails_and_stops(self):
        self.bridge.move_while_paused = True
        self.check_failure('silently jumped')

    def test_paused_capture_cannot_freeze_while_native_clock_is_paused(self):
        self.bridge.freeze_capture = True
        self.check_failure('stopped capturing media')

    def test_event_manifest_cannot_slide_away_from_paused_origin(self):
        self.bridge.slide_origin = True
        self.check_failure('lost its stable segment origin')

    def test_pause_cannot_reopen_provider_connection(self):
        self.bridge.reconnect_pause = True
        self.check_failure('reopened or overlapped')

    def test_resume_cannot_silently_jump_forward(self):
        self.bridge.jump_resume = True
        self.check_failure('Resume silently jumped')

    def test_stop_requires_buffer_files_removed(self):
        self.bridge.keep_buffer = True
        result = self.journey().run()
        self.assertEqual(result['status'], 'failed')
        self.assertIn('remove its buffer files', result['cleanup_error'])
        self.assertEqual(self.experience.prefs(), self.experience.original)

    def test_unconfirmed_mute_prevents_playback(self):
        self.bridge.refuse_mute = True
        result = self.journey().run()
        self.assertEqual(result['status'], 'failed')
        self.assertIn('Mute, zero volume', result['error'])
        self.assertFalse(any(call[0] == 'store' for call in self.bridge.calls))
        self.assertEqual(self.experience.prefs(), self.experience.original)

    def test_invalid_pause_duration_is_rejected_before_native_commands(self):
        for seconds in (0, 11, 121, float('nan')):
            with self.subTest(seconds=seconds), self.assertRaises(ValueError):
                self.journey(pause_seconds=seconds)
        self.assertEqual(self.bridge.calls, [])

    def test_unmarked_work_is_rejected_before_native_commands(self):
        (self.work / '.sofatv-qa-work.json').unlink()
        with self.assertRaises(FileNotFoundError):
            self.journey()
        self.assertEqual(self.bridge.calls, [])

    def test_manifest_requires_event_growth_contract(self):
        valid = b'#EXTM3U\n#EXT-X-PLAYLIST-TYPE:EVENT\n#EXTINF:3,\npart-00000000.ts\n'
        self.assertEqual(event_manifest(valid)['seconds'], 3)
        for raw in (valid.replace(b'EVENT', b'VOD'), valid + b'#EXT-X-ENDLIST\n',
                    valid.replace(b'part-00000000.ts', b'../outside.ts'),
                    valid.replace(b'3,', b'nan,')):
            with self.subTest(raw=raw), self.assertRaises((ValueError, AssertionError)):
                event_manifest(raw)

    def test_external_or_credential_urls_are_rejected(self):
        for url in ('http://example.com:80/media', 'http://localhost:80/media',
                    'https://127.0.0.1:443/media', 'http://qa:qa@127.0.0.1:80/media',
                    'http://127.0.0.1/media', 'file:///tmp/media'):
            with self.subTest(url=url), self.assertRaises(ValueError):
                loopback_url(url)
        self.assertEqual(loopback_url('http://127.0.0.1:1234/media'), 'http://127.0.0.1:1234/media')

    def test_native_url_options_are_removed_before_loopback_validation(self):
        self.assertEqual(native_loopback_url('http://127.0.0.1:1234/replay.m3u8|seekable=1'),
                         'http://127.0.0.1:1234/replay.m3u8')
        self.assertIsNone(native_loopback_url(''))
        with self.assertRaises(ValueError):native_loopback_url('http://example.com:80/replay|seekable=1')

    def test_player_disappearing_between_native_snapshots_is_confirmed_as_stopped(self):
        self.bridge.mode='replay';original=self.bridge.rpc
        def disappearing(method,params=None):
            if method=='Player.GetItem':
                self.bridge.mode='idle';return {'item':{'file':''}}
            return original(method,params)
        self.bridge.rpc=disappearing
        journey=self.journey();journey.quiet();value=journey.sample()
        self.assertIsNone(value['player'])
        self.assertEqual(self.bridge.calls[-1],('rpc','Player.GetActivePlayers'))

    def test_empty_item_while_player_still_active_does_not_fake_stop_or_event_proof(self):
        self.bridge.mode='replay';original=self.bridge.rpc
        self.bridge.rpc=lambda method,params=None:({'item':{'file':''}} if method=='Player.GetItem' else original(method,params))
        journey=self.journey();journey.quiet();self.assertIsNotNone(journey.sample()['player'])
        with self.assertRaisesRegex(AssertionError,'no media item URL'):journey.sample(event=True)

    def test_rejected_snapshot_is_stopped_only_after_original_player_disappears(self):
        original=self.bridge.rpc
        for failure in ('Player.GetProperties','Player.GetItem'):
            with self.subTest(failure=failure):
                self.bridge.mode='replay'
                def disappearing(method,params=None):
                    if method==failure:
                        self.bridge.mode='idle';raise RuntimeError('Kodi JSON-RPC rejected '+method)
                    return original(method,params)
                self.bridge.rpc=disappearing;journey=self.journey();journey.quiet()
                self.assertIsNone(journey.sample()['player'])

    def test_rejected_snapshot_while_player_remains_active_is_not_hidden(self):
        self.bridge.mode='replay';original=self.bridge.rpc
        def failing(method,params=None):
            if method=='Player.GetProperties':raise RuntimeError('Actual snapshot failure')
            return original(method,params)
        self.bridge.rpc=failing;journey=self.journey();journey.quiet()
        with self.assertRaisesRegex(RuntimeError,'Actual snapshot failure'):journey.sample()

    def test_stale_runtime_code_cannot_be_qualified_as_current_replay_source(self):
        source=self.work/'source';runtime=self.work/'portable_data'
        for name in REPLAY_FILES:
            for root in (source,runtime):
                path=root/'addons/script.sofatv'/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_text('current '+name)
        identity=replay_source_identity(runtime,source);self.assertEqual(set(identity),set(REPLAY_FILES))
        (runtime/'addons/script.sofatv/service.py').write_text('old service')
        with self.assertRaisesRegex(ValueError,'differs from current source'):replay_source_identity(runtime,source)


if __name__ == '__main__':
    unittest.main()
