import sys,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'addons/script.sofatv'))
from resources.lib.status_view import clean_status,recovery_cards

class RecoveryStatusTests(unittest.TestCase):
 def cards(self,capacity=None,network=False,cloud_connected=False,cloud_enabled=False,meta=None):
  return recovery_cards(meta or {},capacity or {'available':False,'message':'Reconnect the selected recording drive.'},1,network,cloud_connected,cloud_enabled)
 def test_missing_drive_is_recovery_information_not_delete_or_format(self):
  labels,details=self.cards();self.assertEqual(labels[0],'Back to SofaTV')
  self.assertIn('Reconnect',details[3]);self.assertIn('not formatted or deleted',details[3])
 def test_full_drive_and_pending_estimate_are_distinct(self):
  base={'available':True,'free_bytes':400000000,'estimated_hours':0,'usable_bytes':0,'enough_for_pending':False,'bitrate_mbps':10}
  _,details=self.cards(capacity=base);self.assertIn('nearly full',details[3])
  base.update(usable_bytes=100,enough_for_pending=False)
  _,details=self.cards(capacity=base);self.assertIn('Pending recordings',details[3])
 def test_local_address_is_not_claimed_to_be_working_internet(self):
  _,details=self.cards(network=True);self.assertIn('not an Internet',details[2])
  self.assertIn('1 provider connection.',details[2])
 def test_paused_cloud_is_not_presented_as_missing_or_verified(self):
  _,details=self.cards(cloud_connected=True,cloud_enabled=False)
  self.assertIn('linked',details[4]);self.assertIn('paused',details[4]);self.assertIn('Local video is kept',details[4])
 def test_cached_errors_do_not_expose_actual_secrets_urls_or_lan_addresses(self):
  secrets=('my-provider.example','my-login','my-password','abcd1234cloudtoken')
  text='Cannot read https://my-provider.example/live/my-login/my-password/1.ts token=abcd1234cloudtoken at 192.168.1.22:8765'
  value=clean_status(text,secrets)
  for private in secrets+('192.168.1.22','https://'):self.assertNotIn(private,value)
  self.assertLessEqual(len(value),600)
 def test_all_recovery_actions_have_a_human_explanation(self):
  labels,details=self.cards(meta={'guide_status':'No matching guide information was supplied.'})
  self.assertEqual(len(labels),len(details));self.assertEqual(len(labels),9)
  self.assertTrue(all(details));self.assertIn('No matching guide',details[1])

if __name__=='__main__':unittest.main()
