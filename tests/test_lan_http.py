"""SHA-256 Digest checks and one-use form validation with fixture credentials."""
import base64
import ctypes
import hashlib
import json
import secrets
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.request import parse_http_list,parse_keqv_list

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from accounts import Sessions, Accounts, AccountError
from lan_http import Digest,FormBoxes,REALM

PEER='192.168.77.15'
PW='synthetic-pilot-only'
PATH='/api/status'

class SessionTests(unittest.TestCase):
    def test_session_expiry_and_revoke(self):
        import tempfile
        with tempfile.TemporaryDirectory() as root:
            sessions=Sessions(Accounts(Path(root),PW))
            token=sessions.create(PEER,'admin',PW)
            self.assertFalse(sessions.lookup('192.168.77.16',token))
            self.assertEqual(sessions.lookup(PEER,token)[0],'admin')
            sessions.end(token)
            self.assertFalse(sessions.lookup(PEER,token))
            token=sessions.create(PEER,'admin',PW)
            with patch('accounts.time.monotonic',return_value=2**50):
                self.assertFalse(sessions.lookup(PEER,token))
            token=sessions.create(PEER,'admin',PW)
            sessions.revoke('admin')
            self.assertFalse(sessions.lookup(PEER,token))
            for _ in range(8): self.assertIsNone(sessions.create(PEER,'admin','wrong'))
            with self.assertRaises(AccountError): sessions.create(PEER,'admin',PW)
            with patch('accounts.time.monotonic',return_value=2**50):
                self.assertTrue(sessions.create(PEER,'admin',PW))

class DigestTests(unittest.TestCase):
    def setUp(self):
        self.auth=Digest(PW)
        header=self.auth.challenge(PEER)
        self.assertTrue(header.startswith('Digest '))
        self.nonce=parse_keqv_list(parse_http_list(header[7:]))['nonce']

    def response(self,n,password=PW):
        def digest(text):return hashlib.sha256(text.encode()).hexdigest()
        ha1=digest(f'admin:{REALM}:{password}')
        ha2=digest('GET:'+PATH)
        value=digest(f'{ha1}:{self.nonce}:{n:08x}:test:auth:{ha2}')
        return (f'Digest username="admin", realm="{REALM}", nonce="{self.nonce}", '
                f'uri="{PATH}", algorithm=SHA-256, response="{value}", '
                f'qop=auth, nc={n:08x}, cnonce="test"')

    def test_parallel_requests_and_replay(self):
        for n in (3,1,2,4):
            self.assertEqual(self.auth.verify(PEER,'GET',PATH,self.response(n)),(True,False))
        self.assertEqual(self.auth.verify(PEER,'GET',PATH,self.response(2)),(False,False))

    def test_request_binding_and_expiry(self):
        for ip,method,path,header in [
            (PEER,'GET',PATH,self.response(1,'wrong-password')),
            (PEER,'GET',PATH,'Basic abc'),
            (PEER,'POST',PATH,self.response(1)),
            (PEER,'GET',PATH+'?query',self.response(1)),
            ('192.168.77.14','GET',PATH,self.response(1))]:
            self.assertFalse(self.auth.verify(ip,method,path,header)[0])
        with patch('lan_http.time.monotonic',return_value=2**50):
            self.assertEqual(self.auth.verify(PEER,'GET',PATH,self.response(1)),(False,True))

class FormTests(unittest.TestCase):
    def setUp(self):
        self.boxes=FormBoxes()
        self.path='/api/camera-streams'
        self.fields={'onvif_password':'only-for-the-fixture'}
    def seal(self):
        key=self.boxes.issue(PEER)['key']
        lib=self.boxes.lib
        ptr=ctypes.c_void_p
        lib.crypto_box_easy.argtypes=[ptr,ptr,ctypes.c_ulonglong,ptr,ptr,ptr]
        client,private=ctypes.create_string_buffer(32),ctypes.create_string_buffer(32)
        self.assertEqual(lib.crypto_box_keypair(client,private),0)
        body=json.dumps({'path':self.path,'body':self.fields}).encode()
        nonce=secrets.token_bytes(24)
        cipher=ctypes.create_string_buffer(len(body)+16)
        self.assertEqual(lib.crypto_box_easy(cipher,body,len(body),nonce,base64.b64decode(key),private),0)
        def enc(value):return base64.b64encode(value).decode()
        return dict(key=key,client=enc(client.raw),nonce=enc(nonce),box=enc(cipher.raw))
    def test_form_one_use(self):
        sealed=self.seal()
        self.assertNotIn(self.fields['onvif_password'],str(sealed))
        self.assertEqual(self.boxes.open(PEER,self.path,sealed),self.fields)
        with self.assertRaises(ValueError):self.boxes.open(PEER,self.path,sealed)
    def test_reject_wrong_path_plaintext_and_tampering(self):
        with self.assertRaises(ValueError):self.boxes.open(PEER,self.path,self.fields)
        with self.assertRaises(ValueError):self.boxes.open(PEER,PATH,self.seal())
        sealed=self.seal()
        sealed['box']=base64.b64encode(bytes(90)).decode()
        with self.assertRaises(ValueError):self.boxes.open(PEER,self.path,sealed)
