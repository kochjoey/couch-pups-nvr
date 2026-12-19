"""No production state, LAN requests or real camera movement."""
import datetime as dt
import ipaddress
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock,patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app import State,InputError,makecam
import operations as ops
from media import Media

WEEK=dict(zone='America/New_York',windows=[dict(days=[0,6],start='22:30',end='06:00'),
                                         dict(days=[2],start='09:00',end='12:00')])


class Operations(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root=Path(folder.name)

    def test_schedule(self):
        cam=dict(record=True,schedule=ops.schedule(WEEK))
        def due(utc):return ops.due(cam,dt.datetime.fromisoformat(utc+'+00:00').timestamp())
        self.assertTrue(due('2026-12-14T04:10'))
        self.assertFalse(due('2026-12-14T11:00'))
        self.assertTrue(due('2026-12-15T03:30'))
        self.assertTrue(due('2026-12-16T14:00'))
        self.assertFalse(due('2026-12-16T17:00'))
        self.assertTrue(due('2026-06-17T13:00'))
        cam['record']=False
        self.assertFalse(due('2026-12-15T03:30'))
        for bad in [dict(WEEK,zone='../fake'),dict(WEEK,windows=[]),dict(WEEK,windows=[{'days':[7]}]),
                    dict(WEEK,windows=[dict(days=[0],start='24:01',end='01:30')])]:
            with self.assertRaises(ops.SettingsError): ops.schedule(bad)

    def test_alert_history(self):
        ev=ops.Events(self.root)
        issues={'camera/test':'No recording'}
        ev.observe(issues,100);ev.observe(issues,112)
        self.assertFalse(ev.read('alerts'))
        ev.observe({},115);ev.observe(issues,120);ev.observe(issues,143)
        ev.observe(issues,145)
        self.assertEqual(ev.summary()['unread'],1)
        again=ops.Events(self.root)
        row=again.read('alerts')[0]
        self.assertEqual(row['opened'],120)
        again.acknowledge(row['id'])
        self.assertEqual(again.summary()['unread'],0)
        self.assertTrue(again.summary()['active'])
        again.observe({},180)
        self.assertFalse(again.summary()['active'])
        self.assertEqual(again.read('alerts')[0]['closed'],180)
        again.observe({'storage':'Missing drive'},181)
        self.assertEqual(again.summary()['unread'],1)
        self.assertEqual(again.path.stat().st_mode&0o777,0o600)
        again.log('admin','127.0.0.1','Signed in')
        self.assertEqual(ops.Events(self.root).read('activity')[0]['actor'],'admin')

    def test_history_failure_does_not_stop_recording(self):
        (self.root/'events.sqlite').mkdir()
        ev=ops.Events(self.root)
        ev.observe({'storage':'Missing drive'},181)
        ev.log('admin','127.0.0.1','Signed in')
        self.assertTrue(ev.summary()['failed'])

    def test_camera_outage_and_loop(self):
        m=Media(self.root,True,60)
        m.enabled=True;m.limit=1;m.loop=True;m.bytes=2**30
        m.cams=[dict(record=True,id='0'*16,name='Front')]
        with patch.object(m,'status',return_value='Connecting'):
            self.assertEqual(list(m.check_alerts()),['camera/'+'0'*16])
        with patch.object(m,'status',return_value='Recording'):
            self.assertEqual(m.check_alerts(),{})
            m.loop=False
            self.assertIn('capacity',m.check_alerts())
        m.problem='Storage unavailable'
        self.assertIn('storage/Storage unavailable',m.check_alerts())
        m.close()

    def test_schedule_gates_recorders_only(self):
        m=Media(self.root,True,60)
        cam=dict(record=True,id='a'*16,name='Camera',days=7)
        m.setcams([cam],10,1,True)
        with patch.object(m,'prune',return_value=True),patch.object(m,'spawn') as spawn,patch('media.due') as due:
            due.return_value=False;m.tick(1);spawn.assert_not_called()
            self.assertEqual(m.status(cam),'Scheduled')
            self.assertFalse(m.check_alerts())
            due.return_value=True;m.tick(2);spawn.assert_called_once()
            p=Mock();p.poll.return_value=None
            m.jobs[(cam['id'],'record')]=dict(p=p)
            due.return_value=False;m.tick(3)
            p.send_signal.assert_called_once()
            self.assertFalse(m.jobs)
        m.close()

    def test_restore_and_restart(self):
        data=self.root/'data'
        nets=[ipaddress.ip_network('192.168.1.0/24')]
        s=State(data,False,60,nets)
        try:
            c=makecam(dict(name='Porch',main='rtsp://192.168.1.5/main'),{})
            s.cams=[c]
            s.storage(dict(action='schedule',id=c['id'],schedule=WEEK,confirm=True))
            s.change_monitor(dict(name='First',cameras=[c['id']]))
            item=s.backups(dict(action='create',label='Good'))
            self.assertNotIn('rtsp',str(ops.list_backups(data)))
            s.cams=[dict(c,name='Changed')]
            s.persist()
            restore=dict(action='restore',id=item['id'],confirm=True)
            with self.assertRaises(InputError):s.backups(dict(restore,confirm=False))
            s.nets=()
            with self.assertRaises(InputError):s.backups(restore)
            self.assertEqual(s.cams[0]['name'],'Changed')
            s.nets=nets
            s.backups(restore)
            self.assertEqual(len(ops.list_backups(data)),2)
            path=ops.backup_file(data,item['id'])
            path.write_text(path.read_text().replace('Porch','Tampered'))
            with self.assertRaises(ops.SettingsError):s.backups(restore)
            with self.assertRaises(ops.SettingsError):s.backups(dict(restore,id='../config'))
        finally:s.media.close();s.lease.close()
        s=State(data,False,60,nets)
        try:
            self.assertEqual(s.cams[0]['name'],'Porch')
            self.assertEqual(s.cams[0]['schedule'],WEEK)
            self.assertEqual(s.monitors[0]['name'],'First')
        finally:s.media.close();s.lease.close()
