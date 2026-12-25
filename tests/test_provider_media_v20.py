import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'addons/script.sofatv'))
from resources.lib.core import Store, ProviderError
from resources.lib.provider_media import ProviderMedia, ProviderMediaError, MAX_RESPONSE


class ProviderMediaTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name))
        self.config = {'server': 'https://provider.example', 'username': 'hello/user', 'password': 'secret/pass'}
        self.store.save_config(self.config)
        self.now = 1700000000
        self.calls = []
        self.responses = {
            'get_vod_categories': [{'category_id': 8, 'category_name': 'Films'}],
            'get_series_categories': [{'category_id': 9, 'category_name': 'Series'}],
            'get_vod_streams': [{'stream_id': n, 'name': 'Film %03d' % n, 'category_id': 8, 'container_extension': 'mp4'} for n in range(1, 252)],
            'get_series': [{'series_id': 1, 'name': 'Series 1', 'category_id': 9}],
            'get_series_info': {'episodes': {'1': [{'id': 18, 'title': 'Episode 2', 'episode_num': 2, 'container_extension': 'mkv', 'info': {'duration': '00:43:10'}},
                                                  {'id': 17, 'title': 'Episode 1', 'episode_num': 1, 'container_extension': 'mp4'}]}},
            'get_live_streams': [{'stream_id': 1, 'tv_archive': 1, 'tv_archive_duration': 7},
                                 {'stream_id': 2, 'tv_archive': 0, 'tv_archive_duration': 30}],
            'auth': {'server_info': {'timezone': 'UTC', 'timestamp_now': self.now,
                                   'time_now': dt.datetime.fromtimestamp(self.now, dt.timezone.utc).strftime('%Y-%m-%d %H:%M:%S')}}}
        outer = self
        class Client:
            def __init__(self, config):
                pass
            def fetch(self, limit, **params):
                outer.calls.append((params, limit))
                response = outer.responses[params.get('action', 'auth')]
                if isinstance(response, Exception):
                    raise response
                data = json.dumps(response).encode()
                if len(data) > limit:
                    raise ProviderError('URL containing secret/pass')
                return data
        self.media = ProviderMedia(self.store, Client, lambda: self.now)

    def tearDown(self):
        self.temp.cleanup()

    def test_paged_cache_search_never_fetches_network_and_pages_have_stable_order(self):
        self.assertFalse(self.media.cached_page('vod')['available'])
        self.media.refresh('vod')
        self.assertEqual(len(self.calls), 2)
        first = self.media.cached_page('vod', limit=100)
        second = self.media.cached_page('vod', offset=100, limit=100)
        self.assertEqual(first['total'], 251)
        self.assertEqual(first['items'][-1]['id'], '100')
        self.assertEqual(second['items'][0]['id'], '101')
        self.assertEqual(self.media.cached_page('vod', search='Film 25')['total'], 2)
        self.assertEqual(self.media.cached_search('Film 251')['items'][0]['media_id'], 'vod:251')
        self.assertEqual(self.media.categories('vod'), [{'id': '8', 'name': 'Films'}])
        self.assertEqual(self.media.cached_page('vod', search='%')['total'], 0)
        self.assertEqual(len(self.calls), 2)
        self.assertTrue(all(limit == MAX_RESPONSE for _, limit in self.calls))
        self.assertLessEqual(len(self.media.page('vod', limit=999999)['items']), 200)

    def test_episodes_sorted_by_number_and_urls_derived_only_from_safe_cached_fields(self):
        self.media.refresh('series')
        result = self.media.refresh_series('1')
        self.assertEqual([row['id'] for row in result['items']], ['17', '18'])
        self.assertEqual(result['items'][1]['duration'], 2590)
        self.assertEqual(result['items'][0]['category'], '9')
        selected = self.media.playback('episode', '18')
        self.assertEqual(selected['url'], 'https://provider.example/series/hello%2Fuser/secret%2Fpass/18.mkv')
        self.assertEqual(selected['media_id'], 'episode:18')
        self.assertEqual(selected['mime_type'], 'video/x-matroska')
        with self.assertRaises(ProviderMediaError):
            self.media.playback('series', '1')

    def test_invalid_ids_extensions_and_provider_urls_never_enter_cache_or_playback(self):
        self.responses['get_vod_streams'] = [
            {'stream_id': '../passwd', 'name': 'Bad'},
            {'stream_id': 5, 'name': 'Bad extension', 'container_extension': '../secret'},
            {'stream_id': 6, 'name': '[B]Film[/B]', 'container_extension': 'mp4',
             'direct_source': 'file:///etc/passwd', 'plot': 'https://provider.example/live/hello/user/secret/pass/1.ts'}]
        self.media.refresh('vod')
        rows = self.media.cached_page('vod')['items']
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['title'], '(B)Film(/B)')
        self.assertNotIn('secret', json.dumps(rows))
        self.assertNotIn('file:', self.media.playback('vod', '6')['url'])
        with self.assertRaises(ProviderMediaError):
            self.media.playback('vod', '../passwd')
        with self.store.connect() as db:
            stored = '\n'.join(str(tuple(r)) for r in db.execute('SELECT * FROM provider_items'))
        self.assertNotIn('hello/user', stored)
        self.assertNotIn('secret/pass', stored)

    def test_account_change_hides_old_titles_and_refresh_prunes_previous_account(self):
        self.media.refresh('vod')
        self.store.save_config(dict(self.config, username='another-user'))
        self.assertEqual(self.media.cached_page('vod')['items'], [])
        with self.assertRaises(ProviderMediaError):
            self.media.playback('vod', '1')
        self.responses['get_vod_streams'] = [{'stream_id': 999, 'name': 'New account'}]
        self.media.refresh('vod')
        self.assertEqual(self.media.cached_page('vod')['items'][0]['id'], '999')
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM provider_items').fetchone()[0], 1)

    def test_provider_errors_redacted_and_failed_refresh_retains_previous_catalogue(self):
        self.media.refresh('vod')
        self.responses['get_vod_streams'] = RuntimeError('https://provider.example/?password=secret/pass')
        with self.assertRaises(ProviderMediaError) as error:
            self.media.refresh('vod')
        self.assertNotIn('secret', str(error.exception))
        self.assertEqual(self.media.cached_page('vod')['total'], 251)

    def test_byte_and_row_limits_precede_catalogue_insertion(self):
        self.responses['get_vod_streams'] = [{'stream_id': 3, 'name': 'x' * 1024}]
        with patch('resources.lib.provider_media.MAX_RESPONSE', 512):
            with self.assertRaises(ProviderMediaError):
                self.media.refresh('vod')
        self.assertEqual(self.media.cached_page('vod')['total'], 0)
        self.responses['get_vod_streams'] = [{'stream_id': n} for n in range(1, 5)]
        with patch('resources.lib.provider_media.MAX_ITEMS', 3):
            with self.assertRaises(ProviderMediaError):
                self.media.refresh('vod')
        self.assertEqual(self.media.cached_page('vod')['total'], 0)
        self.assertTrue(self.media.categories('vod'))

    def test_category_refresh_handles_providers_that_omit_category_id(self):
        self.responses['get_vod_streams'] = [{'stream_id': 1, 'name': 'Film'}]
        result = self.media.refresh('vod', category='8')
        self.assertEqual(result['items'][0]['category'], '8')
        self.assertEqual(self.calls[-1][0]['category_id'], '8')

    def test_explicit_provider_age_and_adult_labels_are_preserved_without_using_imdb_score(self):
        self.responses['get_vod_streams'] = [{'stream_id': 1, 'is_adult': 1}, {'stream_id': 2, 'age_rating': '12'}, {'stream_id': 3, 'rating': '8.5'}]
        self.media.refresh('vod')
        with self.store.connect() as db:
            rows={row['id']:dict(row) for row in db.execute('SELECT * FROM content_labels')}
        self.assertEqual(rows['vod:1']['adult'],1);self.assertEqual(rows['vod:2']['rating'],12)
        self.assertNotIn('vod:3',rows)
        self.responses['get_vod_streams'] = [{'stream_id': 1}, {'stream_id': 2, 'age_rating': '6'}]
        self.media.refresh('vod')
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT adult FROM content_labels WHERE id='vod:1'").fetchone()[0],1)
            self.assertEqual(db.execute("SELECT rating FROM content_labels WHERE id='vod:2'").fetchone()[0],12)

    def test_episode_disk_cache_is_bounded_across_series(self):
        self.responses['get_vod_streams'] = [{'stream_id': n} for n in (1, 2, 3)]
        self.media.refresh('vod')
        with patch('resources.lib.provider_media.MAX_CACHED_ITEMS', 4):
            self.media.refresh_series('1')
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM provider_items').fetchone()[0], 4)

    def test_catchup_requires_advertised_capability_window_and_server_clock(self):
        self.assertIsNone(self.media.catchup_available('1'))
        self.assertTrue(self.media.refresh_catchup()['available'])
        self.assertEqual(self.media.catchup_available('1')['days'], 7)
        self.assertIsNone(self.media.catchup_available('2'))
        descriptor = self.media.catchup('1', self.now-120, self.now+1000)
        self.assertIn('/timeshift/hello%2Fuser/secret%2Fpass/2/', descriptor['url'])
        self.assertTrue(descriptor['url'].endswith('/1.ts'))
        for channel, start, stop in [('2', self.now-100, self.now), ('1', self.now-8*86400, self.now-8*86400+100),
                                     ('1', self.now+100, self.now+200), ('1', float('nan'), self.now)]:
            with self.subTest(channel=channel, start=start), self.assertRaises(ProviderMediaError):
                self.media.catchup(channel, start, stop)
        self.responses['auth'] = {'server_info': {}}
        self.media.refresh_catchup()
        with self.assertRaisesRegex(ProviderMediaError, 'clock'):
            self.media.catchup('1', self.now-120, self.now)

    def test_stale_capability_and_unknown_provider_clock_fail_without_guessing(self):
        self.media.refresh_catchup()
        self.now += 86401
        with self.assertRaisesRegex(ProviderMediaError, 'Refresh provider availability'):
            self.media.catchup('1', self.now-120, self.now)


if __name__ == '__main__':
    unittest.main()
