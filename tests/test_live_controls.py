"""Regression checks with fixture credentials and simulated movement."""
import sys, unittest, tempfile
from unittest.mock import patch
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from accounts import Accounts, AccountError
from app import makecam
from media import Media
from onvif import Client

class Controls(unittest.TestCase):
    def test_relative_steps(self):
        c=Client(dict(onvif='http://192.168.77.48/device',onvif_user='',onvif_password=''))
        with patch.object(c,'endpoints',return_value={'PTZ':'fixture'}), patch.object(c,'call') as send:
            c.action('step','token',dict(x=-1,y=0))
            self.assertEqual(send.call_args.args[2],'RelativeMove')
            self.assertIn('x="-0.012"',send.call_args.args[3])
            with self.assertRaises(ValueError): c.action('step','token',dict(x=15))
            self.assertEqual(send.call_count,1)

    def test_pan_sizes_preserved_and_tilt_increased(self):
        c=Client(dict(onvif='http://192.168.77.48/device',onvif_user='',onvif_password=''))
        with patch.object(c,'endpoints',return_value={'PTZ':'fixture'}), patch.object(c,'call') as send:
            for step,pan,tilt in [('fine',.012,.04),('normal',.035,.105),('large',.075,.225)]:
                c.action('step','token',dict(x=1,y=0,step=step))
                self.assertIn(f'x="{pan}"',send.call_args.args[3])
                c.action('step','token',dict(x=0,y=-1,step=step))
                self.assertIn(f'y="{-tilt}"',send.call_args.args[3])

    def test_fine_steps(self):
        c=Client(dict(onvif='http://192.168.77.48/device',onvif_user='',onvif_password=''))
        with patch.object(c,'endpoints',return_value={'PTZ':'fixture'}), patch.object(c,'call') as send, \
                patch('onvif.time.sleep') as sleep, patch('onvif.time.monotonic',side_effect=[10,10.04]):
            c.action('move','token',dict(x=-.42))
        self.assertEqual([a.args[2] for a in send.call_args_list],['ContinuousMove','Stop'])
        self.assertIn('x="-0.42"',send.call_args_list[0].args[3])
        self.assertAlmostEqual(sleep.call_args.args[0],.18)

    def test_smoothing_option(self):
        cam=makecam(dict(name='Camera',main='rtsp://192.168.77.48/Preview_01_main'),{})
        self.assertTrue(cam['smooth'])
        plain=makecam(dict(smooth=False),cam)
        self.assertFalse(makecam({},plain)['smooth'])
        for kind in ['fast-sub','record']:
            self.assertEqual(Media.signature(cam,kind),Media.signature(plain,kind))
        self.assertNotEqual(Media.signature(cam,'fast-main'),Media.signature(plain,'fast-main'))

    def test_cache_and_invalidation(self):
        with tempfile.TemporaryDirectory() as d:
            media=Media(Path(d),False,6)
            cam=makecam(dict(name='Camera',main='rtsp://192.168.77.48/main'),{})
            media.setcams([cam],10,1)
            with patch('media.subprocess.run') as capture:
                capture.return_value.stdout=bytes([255,216,255,217])
                capture.return_value.returncode=0
                import time
                before=time.monotonic()
                frame=media.preview(cam)
                self.assertGreaterEqual(media.previews[cam['id']]['retry'],before+3600)
                self.assertIsNotNone(frame)
                self.assertEqual(media.preview(cam),frame)
                capture.assert_called_once()
                self.assertFalse(media.jobs)
                media.setcams([],10,1)
                self.assertFalse(media.previews)
                self.assertIsNone(media.preview(cam))

    def test_private_previous_still_survives_restart(self):
        with tempfile.TemporaryDirectory() as folder,patch('media.subprocess.run') as capture:
            root=Path(folder)
            cam=makecam(dict(name='Test',main='rtsp://192.168.77.48/main'),{})
            m=Media(root,False,60)
            m.setcams([cam],10,1)
            self.assertIsNone(m.preview(cam,cached=True))
            capture.assert_not_called()
            capture.return_value.returncode=0
            capture.return_value.stdout=bytes([255,216,9,10,255,217])
            old=m.preview(cam)
            cache=m.preview_path(cam['id'])
            self.assertEqual(cache.stat().st_mode&0o777,0o600)
            self.assertNotIn(b'rtsp',cache.read_bytes())
            m.close()
            m=Media(root,False,60)
            m.setcams([cam],10,1)
            self.assertEqual(m.preview(cam,cached=True),old)
            self.assertEqual(m.preview(cam),old)
            capture.assert_called_once()
            item=m.previews[cam['id']]
            item['retry']=0
            def offline(*args,**kwargs):
                self.assertEqual(m.preview(cam,cached=True),old)
                raise OSError()
            capture.side_effect=offline
            self.assertEqual(m.preview(cam),old)
            other=dict(cam,main='rtsp://192.168.77.49/main')
            m.setcams([other],10,1)
            self.assertIsNone(m.preview(other,cached=True))
            self.assertFalse(cache.exists())

    def test_owner_protected(self):
        with tempfile.TemporaryDirectory() as d:
            owner='only-for-testing'
            store=Accounts(Path(d),owner)
            identity=store.lookup('admin')
            for payload in [dict(action='remove',name='admin'),dict(action='password',current='wrong',password=owner,confirm=owner),
                            dict(action='password',current=owner,password='short',confirm='short')]:
                with self.assertRaises(AccountError):
                    store.change('admin',identity,payload)
            self.assertEqual(store.lookup('admin'),identity)
            self.assertFalse(store.path.exists())

    def test_password_boundaries(self):
        with tempfile.TemporaryDirectory() as d:
            store=Accounts(Path(d),'fixture-owner')
            principal=store.lookup('admin')
            for pw in ('a'*11,'b'*129,' '+'c'*12,'d'*12+' ','test-password\t!'):
                with self.assertRaises(AccountError):
                    store.change('admin',principal,dict(action='add',name='desk',password=pw,confirm=pw))
            for username,pw in [('desk','a'*12),('monitor','b'*128)]:
                store.change('admin',principal,dict(action='add',name=username,password=pw,confirm=pw))
                self.assertTrue(store.lookup(username))

class UserAccess(unittest.TestCase):
    def test_restricted_access_survives_reset_and_restart(self):
        from accounts import access
        with tempfile.TemporaryDirectory() as d:
            store=Accounts(Path(d),'fixture-owner')
            actor=store.lookup('admin')
            def change(**values): store.change('admin',actor,dict(name='staff',**values))
            cid='1'*16
            change(action='add',password='fixture-password',confirm='fixture-password')
            self.assertEqual(access(store.lookup('staff')),dict(permissions=[],cameras=None))
            for extra in [dict(permissions=['admin']),dict(permissions=['monitors'],cameras=[cid]),dict(cameras=[cid,cid])]:
                with self.assertRaises(AccountError): change(action='access',role='viewer',**extra)
            change(action='access',role='viewer',permissions=['ptz','snapshot'],cameras=[cid])
            with self.assertRaises(AccountError):
                store.change('staff',store.lookup('staff'),dict(action='access',name='staff',role='admin'))
            change(action='reset',password='fixture-changed',confirm='fixture-changed')
            store=Accounts(Path(d),'fixture-owner')
            self.assertEqual(access(store.lookup('staff')),dict(permissions=['ptz','snapshot'],cameras=[cid]))
            change(action='access',role='admin')
            self.assertEqual(access(store.lookup('staff')),access(actor))
            change(action='access',role='viewer',cameras=[])
            self.assertEqual(access(store.lookup('staff')),dict(permissions=[],cameras=[]))
