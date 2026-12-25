"""Native live anchors use real loopback HTTP and synthetic PDT segments only.

These checks never launch Kodi, FFmpeg, a device, or an external connection.
"""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'addons/script.sofatv'))
from resources.lib.core import Store
from resources.lib.recording import Timers
from resources.lib.timeshift import Timeshift, TimeshiftError


EPOCH = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)


class RunningCapture:
    def __init__(self):
        self.done = False

    def poll(self):
        return 0 if self.done else None

    def terminate(self):
        self.done = True

    def wait(self, timeout=None):
        return 0

    def kill(self):
        self.done = True


def parse_manifest(text):
    sequence = None
    names = []
    stamps = []
    durations = []
    for line in text.splitlines():
        if line.startswith('#EXT-X-MEDIA-SEQUENCE:'):
            sequence = int(line.split(':', 1)[1])
        elif line.startswith('#EXT-X-PROGRAM-DATE-TIME:'):
            stamps.append(datetime.fromisoformat(line.split(':', 1)[1].replace('Z', '+00:00')).timestamp())
        elif line.startswith('#EXTINF:'):
            durations.append(float(line.split(':', 1)[1].split(',', 1)[0]))
        elif line and not line.startswith('#'):
            names.append(line)
    return {'sequence': sequence, 'names': names, 'stamps': stamps, 'durations': durations}


class NativeLiveAnchorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='sofatv-native-live-contract-')
        self.root = Path(self.temp.name)
        self.store = Store(self.root / 'profile')
        self.timers = Timers(self.store)
        self.drive = self.root / 'drive'
        self.drive.mkdir()
        self.timers.set_folder(self.drive)
        self.prefs = {'timeshift_minutes': 5, 'timeshift_megabytes': 128}
        self.ts = Timeshift(self.timers, lambda: self.prefs, ffmpeg='/bin/true')
        self.ts.directory = self.root / 'segments'
        self.ts.directory.mkdir()
        self.ts.process = RunningCapture()
        self.ts.media.set(self.ts.directory, self.ts.manifest)
        self.ts.last_progress = time.monotonic()
        self.rows = []
        self.opener = build_opener(ProxyHandler({}))

    def tearDown(self):
        self.ts.close()
        self.temp.cleanup()

    def test_target_rounds_advertised_extinf_to_nearest_second(self):
        for value, expected in ((.1, 1), (3.2, 3), (8.333333, 8), (8.499999, 8),
                                (8.4999998, 9), (8.5, 9), (8.9, 9)):
            with self.subTest(seconds=value):
                body = Timeshift._playlist([(Path('part-00000001.ts'), value, '')])
                self.assertIn('#EXT-X-TARGETDURATION:%d\n' % expected, body)
                self.assertIn('#EXTINF:%.6f,\n' % value, body)

    def test_eight_second_native_refresh_survives_pause_and_event_extension(self):
        self.capture_target = 8
        self.add(8.333333)
        url = self.native()
        live = self.fetch(url)[1]
        self.assertIn('#EXT-X-TARGETDURATION:8\n', live)
        self.add(8.333333)
        self.assertEqual(len(parse_manifest(self.fetch(url)[1])['names']), 2)
        self.ts.pause_native(15)
        self.add(8.333333, 8.499999)
        paused = self.fetch(url)[1]
        self.assertIn('#EXT-X-PLAYLIST-TYPE:EVENT', paused)
        self.assertIn('#EXT-X-TARGETDURATION:8\n', paused)
        self.assertEqual(len(parse_manifest(paused)['names']), 4)
        self.assertFalse(self.ts.replay_pressure)
        self.add(8.5)
        final = self.fetch(url)[1]
        self.assertIn('#EXT-X-ENDLIST', final)
        self.assertEqual(parse_manifest(final)['names'], parse_manifest(paused)['names'])
        self.assertTrue(self.ts.replay_pressure)

    def test_native_target_honors_producer_and_requests_refresh_on_overflow(self):
        self.add(8.333333)
        url = self.native()
        initial = self.fetch(url)[1]
        self.assertIn('#EXT-X-TARGETDURATION:9\n', initial)
        self.add(9.499999)
        extended = self.fetch(url)[1]
        self.assertEqual(len(parse_manifest(extended)['names']), 2)
        self.assertFalse(self.ts.replay_status()['refresh_live'])
        self.add(9.5)
        self.assertEqual(self.fetch(url)[1], extended)
        self.assertTrue(self.ts.replay_status()['refresh_live'])

    def test_historical_event_uses_same_fractional_duration_rule(self):
        self.capture_target = 8
        self.add(8.333333, 8.333333, 8.333333)
        url = self.ts.replay(position=1)['url']
        self.assertIn('#EXT-X-TARGETDURATION:8\n', self.fetch(url)[1])
        self.add(8.333333)
        replay = self.fetch(url)[1]
        self.assertEqual(len(parse_manifest(replay)['names']), 4)
        self.assertNotIn('#EXT-X-ENDLIST', replay)

    def test_pause_pins_same_native_uri_origin_and_appends_without_seeking(self):
        self.add(3,3,3);native,first=self.pin();self.add(3,3)
        before=parse_manifest(self.fetch(native)[1]);producer=self.ts.process
        value=self.ts.pause_native(4)
        self.assertEqual(value['url'],native);self.assertEqual(value['position'],4)
        self.assertEqual(len(self.ts.media.playlists),1)
        paused=self.fetch(native)[1];self.assertIn('#EXT-X-PLAYLIST-TYPE:EVENT',paused)
        self.assertEqual(parse_manifest(paused)['names'],before['names'])
        self.add(3,3);grown=parse_manifest(self.fetch(native)[1])
        self.assertEqual(grown['names'][:len(before['names'])],before['names'])
        self.assertEqual(grown['stamps'][0],before['stamps'][0]);self.assertIs(self.ts.process,producer)

    def test_native_pause_cannot_pin_before_native_get_or_after_file_loss(self):
        self.add(3,3,3);self.ts.native_live()
        with self.assertRaises(TimeshiftError):self.ts.pause_native(4)
        self.assertFalse(self.ts.replay_active)
        self.pin();self.ts._native_entries[0][0].unlink()
        with self.assertRaises(TimeshiftError):self.ts.pause_native(4)
        self.assertFalse(self.ts.replay_active)

    def test_paused_native_event_survives_historical_handoff_until_native_release(self):
        self.add(3,3,3,3,3,3);native,first=self.pin();self.add(3,3)
        self.fetch(native);self.ts.pause_native(4);producer=self.ts.process
        old=parse_manifest(self.fetch(native)[1]);history=self.ts.replay_from_native(4,delta=-10)
        self.assertNotEqual(history['url'],native);self.assertEqual(len(self.ts.media.playlists),2)
        self.assertEqual(parse_manifest(self.fetch(native)[1])['names'],old['names'])
        self.assertIn('#EXT-X-PLAYLIST-TYPE:EVENT',self.fetch(history['url'])[1]);self.assertIs(self.ts.process,producer)
        self.ts.release_live()
        with self.assertRaises(HTTPError):self.fetch(native)
        self.assertIn('#EXT-X-PLAYLIST-TYPE:EVENT',self.fetch(history['url'])[1])

    def test_native_window_leaves_capture_room_and_older_history_in_shared_ring(self):
        self.prefs['timeshift_minutes']=1;self.add(*([3]*20));native,first=self.pin();self.add(*([3]*20))
        current=parse_manifest(self.fetch(native)[1]);self.assertEqual(sum(current['durations']),30)
        shared=parse_manifest(self.fetch(self.ts.media.url())[1]);self.assertEqual(len(shared['names']),40)
        self.ts.pause_native(15);self.assertEqual(self.ts.replay_total,30)
        self.add(*([3]*5));self.ts.tick();self.assertFalse(self.ts.replay_pressure)

    def add(self, *durations, with_pdt=True):
        for duration in durations:
            number = len(self.rows)
            start = sum(row['duration'] for row in self.rows)
            name = 'part-%08d.ts' % number
            (self.ts.directory / name).write_bytes(b'G' + bytes(187))
            self.rows.append({'name': name, 'duration': float(duration), 'start': start})
        self.write_capture(with_pdt=with_pdt)

    def write_capture(self, with_pdt=True):
        lines = ['#EXTM3U', '#EXT-X-TARGETDURATION:%d' % getattr(self, 'capture_target', 9),
                 '#EXT-X-MEDIA-SEQUENCE:0']
        for row in self.rows:
            if with_pdt:
                stamp = (EPOCH + timedelta(seconds=row['start'])).isoformat(timespec='microseconds')
                lines.append('#EXT-X-PROGRAM-DATE-TIME:' + stamp)
            lines.extend(('#EXTINF:%.6f,' % row['duration'], row['name']))
        (self.ts.directory / 'capture.m3u8').write_text('\n'.join(lines) + '\n')

    def fetch(self, url, method='GET'):
        with self.opener.open(Request(url, method=method), timeout=3) as response:
            return response.status, response.read().decode(), dict(response.headers)

    def gone(self, url):
        with self.assertRaises(HTTPError) as raised:
            self.fetch(url)
        self.assertEqual(raised.exception.code, 404)

    def native(self):
        url = self.ts.native_live()
        self.assertRegex(url, r'^http://127\.0\.0\.1:\d+/[^/]+/live-[a-f0-9]{16}\.m3u8$')
        return url

    def pin(self):
        url = self.native()
        status, text, headers = self.fetch(url)
        self.assertEqual(status, 200)
        return url, parse_manifest(text)

    def test_native_first_get_is_exactly_latest_closed_segment_and_pins_pdt(self):
        self.add(2.25, 4.5, 3.75)
        url = self.native()
        self.assertIsNone(self.ts.replay_status()['native_origin'])
        status, text, headers = self.fetch(url)
        value = parse_manifest(text)
        self.assertEqual(status, 200)
        self.assertEqual(value['names'], [self.rows[-1]['name']])
        self.assertEqual(value['sequence'], 2)
        self.assertEqual(value['durations'], [3.75])
        self.assertEqual(value['stamps'], [EPOCH.timestamp() + 6.75])
        self.assertAlmostEqual(self.ts.replay_status()['native_origin'], value['stamps'][0])
        self.assertNotIn('#EXT-X-ENDLIST', text)

    def test_native_gets_append_segments_without_changing_first_origin(self):
        self.add(2.25, 4.5, 3.75)
        url, first = self.pin()
        origin = self.ts.replay_status()['native_origin']
        self.add(1.5, 5.25)
        second = parse_manifest(self.fetch(url)[1])
        self.assertEqual(second['sequence'], first['sequence'])
        self.assertEqual(second['names'], [row['name'] for row in self.rows[2:]])
        self.assertEqual(second['stamps'][0], first['stamps'][0])
        self.assertEqual(second['durations'], [3.75, 1.5, 5.25])
        self.assertEqual(self.ts.replay_status()['native_origin'], origin)

    def test_native_url_access_is_idempotent_until_selection_is_released(self):
        self.add(2.25, 4.5, 3.75)
        native, first = self.pin()
        origin = self.ts.replay_status()['native_origin']
        self.add(1.5)
        self.assertEqual(self.ts.native_live(), native)
        self.assertEqual(self.ts.replay_status()['native_origin'], origin)
        self.assertEqual(parse_manifest(self.fetch(native)[1])['names'][0], first['names'][0])
        self.assertEqual(len(self.ts.media.playlists), 1)

    def test_head_probe_does_not_pin_and_first_get_selects_new_latest(self):
        self.add(2.25, 4.5, 3.75)
        url = self.native()
        status, text, headers = self.fetch(url, 'HEAD')
        self.assertEqual((status, text), (200, ''))
        self.assertGreater(int(headers['Content-Length']), 0)
        self.assertIsNone(self.ts.replay_status()['native_origin'])
        self.add(1.5)
        value = parse_manifest(self.fetch(url)[1])
        self.assertEqual(value['names'], [self.rows[-1]['name']])
        self.assertAlmostEqual(self.ts.replay_status()['native_origin'], EPOCH.timestamp() + 10.5)

    def test_shared_full_ring_get_and_head_cannot_select_native_origin(self):
        self.add(2.25, 4.5, 3.75)
        native = self.native()
        full = parse_manifest(self.fetch(self.ts.media.url())[1])
        self.assertEqual(full['names'], [row['name'] for row in self.rows])
        self.fetch(self.ts.media.url(), 'HEAD')
        self.assertIsNone(self.ts.replay_status()['native_origin'])
        self.add(1.5)
        selected = parse_manifest(self.fetch(native)[1])
        self.assertEqual(selected['names'], [self.rows[-1]['name']])

    def test_native_to_event_position_uses_pdt_and_variable_segment_durations(self):
        self.add(2.25, 4.5, 3.75)
        native, _ = self.pin()
        self.add(1.5, 5.25)
        replay = self.ts.replay_from_native(1.125)
        self.assertAlmostEqual(replay['position'], 6.75 + 1.125)
        self.assertAlmostEqual(replay['total'], 17.25)
        event = self.fetch(replay['url'])[1]
        self.assertIn('#EXT-X-PLAYLIST-TYPE:EVENT', event)
        self.assertNotIn('#EXT-X-ENDLIST', event)
        self.assertEqual(parse_manifest(event)['names'], [row['name'] for row in self.rows])
        state = self.ts.replay_status()
        self.assertAlmostEqual(state['native_origin'], EPOCH.timestamp() + 6.75)
        self.assertAlmostEqual(state['replay_origin'], EPOCH.timestamp())
        self.assertEqual(len(self.ts.media.playlists), 2)

    def test_pruned_ring_changes_event_origin_without_losing_native_time_mapping(self):
        self.add(2.25, 4.5, 3.75, 1.5)
        native, _ = self.pin()
        self.add(5.25)
        (self.ts.directory / self.rows[0]['name']).unlink()
        replay = self.ts.replay_from_native(.5)
        self.assertAlmostEqual(replay['position'], 10.5 + .5 - 2.25)
        self.assertAlmostEqual(self.ts.replay_status()['native_origin'], EPOCH.timestamp() + 10.5)
        self.assertAlmostEqual(self.ts.replay_status()['replay_origin'], EPOCH.timestamp() + 2.25)

    def test_native_mapping_uses_budget_selected_event_origin_instead_of_full_ring_start(self):
        self.add(2.25, 4.5, 3.75, 1.5, 5.25, 2.5, 3.125, 3.875, 2.25, 4.5)
        self.pin()
        self.prefs['timeshift_minutes'] = .7
        replay = self.ts.replay_from_native(.5)
        event = parse_manifest(self.fetch(replay['url'])[1])
        self.assertNotEqual(event['names'][0], self.rows[0]['name'])
        self.assertAlmostEqual(self.ts.replay_status()['native_origin'], EPOCH.timestamp() + 29)
        self.assertAlmostEqual(self.ts.replay_status()['replay_origin'], EPOCH.timestamp() + 19.75)
        self.assertAlmostEqual(replay['position'], 9.75)

    def test_native_sequence_never_rewinds_when_its_old_segment_is_pruned(self):
        self.add(2.25, 4.5, 3.75)
        native, first = self.pin()
        origin = self.ts.replay_status()['native_origin']
        self.add(1.5, 5.25)
        (self.ts.directory / self.rows[2]['name']).unlink()
        second = parse_manifest(self.fetch(native)[1])
        self.assertGreaterEqual(second['sequence'], first['sequence'])
        self.assertEqual(second['names'], [row['name'] for row in self.rows[3:]])
        self.assertAlmostEqual(self.ts.replay_status()['native_origin'], EPOCH.timestamp()+self.rows[3]['start'])
        self.assertTrue(all((self.ts.directory / name).is_file() for name in second['names']))

    def test_pause_outside_retained_buffer_fails_instead_of_silently_clamping(self):
        self.add(2.25, 4.5, 3.75)
        self.pin()
        self.add(1.5, 5.25)
        for row in self.rows[:3]:
            (self.ts.directory / row['name']).unlink()
        with self.assertRaises(TimeshiftError):
            self.ts.replay_from_native(.5, delta=0)
        self.assertFalse(self.ts.replay_active, 'A rejected Pause left an unused EVENT pinned.')
        self.assertIsNone(self.ts.replay_status()['replay_origin'])
        self.assertEqual(len(self.ts.media.playlists), 1)

    def test_explicit_rewind_may_clamp_to_start_of_retained_event(self):
        self.add(2.25, 4.5, 3.75)
        self.pin()
        self.add(1.5, 5.25)
        for row in self.rows[:3]:
            (self.ts.directory / row['name']).unlink()
        replay = self.ts.replay_from_native(.5, delta=-10)
        self.assertEqual(replay['position'], 0)

    def test_pause_beyond_captured_end_fails_instead_of_clamping_to_live(self):
        self.add(2.25, 4.5, 3.75)
        self.pin()
        with self.assertRaises(TimeshiftError):
            self.ts.replay_from_native(1000)
        self.assertFalse(self.ts.replay_active, 'A rejected Pause left an unused EVENT pinned.')
        self.assertIsNone(self.ts.replay_status()['replay_origin'])
        self.assertEqual(len(self.ts.media.playlists), 1)

    def test_failed_mapping_keeps_a_preexisting_selected_event(self):
        self.add(2.25, 4.5, 3.75)
        self.pin()
        replay = self.ts.replay_from_native(.5)
        origin = self.ts.replay_status()['replay_origin']
        with self.assertRaises(TimeshiftError):
            self.ts.replay_from_native(1000)
        self.assertTrue(self.ts.replay_active)
        self.assertEqual(self.ts.replay_status()['replay_origin'], origin)
        self.assertIn('#EXT-X-PLAYLIST-TYPE:EVENT', self.fetch(replay['url'])[1])
        self.assertEqual(len(self.ts.media.playlists), 2)

    def test_replay_requires_first_native_get_not_allocation_or_head(self):
        self.add(2.25, 4.5, 3.75)
        native = self.native()
        self.fetch(native, 'HEAD')
        with self.assertRaises(TimeshiftError):
            self.ts.replay_from_native(.5)
        self.assertIsNone(self.ts.replay_status()['native_origin'])

    def test_missing_pdt_cannot_create_an_unverifiable_anchor(self):
        self.add(2.25, 4.5, 3.75, with_pdt=False)
        native = self.native()
        # Ordinary live playback may continue without timestamps; replay must
        # refuse the unavailable mapping rather than inventing an origin.
        self.fetch(native)
        self.assertIsNone(self.ts.replay_status()['native_origin'])
        with self.assertRaises(TimeshiftError):
            self.ts.replay_from_native(.5)

    def test_release_live_retires_only_live_url_and_keeps_event_readable(self):
        self.add(2.25, 4.5, 3.75)
        native, _ = self.pin()
        replay = self.ts.replay_from_native(.5)
        origin = self.ts.replay_status()['native_origin']
        self.ts.release_live()
        self.gone(native)
        self.assertIn('#EXT-X-PLAYLIST-TYPE:EVENT', self.fetch(replay['url'])[1])
        self.assertEqual(self.ts.replay_status()['native_origin'], origin)
        self.assertEqual(len(self.ts.media.playlists), 1)

    def test_release_replay_keeps_new_native_selection_and_its_origin(self):
        self.add(2.25, 4.5, 3.75)
        old_native, _ = self.pin()
        replay = self.ts.replay_from_native(.5)
        self.ts.release_live()
        self.add(1.5, 5.25)
        native, manifest = self.pin()
        origin = self.ts.replay_status()['native_origin']
        self.ts.release_replay()
        self.gone(replay['url'])
        self.gone(old_native)
        self.assertEqual(parse_manifest(self.fetch(native)[1])['names'], manifest['names'])
        self.assertEqual(self.ts.replay_status()['native_origin'], origin)
        self.assertIsNone(self.ts.replay_status()['replay_origin'])
        self.assertEqual(len(self.ts.media.playlists), 1)

    def test_repeated_native_selections_retire_old_capabilities_and_bound_callbacks(self):
        self.add(2.25, 4.5, 3.75)
        old_native, _ = self.pin()
        replay = self.ts.replay_from_native(.5)
        for duration in (1.5, 5.25, 2.5, 3.125):
            self.add(duration)
            self.ts.release_live()
            native = self.native()
            self.assertIsNone(self.ts.replay_status()['native_origin'])
            self.gone(old_native)
            self.assertEqual(parse_manifest(self.fetch(native)[1])['names'], [self.rows[-1]['name']])
            self.assertIn('#EXT-X-PLAYLIST-TYPE:EVENT', self.fetch(replay['url'])[1])
            self.assertLessEqual(len(self.ts.media.playlists), 2)
            old_native = native

    def test_inflight_retired_get_cannot_pin_the_next_native_selection(self):
        self.add(2.25, 4.5, 3.75)
        original = self.ts.native_manifest
        entered = threading.Event()
        proceed = threading.Event()
        outcomes = []

        def delayed(*args, **kwargs):
            entered.set()
            if not proceed.wait(3):
                raise AssertionError('Synthetic retired GET was not released.')
            return original(*args, **kwargs)

        self.ts.native_manifest = delayed
        retired = self.native()

        def fetch_retired():
            try:
                outcomes.append(self.fetch(retired)[0])
            except HTTPError as exc:
                outcomes.append(exc.code)
            except Exception as exc:
                outcomes.append(type(exc).__name__)

        worker = threading.Thread(target=fetch_retired, daemon=True)
        worker.start()
        try:
            self.assertTrue(entered.wait(2), 'The local HTTP callback did not start.')
            self.ts.release_live()
            self.ts.native_manifest = original
            self.add(1.5)
            current = self.native()
            self.assertIsNone(self.ts.replay_status()['native_origin'])
            proceed.set()
            worker.join(3)
            self.assertFalse(worker.is_alive())
            self.assertTrue(outcomes)
            self.assertIsNone(self.ts.replay_status()['native_origin'],
                              'A retired capability established the next native clock origin.')
            self.assertEqual(parse_manifest(self.fetch(current)[1])['names'], [self.rows[-1]['name']])
        finally:
            proceed.set()
            worker.join(3)
            self.ts.native_manifest = original

    def test_stop_retires_all_urls_clears_origins_and_removes_buffer(self):
        self.add(2.25, 4.5, 3.75)
        native, _ = self.pin()
        replay = self.ts.replay_from_native(.5)
        shared = self.ts.media.url()
        directory = self.ts.directory
        self.ts.stop()
        for url in (native, replay['url'], shared):
            self.gone(url)
        self.assertFalse(directory.exists())
        self.assertEqual(self.ts.media.playlists, {})
        self.assertIsNone(self.ts.replay_status()['native_origin'])
        self.assertIsNone(self.ts.replay_status()['replay_origin'])

    def test_native_mapping_rejects_nonfinite_positions_and_deltas(self):
        self.add(2.25, 4.5, 3.75)
        self.pin()
        for position, delta in ((float('nan'), 0), (float('inf'), 0), (-.01, 0),
                                (.5, float('nan')), (.5, float('-inf'))):
            with self.subTest(position=position, delta=delta), self.assertRaises(TimeshiftError):
                self.ts.replay_from_native(position, delta=delta)


if __name__ == '__main__':
    unittest.main()
