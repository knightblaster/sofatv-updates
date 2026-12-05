"""Reconnect timing uses closed media, without double-counting its offset."""
from pathlib import Path
import json,sys,tempfile,unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'addons/script.sofatv'))
from resources.lib.recording import Capture,RecordingError,probe_transport_duration


def pcr_packet(seconds):
    base=int(seconds*90000)%(1<<33);packet=bytearray(188)
    packet[0]=0x47;packet[1]=1;packet[3]=0x20;packet[4]=183;packet[5]=0x10
    packet[6]=(base>>25)&255;packet[7]=(base>>17)&255;packet[8]=(base>>9)&255
    packet[9]=(base>>1)&255;packet[10]=((base&1)<<7)|126
    return bytes(packet)


class HlsPartTimingTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.capture=Capture(None,{},{});
    def tearDown(self):self.temp.cleanup()
    def part(self,number,seconds=None):
        file=self.root/('part-%04d.ts'%number)
        file.write_bytes(pcr_packet(200)+pcr_packet(200+seconds) if seconds else b'G'+bytes(187))
        return file
    def save(self,entries):self.capture.write_parts(self.root,entries)
    def entries(self):return json.loads((self.root/'parts.json').read_text())['parts']
    def test_reconnect_first_csv_row_is_normalized_and_previous_closed_parts_survive(self):
        previous=[{'filename':self.part(i).name,'duration':60.0,'closed':True,'estimated':False} for i in (1,2)]
        self.save(previous)
        for i in (3,4,5):self.part(i)
        (self.root/'segments.csv').write_text('part-0003.ts,0,135\npart-0004.ts,135,150\npart-0005.ts,150,164.8\n')
        self.capture.hls_parts(self.root,offset=120)
        rows=self.entries();self.assertEqual(rows[:2],previous)
        self.assertEqual([p['duration'] for p in rows[2:4]],[15,15]);self.assertAlmostEqual(rows[4]['duration'],14.8)
        self.assertAlmostEqual(sum(p['duration'] for p in rows),164.8)
        self.capture.hls_parts(self.root,offset=120);self.assertEqual(self.entries(),rows)
    def test_nonfinite_negative_and_missing_csv_parts_do_not_replace_saved_timing(self):
        previous=[{'filename':self.part(1).name,'duration':120,'closed':True,'estimated':False}];self.save(previous)
        for i in (2,3,4,5):self.part(i)
        (self.root/'segments.csv').write_text('part-0002.ts,0,nan\npart-0003.ts,0,inf\npart-0004.ts,140,130\npart-0099.ts,0,135\npart-0005.ts,0,135\n')
        self.capture.hls_parts(self.root,offset=120)
        self.assertEqual(self.entries(),previous+[{'filename':'part-0005.ts','duration':15,'closed':True,'estimated':False}])
        before=(self.root/'parts.json').read_bytes()
        (self.root/'segments.csv').write_text('not,a,valid,float,row\n')
        self.capture.hls_parts(self.root,offset=120);self.assertEqual((self.root/'parts.json').read_bytes(),before)
    def test_invalid_reconnect_offset_never_changes_metadata(self):
        self.save([]);before=(self.root/'parts.json').read_bytes()
        for value in (-1,float('nan'),float('inf')):
            with self.subTest(offset=value),self.assertRaises(RecordingError):self.capture.hls_parts(self.root,offset=value)
        self.assertEqual((self.root/'parts.json').read_bytes(),before)
    def test_reconnect_offset_uses_closed_metadata_and_real_bounded_pcr_fallback(self):
        self.part(1);self.part(2,2.5);self.part(3,3);self.part(4,4.1);self.part(5,5.25)
        self.save([{'filename':'part-0001.ts','duration':120,'closed':True},
                   {'filename':'part-0002.ts','duration':float('nan'),'closed':True},
                   {'filename':'part-0004.ts','duration':999,'closed':False},
                   {'filename':'part-0005.ts','duration':999,'closed':True,'estimated':True}])
        with patch('resources.lib.recording.probe_transport_duration',wraps=probe_transport_duration) as probe:
            self.assertAlmostEqual(self.capture.hls_offset(self.root),134.85,places=4)
        self.assertEqual([call.args[0].name for call in probe.call_args_list],['part-0002.ts','part-0003.ts','part-0004.ts','part-0005.ts'])
    def test_unverifiable_saved_part_is_preserved_and_blocks_timestamp_guessing(self):
        file=self.part(1);before=file.read_bytes();self.save([])
        with self.assertRaisesRegex(RecordingError,'saved video was kept'):self.capture.hls_offset(self.root)
        self.assertEqual(file.read_bytes(),before);self.assertEqual(self.entries(),[])


if __name__=='__main__':unittest.main()
