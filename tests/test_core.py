"""Pure unit checks, including no-network ONVIF protocol fixtures."""
import sys, tempfile, time, unittest
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app import InputError, lanurl, makecam, public
from media import Media
from onvif import Client

class CameraTests(unittest.TestCase):
    def test_local_configuration_and_secret_redaction(self):
        c=makecam({'name':'Wide','room':'Workshop','main':'rtsp://camera:local-pass@192.168.77.40:554/stream',
                   'onvif':'http://192.168.77.40:8000/onvif/device_service','onvif_password':'keep-secret'}, {})
        with tempfile.TemporaryDirectory() as d:
            p=public(c,Media(Path(d),False,6))
        self.assertTrue(p['main_set'])
        self.assertNotIn('local-pass',str(p))
        self.assertNotIn('keep-secret',str(p))
        updated=makecam({'name':'Renamed'},c)
        self.assertEqual(updated['main'],c['main'])
        self.assertEqual(updated['id'],c['id'])
    def test_local_address_policy(self):
        for val in ('rtsp://camera.example/stream','rtsp://127.0.0.1/stream','rtsp://8.8.8.8/stream','http://192.168.77.40/stream'):
            with self.subTest(val=val), self.assertRaises(InputError): lanurl(val,('rtsp',))
        self.assertEqual(lanurl('rtsp://10.2.3.4:554/main',('rtsp',)), 'rtsp://10.2.3.4:554/main')

class StorageTest(unittest.TestCase):
    def test_retention_does_not_delete_active_segment(self):
        with tempfile.TemporaryDirectory() as d:
            media=Media(Path(d),True,6,retention=True); media.enabled=True
            cid='abcdef0123456789'; media.cams=[{'id':cid,'days':1}]
            path=media.rec/cid; path.mkdir()
            old=path/'1797307400-abcdef12-000000.mp4'; old.write_bytes(b'old')
            active=path/'1797307400-abcdef12-000001.mp4'; active.write_bytes(b'active')
            with patch.object(media,'active',return_value={active}),patch('media.finalized',return_value=True):
                kept=media.prune([(time.time()-90000,3,old),(time.time()-90000,6,active)])
            self.assertTrue(kept)
            self.assertFalse(old.exists())
            self.assertTrue(active.exists())

class SoapTest(unittest.TestCase):
    def test_camera_endpoints_never_use_advertised_remote_host(self):
        c=Client({'onvif':'http://192.168.77.40:8000/onvif/device_service','onvif_user':'','onvif_password':''})
        caps=ET.fromstring('<Capabilities><Media XAddr="http://bad.example/media"/><PTZ XAddr="http://another.example/ptz"/></Capabilities>')
        with patch.object(c,'call',return_value=caps):
            self.assertEqual(c.endpoints(),{'Media':'http://192.168.77.40:8000/media','PTZ':'http://192.168.77.40:8000/ptz'})

class DiscoveryTest(unittest.TestCase):
    def test_only_correlated_private_camera_at_its_own_endpoint(self):
        import discovery
        scope=discovery.nets('192.168.77.0/24')
        message='urn:uuid:abc'
        body=('<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
          'xmlns:a="http://schemas.xmlsoap.org/ws/2004/08/addressing" '
          'xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery"><s:Header>'
          '<a:RelatesTo>urn:uuid:abc</a:RelatesTo></s:Header><s:Body><d:ProbeMatches>'
          '<d:ProbeMatch><d:Scopes>onvif://www.onvif.org/name/Living%20Room</d:Scopes>'
          '<d:XAddrs>http://192.168.77.41/onvif/device_service http://192.168.77.40:8000/onvif/device_service</d:XAddrs>'
          '</d:ProbeMatch></d:ProbeMatches></s:Body></s:Envelope>').encode()
        c=discovery.parse_reply(body,'192.168.77.40',message,scope)
        self.assertEqual(c,[{'name':'Living Room','ip':'192.168.77.40','endpoint':'http://192.168.77.40:8000/onvif/device_service'}])
        self.assertEqual(discovery.parse_reply(body,'192.168.89.40',message,scope),[])
        self.assertEqual(discovery.parse_reply(body,'192.168.77.40','other-probe',scope),[])
        self.assertEqual(discovery.parse_reply(b'<!DOCTYPE foo>'+body,'192.168.77.40',message,scope),[])
    def test_get_stream_uris_does_not_accept_unrelated_destination(self):
        cam=Client({'onvif':'http://192.168.77.40:8000/onvif/device_service','onvif_user':'local','onvif_password':'secret'})
        profiles=ET.fromstring('<R><Profiles token="main"><VideoEncoderConfiguration><Width>2560</Width><Height>1920</Height></VideoEncoderConfiguration><PTZConfiguration/></Profiles><Profiles token="sub"><VideoEncoderConfiguration><Width>640</Width><Height>480</Height></VideoEncoderConfiguration></Profiles></R>')
        a=ET.fromstring('<R><Uri>rtsp://stale-credentials@192.168.77.40:554/live</Uri></R>')
        b=ET.fromstring('<R><Uri>rtsp://192.168.77.55:554/sub</Uri></R>')
        with patch.object(cam,'endpoints',return_value={'Media':'http://192.168.77.40:8000/onvif/media','PTZ':'http://192.168.77.40:8000/ptz'}), patch.object(cam,'call',side_effect=[profiles,a,b]):
            self.assertEqual(cam.streams(),{'main':'rtsp://192.168.77.40:554/live','sub':'','profile':'main','main_codec':'','sub_codec':''})

if __name__=='__main__': unittest.main(verbosity=2)
