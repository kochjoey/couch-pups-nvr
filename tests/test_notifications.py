"""Offline status and account notifications use no real camera or user."""
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from operations import Events
from media import Media


class NotificationTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.events=Events(self.root)

    def test_inbox_survives_recovery_restart_and_history_limit(self):
        events=self.events
        events.observe({'offline/first':'First'},1)
        events.observe({},31)
        # A busy history cannot evict an uncleared incident.
        events.observe({str(i):str(i) for i in range(301)},50)
        events.observe({},51)
        again=Events(self.root)
        self.assertEqual(again.summary()['unread'],302)
        self.assertEqual(again.read('alerts')[-1]['closed'],31)
        again.acknowledge(302,single=True)
        self.assertEqual(Events(self.root).summary()['unread'],301)
        again.observe({'another':'New incident'},100)
        again.acknowledge(302)
        self.assertEqual(again.summary()['unread'],1)
        self.assertEqual(len(again.read('alerts')),301)

    def test_group_and_expire_signin_bursts(self):
        with patch('operations.time.time',return_value=1200) as now:
            for peer in ('127.0.0.1','127.0.0.2'):
                for _ in range(4): self.events.log('Unknown',peer,'Sign-in failed')
            self.assertEqual(self.events.summary()['unread'],0)
            for _ in range(4): self.events.log('Unknown','127.0.0.1','Sign-in failed')
            self.events.observe({},1220)
            self.assertEqual(self.events.summary()['unread'],1)
            row=self.events.read('alerts')[0]
            self.assertTrue(row['closed'])
            self.assertNotIn('Unknown',row['message'])
            self.events.acknowledge(row['id'])
            now.return_value=1510
            self.events.log('Unknown','127.0.0.1','Sign-in failed')
            self.assertEqual(self.events.summary()['unread'],0)
            for _ in range(4): self.events.log('Unknown','127.0.0.1','Sign-in failed')
            self.assertEqual(self.events.summary()['unread'],1)

    @patch('media.socket.create_connection')
    def test_idle_camera_disconnect_and_return(self,connect):
        m=Media(self.root,False,60)
        self.addCleanup(m.close)
        cam=dict(id='a'*16,name='Hall',record=False,main='rtsp://192.168.1.2:8554/camera')
        m.setcams([cam],1,1)
        connect.side_effect=TimeoutError
        with patch('media.time.monotonic',return_value=122) as now:
            for t in (100,110):
                m.check_link(cam,t)
                self.assertFalse(m.check_alerts())
            m.check_link(cam,121)
            self.assertEqual(m.connectivity(cam),'Disconnected')
            self.events.observe(m.check_alerts(),122)
            self.assertEqual(len(self.events.summary()['active']),1)
            self.assertEqual(connect.call_count,3)
            connect.assert_called_with(('192.168.1.2',8554),timeout=1)
            connect.side_effect=None
            now.return_value=152
            m.check_link(cam,152)
            self.events.observe(m.check_alerts(),152)
            self.assertEqual(m.connectivity(cam),'Connected')
            self.assertFalse(self.events.summary()['active'])
            m.setcams([dict(cam,main='rtsp://192.168.1.3/new')],1,1)
            self.assertEqual(m.connectivity(cam),'Checking')

    @patch('media.socket.create_connection')
    def test_recording_avoids_network_checks(self,connect):
        m=Media(self.root,False,60)
        self.addCleanup(m.close)
        c=dict(id='b'*16,name='Main',record=True,main='rtsp://192.168.1.9/main')
        m.cams=[c];m.enabled=True
        with patch.object(m,'status',return_value='Recording'):
            m.check_link(c,1)
            connect.assert_not_called()
