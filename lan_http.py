"""Opt-in private HTTP mode. Digest and encrypted form bodies do not authenticate
the server to the viewer. Only HTTPS also protects against active interception.
"""
import base64
import ctypes
import hashlib
import hmac
import json
import re
import secrets
import threading
import time
import urllib.request
from collections import OrderedDict
from pathlib import Path

REALM = 'Couch Pups NVR'


def sha256(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


class Digest:
    """RFC 7616 SHA-256 with qop=auth. Allow reordered concurrent HLS requests."""
    def __init__(self, password, accounts=None):
        self.accounts = accounts
        self.ha1 = None if accounts else sha256(f'admin:{REALM}:{password}')
        self.key = secrets.token_bytes(32)
        self.windows = OrderedDict()
        self.lock = threading.Lock()

    def sign(self, ip, token):
        return hmac.digest(self.key, f'{ip}:{token}'.encode(), 'sha256').hex()

    def challenge(self, ip, stale=False):
        token = f'{int(time.monotonic()):016x}{secrets.token_hex(16)}'
        nonce = token + self.sign(ip, token)
        return (f'Digest realm="{REALM}", nonce="{nonce}", algorithm=SHA-256, '
                'qop="auth", charset=UTF-8' + (', stale=true' if stale else ''))

    def verify(self, ip, method, path, header):
        principal, stale = self.authenticate(ip, method, path, header)
        return bool(principal), stale

    def authenticate(self, ip, method, path, header):
        scheme, _, data = header.partition(' ')
        if scheme.lower() != 'digest' or len(data) > 8192:
            return False, False
        try:
            fields = urllib.request.parse_keqv_list(urllib.request.parse_http_list(data))
            name = fields['username']
            user = self.accounts.lookup(name) if self.accounts else (('admin', self.ha1) if name == 'admin' else None)
            if (not user or fields['realm'] != REALM
                    or fields['uri'] != path or fields['algorithm'].upper() != 'SHA-256'
                    or fields['qop'] != 'auth'):
                return False, False
            nonce, nc, client = fields['nonce'], fields['nc'], fields['cnonce']
            if (not re.fullmatch('[0-9a-f]{112}', nonce)
                    or not re.fullmatch('[0-9A-Fa-f]{8}', nc) or not int(nc,16)
                    or not 1 <= len(client) <= 256):
                return False, False
            ha2 = sha256(f'{method}:{path}')
            expected = sha256(f'{user[1]}:{nonce}:{nc}:{client}:auth:{ha2}')
            if not hmac.compare_digest(expected, fields['response']):
                return False, False
        except (KeyError, ValueError, TypeError):
            return False, False
        if (not hmac.compare_digest(nonce[48:], self.sign(ip, nonce[:48]))
                or time.monotonic()-int(nonce[:16],16) >= 3600):
            return False, True
        counter = int(nc, 16)
        with self.lock:
            # Only signed, password-verified challenges allocate replay state.
            now = time.monotonic()
            while self.windows and next(iter(self.windows.values()))[0] <= now:
                self.windows.popitem(last=False)
            if nonce not in self.windows and len(self.windows) >= 2048:
                return False, False
            expires, highest, mask = self.windows.get(nonce, (now+3600, 0, 0))
            if counter > highest:
                mask = (mask << min(counter-highest, 256)) & ((1 << 256)-1)
                highest = counter
            offset = highest-counter
            if offset >= 256 or mask & (1 << offset):
                return False, False
            self.windows[nonce] = expires, highest, mask | (1 << offset)
        return (name, user), False


def decode(value, length=None):
    if not isinstance(value, str):
        raise ValueError()
    raw = base64.b64decode(value, validate=True)
    if length is not None and len(raw) != length:
        raise ValueError()
    return raw


class FormBoxes:
    """One single-use NaCl box keypair per POST. Never fall back to cleartext."""
    def __init__(self):
        runtime = Path.home()/'.local/opt/couch-pups-nvr/usr/lib/x86_64-linux-gnu/libsodium.so.23'
        lib = ctypes.CDLL(str(runtime) if runtime.is_file() else 'libsodium.so.23')
        ptr = ctypes.c_void_p
        lib.crypto_box_keypair.argtypes = [ptr, ptr]
        lib.crypto_box_open_easy.argtypes = [ptr, ptr, ctypes.c_ulonglong, ptr, ptr, ptr]
        if lib.sodium_init() < 0:
            raise RuntimeError('libsodium unavailable')
        self.lib = lib
        self.keys = OrderedDict()
        self.lock = threading.Lock()

    def issue(self, ip):
        public, private = ctypes.create_string_buffer(32), ctypes.create_string_buffer(32)
        if self.lib.crypto_box_keypair(public, private):
            raise RuntimeError('Cannot generate form key')
        key = base64.b64encode(public.raw).decode('ascii')
        with self.lock:
            now = time.monotonic()
            while self.keys and (len(self.keys) >= 128 or next(iter(self.keys.values()))[0] <= now):
                self.keys.popitem(last=False)
            self.keys[key] = now+60, ip, private
        return {'key':key}

    def open(self, ip, path, envelope):
        key = envelope.get('key')
        if not isinstance(key, str):
            raise ValueError()
        with self.lock:
            expires, peer, private = self.keys.pop(key, (0,None,None))
        if ip != peer or expires <= time.monotonic():
            raise ValueError()
        client = decode(envelope.get('client'),32)
        nonce = decode(envelope.get('nonce'),24)
        cipher = decode(envelope.get('box'))
        if not 16 < len(cipher) <= 16500:
            raise ValueError()
        data = ctypes.create_string_buffer(len(cipher)-16)
        if self.lib.crypto_box_open_easy(data, cipher, len(cipher), nonce, client, private):
            raise ValueError()
        fields = json.loads(data.raw)
        if not isinstance(fields,dict) or fields.get('path') != path or not isinstance(fields.get('body'),dict):
            raise ValueError()
        return fields['body']
