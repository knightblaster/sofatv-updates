"""Production-shaped cached media fixtures; no codec process in render-only runs."""
from pathlib import Path
import json,sqlite3,sys,tempfile,unittest
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from tools.qa.media import cached_media,csv_parts
from tools.qa.fixtures import seed


def fake_segmenter(calls):
 def run(command,**kwargs):
  calls.append(command)
  arguments=command[command.index('ffmpeg')+1:]
  assert arguments[arguments.index('-c')+1]=='copy'
  assert arguments[arguments.index('-segment_time')+1]=='15'
  assert arguments[arguments.index('-reset_timestamps')+1]=='0'
  assert arguments[arguments.index('-segment_format')+1]=='mpegts'
  assert arguments[arguments.index('-output_ts_offset')+1]=='0.000000'
  directory=Path(command[command.index('-segment_list')+1]).parent
  (directory/'part-0000.ts').write_bytes(b'G'+bytes(187))
  (directory/'part-0001.ts').write_bytes(b'G'+bytes(187))
  (directory/'parts.csv').write_text('part-0000.ts,0.000000,15.200000\npart-0001.ts,15.200000,30.000000\n')
  return None
 return run


class SegmentedFixtureTests(unittest.TestCase):
 def test_csv_durations_are_authoritative_and_unsafe_metadata_is_rejected(self):
  with tempfile.TemporaryDirectory() as d:
   root=Path(d);(root/'part-0000.ts').write_bytes(b'G'+bytes(187));(root/'part-0001.ts').write_bytes(b'G'+bytes(187))
   path=root/'parts.csv';path.write_text('part-0000.ts,0,15.2\npart-0001.ts,15.2,30\n')
   parts=csv_parts(root,376);self.assertAlmostEqual(parts[0]['duration'],15.2);self.assertAlmostEqual(sum(p['duration'] for p in parts),30)
   for raw in ('../outside.ts,0,15\n','part-0000.ts,0,nan\n','part-0000.ts,15,0\n','part-0000.ts,0,120\n','part-0000.ts,0,15\npart-0001.ts,17,30\n'):
    with self.subTest(raw=raw):
     path.write_text(raw)
     with self.assertRaises(ValueError):csv_parts(root,376)
 def test_cache_builds_once_and_rebuilds_if_source_or_cached_part_changes(self):
  with tempfile.TemporaryDirectory() as d:
   root=Path(d);clip=root/'source.ts';clip.write_bytes(b'G'+bytes(187));calls=[]
   with patch('tools.qa.media.subprocess.run',side_effect=fake_segmenter(calls)):
    first=cached_media(clip,root/'work');second=cached_media(clip,root/'work')
    self.assertEqual(len(calls),1);self.assertFalse(first['cache_hit']);self.assertTrue(second['cache_hit'])
    self.assertEqual(first['shape_version'],2);self.assertTrue(first['directory'].name.endswith('-shape2'))
    self.assertEqual(len(first['parts']),2);self.assertAlmostEqual(first['duration'],30)
    (first['directory']/'part-0000.ts').write_bytes(b'X'+bytes(187))
    repaired=cached_media(clip,root/'work');self.assertEqual(len(calls),2);self.assertFalse(repaired['cache_hit'])
    clip.write_bytes(b'G'+bytes(375));changed=cached_media(clip,root/'work')
    self.assertEqual(len(calls),3);self.assertNotEqual(first['source_sha256'],changed['source_sha256'])
 def test_seed_reuses_parts_for_every_recording_and_removes_stale_old_parts(self):
  with tempfile.TemporaryDirectory() as d:
   root=Path(d);profile=root/'profile';profile.mkdir();(profile/'.sofatv-qa-profile').touch()
   clip=root/'source.ts';clip.write_bytes(b'G'+bytes(187));calls=[]
   with patch('tools.qa.media.subprocess.run',side_effect=fake_segmenter(calls)):
    first=seed(profile,root,channels=8,recordings=6,media=clip,at=1800000000)
    self.assertEqual(first['recording_media']['parts'],2);self.assertEqual(first['recording_media']['duration'],30)
    directory=root/'recording-drive'/('SofaTV-'+first['recording_ids'][0]);(directory/'part-9999.ts').write_bytes(b'old')
    second=seed(profile,root,channels=8,recordings=6,media=clip,at=1800000000)
    self.assertEqual(len(calls),1);self.assertTrue(second['recording_media']['cache_hit']);self.assertFalse((directory/'part-9999.ts').exists())
    for ident in second['recording_ids'][:4]:
     folder=root/'recording-drive'/('SofaTV-'+ident);parts=json.loads((folder/'parts.json').read_text())['parts']
     self.assertEqual([p['filename'] for p in parts],['part-0000.ts','part-0001.ts'])
     self.assertAlmostEqual(sum(p['duration'] for p in parts),30);self.assertTrue(all(p['closed'] and not p['estimated'] for p in parts))
    with sqlite3.connect(profile/'catalog.sqlite') as db:
     self.assertEqual(db.execute("SELECT MIN(bytes) FROM recordings WHERE state='complete'").fetchone()[0],376)
     self.assertEqual(db.execute('SELECT MAX(total) FROM recording_library').fetchone()[0],30)
 def test_render_only_fixture_never_spawns_or_probes_media(self):
  with tempfile.TemporaryDirectory() as d:
   root=Path(d);profile=root/'profile';profile.mkdir();(profile/'.sofatv-qa-profile').touch()
   with patch('tools.qa.media.subprocess.run',side_effect=AssertionError('must not spawn')), patch('tools.qa.fixtures.probe_transport_duration',side_effect=AssertionError('must not probe')):
    result=seed(profile,root,channels=8,recordings=8,at=1800000000)
   self.assertFalse(result['media_playback_available']);self.assertIsNone(result['recording_media'])
   self.assertFalse((root/'media-cache').exists())


if __name__=='__main__':unittest.main()
