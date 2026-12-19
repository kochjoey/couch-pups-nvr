"""Use local keys and dummy packages. Never call GitHub, systemd or dpkg install."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock,patch
import io
import hashlib
import json
import subprocess
import tempfile
import time
import unittest

import operations
import updater
import updates


class SignedUpdates(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=root=Path(tmp.name)
        self.key=root/'key'
        subprocess.run(['openssl','genpkey','-algorithm','ED25519','-out',self.key],check=True)
        subprocess.run(['openssl','pkey','-in',self.key,'-pubout','-out',root/'pub'],check=True)
        signer=patch.object(updater,'PUBLIC_KEY',(root/'pub').read_text())
        signer.start()
        self.addCleanup(signer.stop)
        control=root/'pkg/DEBIAN'
        control.mkdir(parents=True)
        self.version='2099.01.02-1'
        (control/'control').write_text('Package: couch-pups-nvr\nArchitecture: all\nVersion: '+self.version+
                                       '\nMaintainer: Fixture <admin@example.invalid>\nDescription: Test\n')
        subprocess.run(['dpkg-deb','--root-owner-group','-b',root/'pkg',root/'test.deb'],check=True,stdout=subprocess.DEVNULL)
        self.package=(root/'test.deb').read_bytes()
        self.doc=self.sign(self.version)
        fetch=patch('updater.fetch',side_effect=lambda file,limit:
                    json.dumps(self.doc).encode() if file=='update.json' else self.package)
        self.fetch=fetch.start()
        self.addCleanup(fetch.stop)
        self.install=Mock()

    def sign(self,version):
        sha=hashlib.sha256(self.package).hexdigest()
        message=self.root/'message'
        message.write_text(f'couch-pups-nvr\n{version}\n{sha}\n')
        sig=subprocess.check_output(['openssl','pkeyutl','-sign','-inkey',self.key,'-rawin','-in',message])
        self.request=f'install {version} {sha}'
        return dict(version=version,sha256=sha,signature=sig.hex())

    def handle(self,command):
        return updater.handle(command,self.root/'lock',self.install)

    def test_check_only_downloads_metadata(self):
        self.assertEqual(self.handle('check')['available'],self.version)
        self.assertEqual(self.fetch.call_count,1)
        self.install.assert_not_called()
        self.assertEqual(self.handle(self.request),dict(installed=self.version))
        self.install.assert_called_once()

    def test_untrusted_signer_and_unsigned_data(self):
        with patch.object(updater,'PUBLIC_KEY','invalid key'):
            with self.assertRaisesRegex(updater.UpdateError,'signature'): self.handle('check')
        del self.doc['signature']
        with self.assertRaisesRegex(updater.UpdateError,'Invalid'): self.handle('check')
        self.install.assert_not_called()

    def test_tampering_and_replacement(self):
        original=self.request
        self.doc['version']='2099.01.03-1'
        with self.assertRaisesRegex(updater.UpdateError,'signature'): self.handle('check')
        self.doc=self.sign('2099.01.03-1')
        with self.assertRaisesRegex(updater.UpdateError,'changed'): self.handle(original)
        with self.assertRaisesRegex(updater.UpdateError,'identity'): self.handle(self.request)
        self.package+=b'x'
        with self.assertRaisesRegex(updater.UpdateError,'verification'): self.handle(self.request)
        self.install.assert_not_called()

    def test_no_reinstall_downgrade_or_user_url(self):
        for version in [updater.VERSION,'2000.01.01-1']:
            self.doc=self.sign(version)
            self.assertEqual(self.handle('check')['available'],'')
            with self.assertRaises(updater.UpdateError): self.handle(self.request)
        with self.assertRaises(updater.UpdateError): self.handle('install https://example.invalid')
        self.install.assert_not_called()

    def bundle(self):
        return json.dumps(self.doc).encode()+b'\n'+self.package

    def test_offline_signed_package_and_wire_format(self):
        data=self.bundle()
        stream=io.BytesIO(f'upload {len(data)}\n'.encode()+data)
        self.assertEqual(self.handle(updater.read_request(stream)),dict(installed=self.version))
        self.install.assert_called_once()
        self.fetch.assert_not_called()
        for bad in (b'upload 40000000\n',b'upload 20\nabc',b'upload 1234'):
            with self.assertRaises(updater.UpdateError): updater.read_request(io.BytesIO(bad))

    def test_offline_rejects_tampering_wrong_key_or_older_package(self):
        for bad in (self.package,b'{}\n'+self.package,self.bundle()[:-1],self.bundle()+b'x'):
            with self.assertRaises(updater.UpdateError): self.handle(bad)
        with patch.object(updater,'PUBLIC_KEY','invalid'):
            with self.assertRaisesRegex(updater.UpdateError,'signature'): self.handle(self.bundle())
        for version in (self.version,'2100.01.01-1'):
            with patch.object(updater,'VERSION',version):
                with self.assertRaises(updater.UpdateError): self.handle(self.bundle())
        self.fetch.assert_not_called()
        self.install.assert_not_called()

    def test_offline_discard(self):
        state=SimpleNamespace(root=self.root,events=operations.Events(self.root),backups=Mock())
        client=updates.Updates(state,'package',self.handle)
        owner=('admin','session')
        data=self.bundle()
        ticket=client.upload(owner,io.BytesIO(data),len(data))['upload']
        client.start('discard',upload=(ticket,('admin','different')))
        self.assertIsNotNone(client.staged)
        client.start('discard',upload=(ticket,owner))
        self.assertIsNone(client.staged)
        self.assertIsNone(client.expiry)
        with self.assertRaises(updater.UpdateError):
            client.start('install',self.version,upload=(ticket,owner))
        state.backups.assert_not_called()

    def test_offline_session_binding_and_confirmation(self):
        state=SimpleNamespace(root=self.root,events=operations.Events(self.root),backups=Mock())
        client=updates.Updates(state,'pilot',self.handle)
        owner=('admin','session')
        data=self.bundle()
        with self.assertRaises(updater.UpdateError): client.upload(owner,io.BytesIO(data),len(data)+1)
        preview=client.upload(owner,io.BytesIO(data),len(data))
        ticket=preview['upload']
        self.assertNotIn(ticket,str(client.status()))
        with self.assertRaises(updater.UpdateError):
            client.start('install',self.version,upload=(ticket,('admin','different')))
        with self.assertRaises(updater.UpdateError):
            client.start('install','2099.04.01-1',upload=(ticket,owner))
        with patch('updates.time.monotonic',return_value=time.monotonic()+901):
            with self.assertRaises(updater.UpdateError): client.start('install',self.version,upload=(ticket,owner))
        state.backups.assert_not_called()
        with patch('updates.threading.Thread') as thread:
            client.start('install',self.version,upload=(ticket,owner))
            self.assertEqual(thread.call_args.kwargs['args'],(data,))
            self.assertIsNone(client.staged)
        state.backups.assert_called_once()
        self.fetch.assert_not_called()

    def test_apt_cannot_modify_other_packages(self):
        with patch('updater.installed'), patch('subprocess.run') as run:
            run.return_value=SimpleNamespace(returncode=0,stdout='Inst couch-pups-nvr 2\nInst unrelated 1\n')
            with self.assertRaises(updater.UpdateError): updater.install_deb(self.root/'test.deb')
            run.assert_called_once()


class PublicDownloads(unittest.TestCase):
    @patch('updater.http.client.HTTPSConnection')
    def test_no_credentials_or_redirects(self,https):
        conn=https.return_value
        response=conn.getresponse.return_value
        response.status=200
        response.read.return_value=b'{}'
        self.assertEqual(updater.fetch('update.json',4096),b'{}')
        https.assert_called_once_with('raw.githubusercontent.com',timeout=12)
        conn.request.assert_called_once_with('GET','/kochjoey/couch-pups-nvr/main/downloads/update.json',
                                            headers={'User-Agent':'couch-pups-nvr'})
        for status in (301,302,403,404,429,500):
            response.status=status
            with self.assertRaises(updater.UpdateError): updater.fetch('update.json',4096)
        self.assertEqual(conn.request.call_count,7)
        response.status=200
        response.read.return_value=b'abc'
        with self.assertRaises(updater.UpdateError): updater.fetch('update.json',2)


class Scheduler(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.state=SimpleNamespace(root=self.root,events=operations.Events(self.root),backups=Mock())
        self.result=dict(available='2099.02.01-1',digest='a'*64)
        self.call=Mock(return_value=self.result)
        self.client=updates.Updates(self.state,'pilot',self.call)

    def test_daily_and_notification_deduplication(self):
        client=self.client
        self.assertTrue(client.due(time.time()))
        client.run('check')
        alerts=self.state.events
        self.assertEqual(alerts.summary()['unread'],1)
        self.assertFalse(alerts.summary()['active'])
        self.assertFalse(client.due(client.cache['checked']+86399))
        self.assertTrue(client.due(client.cache['checked']+86400))
        alerts.acknowledge(alerts.summary()['latest'])
        client.start('schedule',daily=False)
        client=updates.Updates(self.state,'pilot',self.call)
        self.assertFalse(client.due(time.time()+90000))
        client.run('check')
        self.assertEqual(alerts.summary()['unread'],0)
        self.call.return_value=dict(self.result,available='2099.02.02-1')
        client.run('check')
        self.assertEqual(alerts.summary()['unread'],1)
        self.assertEqual(len(alerts.read('alerts')),2)
        self.call.return_value=dict(available='',digest='')
        client.run('check')
        self.assertEqual(alerts.summary()['unread'],0)
        self.state.backups.assert_not_called()

    def test_checks_without_setup_and_preserves_pause(self):
        stop=Mock()
        stop.wait.side_effect=[False,True]
        with patch.object(self.client,'start') as start:
            self.client.monitor(stop)
            start.assert_called_once_with('check',scheduled=True)
        self.client.start('schedule',daily=False)
        stop.wait.side_effect=[False,True]
        with patch.object(self.client,'start') as start:
            self.client.monitor(stop)
            start.assert_not_called()
        self.call.assert_not_called()

    def test_failed_check_cannot_authorize_install(self):
        self.client.run('check')
        self.call.side_effect=OSError('fixture private detail')
        self.client.run('check')
        self.assertNotIn('fixture',str(self.client.cache))
        with self.assertRaises(updater.UpdateError): self.client.start('install',self.result['available'])
        self.state.backups.assert_not_called()

    def test_matching_install_requires_backup_and_excludes_duplicates(self):
        self.client.run('check')
        with self.assertRaises(updater.UpdateError): self.client.start('install','other')
        self.state.backups.side_effect=operations.SettingsError('Full')
        with self.assertRaises(operations.SettingsError): self.client.start('install',self.result['available'])
        self.state.backups.side_effect=None
        with patch('updates.threading.Thread') as thread:
            self.client.start('install',self.result['available'])
            thread.return_value.start.assert_called_once()
            with self.assertRaises(updater.UpdateError): self.client.start('check')
