"""Local preferences, access migrations and recording intent."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from accounts import Accounts, Sessions, MONITOR_GRANTS, AccountError, access_rules
from app import State, InputError, makecam


class Preferences(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)

    def test_account_preferences_merge_and_reopen(self):
        a=Accounts(self.root,'local test key')
        a.save_preferences('admin',dict(skip=5,grids={'one':'left'}))
        a.save_preferences('admin',dict(skip=30,range=300,grids={'one':'equal','two':'right'}),seed=True)
        a.save_preferences('admin',dict(markerTypes=[]))
        a.save_preferences('admin',dict(grids={'two':'left'}))
        b=Accounts(self.root,'local test key')
        self.assertEqual(b.preferences['admin'],dict(skip=5,range=300,grids={'one':'left','two':'left'},markerTypes=[]))
        self.assertFalse(b.prefs_path.stat().st_mode&0o077)
        self.assertNotIn('preferences',b.listing()[0])

    def test_home_order_is_scoped_to_visible_current_cameras(self):
        from app import viewing_preferences
        def validate(ids,strict=True):
            return viewing_preferences({'homeOrder':ids},[],{'a','b'},False,strict,removed={'old'})
        self.assertEqual(validate(['b','a']),{'homeOrder':['b','a']})
        self.assertEqual(validate([]),{'homeOrder':[]})
        self.assertEqual(validate(['b','old','hidden'],False),{'homeOrder':['b']})
        for ids in (['a'],['a','a'],['a','hidden'],['a','old'],False):
            with self.assertRaises(InputError): validate(ids)
        self.assertEqual(viewing_preferences({'playbackOrder':['old']},[],{'a'},True,True,removed={'old'}),
                         {'playbackOrder':['old']})

    def test_filter_preferences(self):
        from app import viewing_preferences
        data=dict(featured={'one':'a','two':'b'},playbackOrder=['a','b'],galleryOrder=['one','two'],skip=5)
        groups=[dict(id='one',cameras=['a'])]
        self.assertEqual(viewing_preferences(data,groups,{'a'},False),dict(featured={'one':'a'},galleryOrder=['one']))
        corners=dict(overlayCorner='bottom-right',nameCorner='top-left',timeCorner='top-right')
        self.assertEqual(viewing_preferences(corners,groups,{'a'},False,True),corners)
        for patch in [dict(nameCorner='center'),dict(timeCorner=False),data,dict(featured={'one':'b'}),dict(range=False),dict(markerTypes=['unknown']),
                      dict(playbackOrder=['b']),dict(transport='hls'),dict(galleryOrder=['one','one'])]:
            with self.assertRaises(InputError):viewing_preferences(patch,groups,{'a'},True,True)

    def test_sliding_kiosk_session(self):
        accounts = Accounts(self.root, 'local test key')
        sessions = Sessions(accounts)
        with patch('accounts.time.monotonic') as now:
            now.return_value = 0
            token = sessions.create('peer', 'admin', 'local test key')
            for hour in range(1, 24*8):
                now.return_value = hour * 3600
                self.assertTrue(sessions.lookup('peer', token))
            self.assertIsNone(sessions.lookup('other', token))
            self.assertIsNone(Sessions(accounts).lookup('peer', token))
            now.return_value += 12*3600
            self.assertIsNone(sessions.lookup('peer', token))

    def test_monitor_grants(self):
        file = self.root/'users.json'
        file.write_text(json.dumps({'desk':['viewer', 'a'*64, dict(permissions=['monitors'], cameras=None)]}))
        file.chmod(0o600)
        rules = Accounts(self.root, 'fixture').lookup('desk')[2]
        self.assertCountEqual(rules['permissions'], MONITOR_GRANTS)
        for grant in MONITOR_GRANTS:
            self.assertEqual(access_rules('viewer', [grant])['permissions'], [grant])
            with self.assertRaises(AccountError):
                access_rules('viewer', [grant], ['a'*16])
        with self.assertRaises(AccountError):
            access_rules('viewer', ['monitors'])

    def test_profile(self):
        accounts = Accounts(self.root, 'fixture')
        accounts.set_icon('admin', 'paw', 'rose')
        accounts = Accounts(self.root, 'fixture')
        self.assertEqual(accounts.profiles, {'admin':dict(icon='paw', color='rose')})
        with self.assertRaises(AccountError):
            accounts.set_icon('admin', 'invalid', 'rose')
        accounts.set_icon('admin', 'initial', 'blue')
        self.assertFalse(Accounts(self.root, 'fixture').profiles)

    def test_invalid_avatar_preserves_profile(self):
        accounts = Accounts(self.root,'fixture')
        accounts.set_icon('admin','heart','rose')
        for invalid in [None,{},'not a photo','A'*15004,'/9j/2Q==']:
            with self.assertRaises(AccountError):
                accounts.set_icon('admin','photo','blue',invalid)
        self.assertEqual(accounts.avatar('admin')['icon'],'heart')
        with self.assertRaises(FileNotFoundError):
            accounts.avatar_image('admin')

    def test_stream_shape_and_manual_stop(self):
        state = State(self.root,False,60)
        self.addCleanup(state.lease.close)
        self.addCleanup(state.media.close)
        c = makecam(dict(name='Generic', main='rtsp://192.168.1.5/main'),{})
        self.assertEqual(c['sub_aspect'], 'auto')
        c = makecam(dict(sub_aspect='16:9'),c)
        self.assertEqual(c['main_aspect'], 'auto')
        with self.assertRaises(InputError):
            makecam(dict(main_aspect='0:0'), c)
        state.enabled = state.configured = True
        state.cams = [dict(c,record=False)]
        plan = dict(zone='UTC', windows=[dict(days=[1], start='15:00', end='16:30')])
        state.storage(dict(action='schedule',id=c['id'],schedule=plan,confirm=True))
        self.assertTrue(state.cams[0]['record'])
        state.storage(dict(action='record',id=c['id'],enabled=False))
        changed = makecam(dict(name='Renamed'),state.cams[0])
        self.assertFalse(changed['record'])
        self.assertEqual(changed['schedule'],plan)
        self.assertEqual(changed['sub_aspect'],'16:9')
