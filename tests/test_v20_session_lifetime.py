"""Persistent paired TVs renew without weakening phone expiry or unpairing."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'addons/script.sofatv'))
from resources.lib.core import Store
from resources.lib.companion import Sessions,Companion,SESSION_SECONDS
from resources.lib.pairing import PairingGate


class SessionLifetimeTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.store=Store(Path(self.temp.name));self.now=[1000]
        self.sessions=Sessions(self.store,lambda:self.now[0])
    def tearDown(self):self.temp.cleanup()
    def test_active_box_renews_while_phone_still_expires(self):
        box,_=self.sessions.issue('default','box','a'*32);phone,_=self.sessions.issue('default')
        self.now[0]+=SESSION_SECONDS*3//4
        self.assertGreater(self.sessions.get(box)['expires'],1000+SESSION_SECONDS)
        self.now[0]=1000+SESSION_SECONDS+1
        self.assertIsNotNone(self.sessions.get(box));self.assertIsNone(self.sessions.get(phone))
    def test_phone_pairing_limit_never_evicts_a_paired_box(self):
        box,_=self.sessions.issue('default','box','a'*32)
        for n in range(30):self.now[0]+=1;self.sessions.issue('default')
        self.assertIsNotNone(self.sessions.get(box))
        self.assertEqual(len(self.sessions.list()),24)
    def test_unpair_revokes_box_token_and_unregistered_session_has_no_peer_access(self):
        companion=Companion(self.store,PairingGate(),clock=lambda:self.now[0]);peer='a'*32
        token,_=companion.sessions.issue('default','box',peer)
        headers={'Authorization':'Bearer '+token}
        self.assertEqual(companion.dispatch('GET','/api/companion/household/state',headers,client='qa')[0],401)
        companion.household.add_peer(peer,'http://192.168.1.2:8765','x'*48)
        self.assertEqual(companion.dispatch('GET','/api/companion/household/state',headers,client='qa')[0],200)
        companion.household.remove_peer(peer)
        self.assertIsNone(companion.sessions.get(token))
        self.assertEqual(companion.dispatch('GET','/api/companion/household/state',headers,client='qa')[0],401)


if __name__=='__main__':unittest.main()
