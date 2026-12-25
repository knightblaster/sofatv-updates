"""Stable HLS target duration through native selection and saved replay."""
import unittest
import test_native_live_v20 as fixtures

class FixedTargetTests(unittest.TestCase):
    setUp=fixtures.NativeLiveAnchorTests.setUp
    tearDown=fixtures.NativeLiveAnchorTests.tearDown
    add=fixtures.NativeLiveAnchorTests.add
    write_capture=fixtures.NativeLiveAnchorTests.write_capture
    fetch=fixtures.NativeLiveAnchorTests.fetch
    native=fixtures.NativeLiveAnchorTests.native
    pin=fixtures.NativeLiveAnchorTests.pin
    def target(self,body):
        return int(next(line for line in body.splitlines() if line.startswith('#EXT-X-TARGETDURATION:')).split(':',1)[1])
    def longer(self):
        self.add(12)
        p=self.ts.directory/'capture.m3u8';p.write_text(p.read_text().replace('#EXT-X-TARGETDURATION:9','#EXT-X-TARGETDURATION:12'))
    def test_native_target_does_not_shrink_when_the_longest_segment_is_pruned(self):
        self.add(9);url,first=self.pin();self.add(3,3,3)
        (self.ts.directory/self.rows[0]['name']).unlink()
        body=self.fetch(url)[1];self.assertEqual(self.target(body),9)
        self.assertFalse(self.ts.replay_status()['refresh_live'])
    def test_larger_live_gop_keeps_old_capability_valid_until_explicit_retirement(self):
        self.add(3,3);url,first=self.pin();before=self.fetch(url)[1];producer=self.ts.process
        self.longer();after=self.fetch(url)[1]
        self.assertEqual(after,before);self.assertEqual(self.target(after),9)
        self.assertTrue(self.ts.replay_status()['refresh_live']);self.assertIs(self.ts.process,producer)
        self.assertIn(self.rows[-1]['name'],self.fetch(self.ts.media.url())[1])
        self.ts.release_live();new=self.ts.native_live();body=self.fetch(new)[1]
        self.assertNotEqual(new,url);self.assertEqual(self.target(body),12)
        self.assertIn(self.rows[-1]['name'],body);self.assertFalse(self.ts.replay_status()['refresh_live'])
    def test_saved_native_event_ends_capture_without_changing_target_or_saved_origin(self):
        self.add(3,3,3);url,first=self.pin();self.add(3,3);before=self.fetch(url)[1]
        self.ts.pause_native(4);origin=self.ts.replay_status()['replay_origin'];self.longer()
        body=self.fetch(url)[1];self.assertEqual(self.target(body),9);self.assertIn('#EXT-X-ENDLIST',body)
        self.assertNotIn(self.rows[-1]['name'],body);self.assertTrue(self.ts.replay_pressure)
        self.assertEqual(self.ts.replay_status()['replay_origin'],origin);self.assertIn('timing changed',self.ts.replay_message)
        self.ts.tick();self.assertIsNotNone(self.ts.process.poll());self.assertTrue(self.ts.replay_active)
        self.assertIn('#EXT-X-ENDLIST',self.fetch(url)[1])
    def test_full_history_event_does_not_change_target_for_a_later_long_gop(self):
        self.add(3,3,3);event=self.ts.replay(delta_from_live=-6);self.longer()
        body=self.fetch(event['url'])[1];self.assertEqual(self.target(body),9)
        self.assertIn('#EXT-X-ENDLIST',body);self.assertNotIn(self.rows[-1]['name'],body)
    def test_head_probe_does_not_fix_a_target_before_native_selection_begins(self):
        self.add(3);url=self.ts.native_live();self.fetch(url,method='HEAD')
        self.assertEqual(self.ts._native_target,0);self.longer();body=self.fetch(url)[1]
        self.assertEqual(self.target(body),12)
    def test_native_body_and_timing_request_are_released_on_stop(self):
        self.add(3);url,first=self.pin();self.longer();self.fetch(url)
        self.assertTrue(self.ts._native_body);self.assertTrue(self.ts._native_refresh)
        self.ts.stop();self.assertEqual(self.ts._native_body,'');self.assertFalse(self.ts._native_refresh)
        self.assertEqual(self.ts._native_target,0);self.assertEqual(self.ts._producer_target,0)


if __name__=='__main__':unittest.main()
