"""Cache-only catch-up availability agrees with provider playback validation."""
import datetime as dt
import json
import unittest
import test_provider_media_v20 as fixtures
from resources.lib import provider_media as candidate


class ProviderStatusTests(unittest.TestCase):
    def setUp(self):
        fixtures.ProviderMediaTests.setUp(self)
        self.media=candidate.ProviderMedia(self.store,self.media.client_factory,lambda:self.now)
    tearDown=fixtures.ProviderMediaTests.tearDown

    def agreement(self,channel,start,stop):
        calls=len(self.calls);status=self.media.catchup_status(channel,start,stop)
        self.assertEqual(len(self.calls),calls)
        if status['available']:
            self.assertIn('url',self.media.catchup(channel,start,stop))
        else:
            with self.assertRaises(candidate.ProviderMediaError) as error:self.media.catchup(channel,start,stop)
            self.assertEqual(status['message'],str(error.exception))
        self.assertNotIn('url',status);self.assertNotIn('secret/pass',json.dumps(status));self.assertNotIn('hello/user',json.dumps(status))
        self.assertEqual(len(self.calls),calls)
        return status

    def test_current_and_past_actions_use_cached_rules_without_urls_or_provider_calls(self):
        self.media.refresh_catchup()
        current=self.agreement('1',self.now-120,self.now+1000)
        self.assertEqual(current['action'],'Restart from beginning');self.assertIn('available so far',current['message'])
        past=self.agreement('1',self.now-7200,self.now-3600)
        self.assertEqual(past['action'],'Watch catch-up')
        calls=len(self.calls);summary=self.media.catchup_summary();self.assertEqual(len(self.calls),calls)
        self.assertEqual(summary['channels'],1);self.assertTrue(summary['available']);self.assertTrue(summary['clock_available'])

    def test_future_expired_malformed_and_unsupported_selections_match_playback_rejection(self):
        self.media.refresh_catchup()
        cases=[('1',self.now+1,self.now+100),('1',self.now-8*86400,self.now-8*86400+60),
               ('1',self.now-100,self.now-200),('1',float('nan'),self.now),
               ('1',self.now-86401,self.now),('2',self.now-100,self.now)]
        for channel,start,stop in cases:
            with self.subTest(channel=channel,start=start):self.assertFalse(self.agreement(channel,start,stop)['available'])

    def test_stale_availability_is_hidden_but_the_exact_freshness_boundary_is_usable(self):
        self.media.refresh_catchup();self.now+=86400
        self.assertTrue(self.agreement('1',self.now-120,self.now)['available']);self.assertTrue(self.media.catchup_summary()['available'])
        self.now+=1
        self.assertFalse(self.agreement('1',self.now-120,self.now)['available'])
        summary=self.media.catchup_summary();self.assertFalse(summary['available']);self.assertIn('expired',summary['message'])

    def test_missing_or_invalid_cached_clock_never_advertises_playback(self):
        self.responses['auth']={'server_info':{}};self.media.refresh_catchup()
        self.assertFalse(self.agreement('1',self.now-120,self.now)['available'])
        summary=self.media.catchup_summary();self.assertFalse(summary['clock_available']);self.assertFalse(summary['available'])
        with self.store.connect() as db:db.execute("UPDATE provider_clock SET zone='Invalid/PrivateZone',offset=NULL")
        self.assertFalse(self.agreement('1',self.now-120,self.now)['available'])
        self.assertNotIn('PrivateZone',json.dumps(self.media.catchup_summary()))

    def test_valid_provider_offset_is_shared_by_status_and_actual_archive_url(self):
        self.responses['auth']={'server_info':{'timezone':'Unknown/Zone','timestamp_now':self.now,
            'time_now':(dt.datetime.fromtimestamp(self.now,dt.timezone.utc)+dt.timedelta(hours=8)).strftime('%Y-%m-%d %H:%M:%S')}}
        self.media.refresh_catchup();self.assertTrue(self.agreement('1',self.now-120,self.now)['available'])
        wall=(dt.datetime.fromtimestamp(self.now-120,dt.timezone.utc)+dt.timedelta(hours=8)).strftime('%Y-%m-%d:%H-%M')
        self.assertIn('/'+wall+'/',self.media.catchup('1',self.now-120,self.now)['url'])

    def test_no_provider_and_no_advertised_channels_return_safe_summary(self):
        self.responses['get_live_streams']=[];self.media.refresh_catchup()
        self.assertFalse(self.media.catchup_summary()['available']);self.assertEqual(self.media.catchup_summary()['channels'],0)
        self.store.config_file.unlink()
        self.assertFalse(self.agreement('1',self.now-120,self.now)['available'])
        summary=self.media.catchup_summary();self.assertFalse(summary['available']);self.assertIn('Connect a provider',summary['message'])


if __name__=='__main__':unittest.main()
