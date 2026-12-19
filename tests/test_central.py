"""First login and central reporting use disposable private state."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from accounts import Accounts, Sessions, AccountError, prepare_owner, issue_setup_code
from operations import Events, SettingsError
import runpy
initialize=runpy.run_path(str(Path(__file__).resolve().parents[1]/"packaging"/"initialize.py"))["initialize"]


class Setup(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        initialize(self.root)
        self.assertFalse((self.root/'admin-password').exists())
        self.state=self.root/'state'
        prepare_owner(self.state)
        self.accounts=Accounts(self.state,None)
        self.pw='private synthetic password'

    def test_expiry_rotation_confirmation_and_rate_limit(self):
        s=Sessions(self.accounts)
        self.assertIsNone(s.create('peer','admin',''))
        with patch('accounts.time.time',return_value=time.time()-905):
            expired=issue_setup_code(self.state)
        with self.assertRaises(AccountError): self.accounts.claim(expired,self.pw,self.pw)
        old=issue_setup_code(self.state)
        code=issue_setup_code(self.state)
        for bad,pw,confirm in [(old,self.pw,self.pw),(code,'short','short'),(code,self.pw,'incorrect'),('',self.pw,self.pw)]:
            with self.assertRaises(AccountError): self.accounts.claim(bad,pw,confirm)
        for _ in range(7):
            with self.assertRaises(AccountError): s.create('peer','admin',self.pw,dict(code='wrong',confirm=self.pw))
        with self.assertRaisesRegex(AccountError,'Too many'):
            s.create('peer','admin',self.pw,dict(code=code,confirm=self.pw))
        self.assertTrue(s.create('other','admin',self.pw,dict(code=code,confirm=self.pw)))
        self.assertFalse(self.accounts.marker.exists())
        self.assertNotIn(self.pw,self.accounts.path.read_text())
        self.assertEqual(self.accounts.path.stat().st_mode&0o777,0o600)
        with self.assertRaises(AccountError): issue_setup_code(self.state)
        initialize(self.root)
        prepare_owner(self.state)
        self.assertTrue(Sessions(Accounts(self.state,None)).create('peer','admin',self.pw))

    def test_race(self):
        code=issue_setup_code(self.state)
        def claim(pw):
            try: self.accounts.claim(code,pw,pw)
            except AccountError: return False
            return True
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(claim,[self.pw,self.pw+'2'])),1)

    def test_missing_owner_does_not_reset(self):
        self.state.joinpath('config.json').write_text('{}')
        self.accounts.marker.unlink()
        with self.assertRaises(SystemExit): prepare_owner(self.state)
        with self.assertRaises(SystemExit): initialize(self.root)
        with self.assertRaises(AccountError): issue_setup_code(self.state)


class Diagnostics(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.events=Events(self.root)
        self.row=dict(at=1770000000000,kind='Script error',screen='Home',type='TypeError',file='app.js',
                      line=7,column=1,code=0,count=1)

    def submit(self,i=1,peer='a',**kwargs):
        return self.events.browser_report('viewer',peer,'iPhone Safari/1 private-device',
            dict(batch='%032x'%i,rows=[dict(self.row,**kwargs)]))

    def test_event_history(self):
        self.assertTrue(self.submit())
        self.assertTrue(self.submit())  # Duplicate after a lost response.
        self.assertTrue(self.submit(2))
        self.assertTrue(self.submit(3,'b'))
        events=Events(self.root)
        items=events.diagnostics()
        self.assertEqual([r['count'] for r in items],[1,2])
        self.assertEqual(items[0]['device'],'Safari iPhone')
        self.assertEqual(events.diagnostics(latest=items[0]['id']),'unchanged')
        self.assertEqual(events.diagnostics(items[1]['id']),items[:1])
        self.assertEqual(events.diagnostics(items[0]['id']),[])
        self.submit(3,'b')
        self.assertEqual(events.diagnostics(),[])
        self.assertEqual(events.path.stat().st_mode&0o077,0)

    def test_persistent_bell(self):
        self.submit()
        self.submit(2,line=22)
        self.submit(3,kind='Video error')
        self.submit(4,peer='other')
        events=Events(self.root)
        self.assertEqual(events.summary()['unread'],3)
        self.assertFalse(events.summary()['active'])
        items=events.read('alerts')
        self.assertEqual(len(items),3)
        self.assertIn('Script error',items[-1]['message'])
        self.assertTrue(items[-1]['key'].endswith('/2'))
        events.acknowledge(items[0]['id'])
        self.assertEqual(events.summary()['unread'],0)
        events.report('viewer','a','Recorder',[dict(self.row,kind='Request failed')])
        self.assertEqual(events.summary()['unread'],1)
        self.assertIn('Recorder',events.read('alerts')[0]['message'])
        events.diagnostics(1000)
        self.assertEqual(events.summary()['unread'],1)
        self.submit(5)
        self.assertEqual(Events(self.root).summary()['unread'],2)

    def test_allowlist(self):
        for fields in [dict(file='http://invalid'),dict(screen='bad'),dict(type='bad'),dict(kind='bad'),
                       dict(message='bad'),dict(actor='admin'),dict(count=-5),dict(line=True),dict(code=1000)]:
            with self.assertRaises(SettingsError): self.submit(**fields)
        self.assertEqual(self.events.diagnostics(),[])

    def test_report_reasons(self):
        self.submit(detail='notDefined')
        self.submit(2,detail='notFunction')
        self.assertEqual([x['detail'] for x in self.events.diagnostics()],['notFunction','notDefined'])
        with self.assertRaises(SettingsError): self.submit(3,detail='private input')
        from app import request_failure
        try:
            raise PermissionError(13,'secret argument','private path')
        except PermissionError as ex:
            row=request_failure(ex,'GET','/api/storage/secret?key=private')
        self.assertEqual(row['type'],'PermissionError')
        self.assertIn('errno 13',row['detail'])
        self.assertNotIn('secret',str(row))
        self.assertNotIn('private',str(row))

    def test_bounds(self):
        for i in range(30): self.assertTrue(self.submit(i))
        self.assertEqual(self.submit(30),'busy')
        for i in range(43):
            self.events.report('viewer','a','Recorder',[dict(self.row,line=i*12+j+100) for j in range(12)])
        self.assertEqual(len(self.events.diagnostics()),500)
