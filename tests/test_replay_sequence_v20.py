"""HLS capture sequence compatibility with the pinned native adaptive reader.

All media is silent synthetic video. No server, player or audio device opens.
The small cursor model below follows inputstream.adaptive 21.5.22's
HLSTree::PrepareSegments: sequence zero means an unset cursor on refresh.
"""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'addons/script.sofatv'))
from resources.lib.core import Store
from resources.lib.recording import Timers
from resources.lib.timeshift import Timeshift


def segments(body):
    first = int(next(line.split(':', 1)[1] for line in body.splitlines()
                     if line.startswith('#EXT-X-MEDIA-SEQUENCE:')))
    names = [line for line in body.splitlines() if line.endswith('.ts')]
    return first, names


def reader_next_after_refresh(previous, body):
    """Third-party compatibility model, independent of SofaTV's implementation."""
    first, names = segments(body)
    cursor = None if previous == 0 or previous < first else previous - first
    following = 0 if cursor is None else cursor + 1
    return first + following if following < len(names) else None


def prefix(body, count):
    result = []
    for line in body.splitlines():
        if line == '#EXT-X-ENDLIST':
            continue
        result.append(line)
        if line.endswith('.ts'):
            count -= 1
            if count == 0:
                break
    return '\n'.join(result) + '\n'


class CaptureSequenceTests(unittest.TestCase):
    def test_zero_sequence_restarts_the_first_part_in_pinned_reader(self):
        body = '#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:0\npart-00000000.ts\npart-00000001.ts\n'
        self.assertEqual(reader_next_after_refresh(0, body), 0)
        positive = body.replace('SEQUENCE:0', 'SEQUENCE:1').replace('00000001', '00000002').replace('00000000', '00000001')
        self.assertEqual(reader_next_after_refresh(1, positive), 2)

    @unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg required')
    def test_actual_capture_advances_without_repeating_first_part_on_refresh(self):
        with tempfile.TemporaryDirectory(prefix='sofatv-sequence-') as directory:
            root = Path(directory)
            clip = root / 'silent-video.ts'
            subprocess.run([
                'ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error',
                '-f', 'lavfi', '-i', 'testsrc2=size=160x90:rate=12', '-t', '10',
                '-c:v', 'mpeg2video', '-threads', '1', '-g', '12', '-an',
                '-f', 'mpegts', str(clip)], check=True, timeout=20,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            store = Store(root / 'profile')
            timers = Timers(store)
            drive = root / 'drive'
            drive.mkdir()
            timers.set_folder(drive)
            media = Mock()
            media.url.return_value = 'fixture://capture'
            media.live.return_value = 'fixture://native'
            with patch('resources.lib.timeshift.MediaServer', return_value=media):
                ts = Timeshift(timers, lambda: {'timeshift_minutes': 5,
                                               'timeshift_megabytes': 128},
                               ffmpeg=shutil.which('ffmpeg'))
            real_popen = subprocess.Popen
            launches = []

            def capture_file(command, **kwargs):
                # Use the exact production output options, replacing only the
                # provider input with a finite local synthetic video file.
                command = list(command)
                command[command.index('-i') + 1] = str(clip)
                launches.append(command)
                return real_popen(command, **kwargs)

            try:
                with patch('resources.lib.timeshift.subprocess.Popen', capture_file):
                    ts.start({'server': 'http://synthetic.invalid',
                              'username': 'qa', 'password': 'qa'}, '1')
                self.assertEqual(ts.process.wait(timeout=20), 0)
                self.assertEqual(len(launches), 1)
                playlist = ts.directory / 'capture.m3u8'
                produced = playlist.read_text()
                first, names = segments(produced)
                self.assertGreater(first, 0)
                self.assertGreaterEqual(len(names), 3)
                self.assertEqual(names[0], 'part-%08d.ts' % first)
                playlist.write_text(prefix(produced, 1))
                native_url = ts.native_live()
                initial = ts.native_manifest()
                self.assertEqual(segments(initial), (first, names[:1]))
                origin = ts._native_origin
                playlist.write_text(prefix(produced, 2))
                refreshed = ts.native_manifest()
                self.assertEqual(segments(refreshed), (first, names[:2]))
                self.assertEqual(reader_next_after_refresh(first, refreshed), first + 1)
                self.assertEqual(ts._native_origin, origin)
                self.assertEqual(ts.native_live(), native_url)
                paused = ts.pause_native(1)
                self.assertEqual(paused['url'], native_url)
                playlist.write_text(prefix(produced, 3))
                event = ts.native_manifest()
                self.assertIn('#EXT-X-PLAYLIST-TYPE:EVENT', event)
                self.assertEqual(segments(event), (first, names[:3]))
                self.assertEqual(ts.replay_status()['replay_origin'], origin)
                self.assertEqual(len(launches), 1)
            finally:
                ts.close()


if __name__ == '__main__':
    unittest.main()
