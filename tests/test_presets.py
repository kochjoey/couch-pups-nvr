"""No camera connection. Check ONVIF preset writes and failure handling."""
from pathlib import Path
import sys, unittest
from xml.etree import ElementTree as ET
from unittest.mock import Mock
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from onvif import Client, PresetError, first

class TestPresets(unittest.TestCase):
    def setUp(self):
        self.cam=Client(dict(onvif='http://127.0.0.1/device',onvif_user='',onvif_password=''))
        self.cam.endpoints=lambda:{'PTZ':'ptz','Media':'media'}
        self.limit=5
        self.saved={'1':'Door'}
        self.writes=[]
        self.cam.call=Mock(side_effect=self.reply)

    def reply(self,url,ns,op,data=''):
        if op=='GetProfiles':
            return ET.fromstring('<Profiles token="main"><PTZConfiguration><NodeToken>head</NodeToken></PTZConfiguration></Profiles>')
        if op=='GetNodes':
            return ET.fromstring(f'<Nodes><PTZNode token="wrong"><MaximumNumberOfPresets>25</MaximumNumberOfPresets></PTZNode><PTZNode token="head"><MaximumNumberOfPresets>{self.limit}</MaximumNumberOfPresets></PTZNode></Nodes>')
        if op=='GetPresets':
            result=ET.Element('GetPresetsResponse')
            for key,value in self.saved.items():
                ET.SubElement(ET.SubElement(result,'Preset',token=key),'Name').text=value
            return result
        if op=='RemovePreset':
            body=ET.fromstring(f'<body xmlns:ptz="urn:test">{data}</body>')
            self.writes.append(body)
            if not getattr(self,'protected',False): del self.saved[first(body,'PresetToken')]
            return ET.fromstring('<RemovePresetResponse/>')
        if op=='SetPreset':
            body=ET.fromstring(f'<body xmlns:ptz="urn:test">{data}</body>')
            self.writes.append(body)
            key=first(body,'PresetToken','2')
            self.saved[key]=first(body,'PresetName')
            return ET.fromstring(f'<PresetToken>{key}</PresetToken>')
        raise AssertionError(op)

    def test_add_and_replace(self):
        new=self.cam.preset_menu('main',True,dict(name='Food & <water>'))
        self.assertEqual(new['saved'],dict(token='2',name='Food & <water>'))
        self.assertFalse(first(self.writes[0],'PresetToken'))
        self.assertEqual(first(self.writes[0],'ProfileToken'),'main')
        self.cam.preset_menu('main',True,dict(name='Door',preset='1',confirm=True))
        self.assertEqual(first(self.writes[1],'PresetToken'),'1')
        self.assertEqual(len(self.saved),2)

    def test_no_unintended_writes(self):
        for payload in [dict(name='door '),dict(name=' '),dict(name='Door',preset='1'),
                        dict(name='Old',preset='1',confirm=True),dict(name='Door',preset='9',confirm=True)]:
            with self.assertRaises(PresetError): self.cam.preset_menu('main',True,payload)
        self.assertEqual(self.cam.preset_menu('main',False)['limit'],0)
        for profile,admin in [('main',False),('sub',True)]:
            with self.assertRaises(PresetError): self.cam.preset_menu(profile,admin,dict(name='Gate'))
        for self.limit in [0,1]:
            with self.assertRaises(PresetError): self.cam.preset_menu('main',True,dict(name='Gate'))
        self.assertFalse(self.writes)

    def test_delete_confirmation_and_protected_slot(self):
        remove=dict(preset='1',name='Door',remove=True,confirm=True)
        for invalid in [dict(preset=''),dict(name='Old'),dict(confirm=False),dict(confirm=1),dict(preset='9')]:
            with self.assertRaises(PresetError):self.cam.preset_menu('main',True,{**remove,**invalid})
        self.assertFalse(self.writes)
        self.protected=True
        with self.assertRaisesRegex(PresetError,'protected'): self.cam.preset_menu('main',True,remove)
        self.assertEqual(len(self.writes),1)
        self.protected=False
        result=self.cam.preset_menu('main',True,remove)
        self.assertEqual(result['presets'],[])
        self.assertEqual(result['removed'],'1')
        self.assertEqual(first(self.writes[-1],'ProfileToken'),'main')

    def test_unconfirmed_save_is_not_retried(self):
        def lost_response(*args):
            result=self.reply(*args)
            if args[2]=='SetPreset': raise TimeoutError()
            return result
        self.cam.call.side_effect=lost_response
        with self.assertRaisesRegex(PresetError,'unconfirmed'):
            self.cam.preset_menu('main',True,dict(name='Front'))
        self.assertEqual(len(self.writes),1)


class TestNames(unittest.TestCase):
    def setUp(self):
        from app import State, makecam
        import tempfile,ipaddress
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root=Path(folder.name)
        self.net=[ipaddress.ip_network('192.168.77.0/24')]
        self.state=State(self.root,False,60,self.net)
        self.addCleanup(self.close)
        self.c=makecam(dict(name='Lobby',main='rtsp://192.168.77.48/main',
                            onvif='http://192.168.77.48/device'),{})
        self.state.cams=[self.c]
        self.state.persist()

    def close(self):
        self.state.media.close()
        self.state.lease.close()

    def menu(self,profile='main',rename=None):
        rows=[dict(token='A',name='1'),dict(token='B',name='2')]
        return self.state.preset_labels(self.c,profile,dict(presets=rows),rename)['presets']

    def test_names_survive_restart_and_camera_edits(self):
        from app import State,makecam
        change=dict(preset='A',name='1',previous='1',label='  Dog beds  ')
        self.menu(rename=change)
        self.close()
        self.state=State(self.root,False,60,self.net)
        self.assertEqual(self.menu()[0],dict(name='1',token='A',label='Dog beds'))
        self.assertEqual(self.menu('sub')[0]['label'],'1')
        cam=self.state.get(self.c['id'])
        self.assertEqual(makecam(dict(name='Room',preset_names={}),cam)['preset_names'],cam['preset_names'])
        self.assertNotIn('preset_names',makecam(dict(onvif='http://192.168.77.49/device'),cam))
        self.assertEqual(self.menu(rename=dict(change,previous='Dog beds',label='1'))[0]['label'],'1')

    def test_deleted_slot_does_not_inherit_name(self):
        self.menu(rename=dict(preset='A',name='1',previous='1',label='Dog beds'))
        self.state.preset_labels(self.c,'main',dict(presets=[],removed='A'))
        self.assertEqual(self.menu()[0]['label'],'1')

    def test_invalid_stale_duplicate_and_failed_writes(self):
        from app import InputError
        from unittest.mock import patch
        change=dict(preset='A',name='1',previous='1',label='Door')
        for invalid in [dict(label='  '),dict(label='2'),dict(label='n'*33),dict(name='3'),dict(preset='gone')]:
            with self.assertRaises(InputError): self.menu(rename={**change,**invalid})
        with patch.object(self.state,'persist',side_effect=OSError()):
            with self.assertRaises(InputError):self.menu(rename=change)
        self.assertEqual(self.menu()[0]['label'],'1')
        self.menu(rename=change)
        with self.assertRaises(InputError):self.menu(rename=change)
        with self.assertRaises(InputError):
            self.menu(rename=dict(preset='B',name='2',previous='2',label='dOOR'))
