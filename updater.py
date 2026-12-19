"""Isolated Debian update helper. Only a locally trusted signer can supply code."""
import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile

NAME='couch-pups-nvr'
VERSION='2026.12.19-2'
SOCKET='/run/couch-pups-update.sock'
LOCK=Path('/run/couch-pups-update.lock')
SOURCE='/kochjoey/couch-pups-nvr/main/downloads/'
PUBLIC_KEY="""-----BEGIN PUBLIC KEY-----
MCowBQYDK2VwAyEArVG9hIxbxi1wr8ZXh0TcfRsLKQRWKdO2DZ+nU954CJk=
-----END PUBLIC KEY-----
"""
VERSION_RE=r'[0-9]{4}\.[0-9]{2}\.[0-9]{2}-[1-9][0-9]{0,5}'


class UpdateError(Exception):
    pass


def fetch(file,limit):
    # Anonymous downloads from one fixed HTTPS origin. Never follow redirects.
    conn=http.client.HTTPSConnection('raw.githubusercontent.com',timeout=12)
    try:
        conn.request('GET',SOURCE+file,headers={'User-Agent':NAME})
        response=conn.getresponse()
        if response.status==404:
            raise UpdateError('The signed update is unavailable on GitHub. Try again later.')
        if response.status!=200: raise UpdateError('GitHub is unavailable. Try again later.')
        data=response.read(limit+1)
        if not data or len(data)>limit: raise UpdateError('Invalid download size.')
        return data
    except (OSError,http.client.HTTPException):
        raise UpdateError('Could not reach GitHub. Check the connection and try again.') from None
    finally:
        conn.close()


def manifest(data,tmp):
    try:
        doc=json.loads(data)
        version,sha,sig=doc['version'],doc['sha256'],doc['signature']
        if not (re.fullmatch(VERSION_RE,version) and re.fullmatch('[0-9a-f]{64}',sha)
                and re.fullmatch('[0-9a-f]{128}',sig)): raise ValueError()
    except (KeyError,TypeError,ValueError,RecursionError):
        raise UpdateError('Invalid update information.') from None
    (tmp/'key').write_text(PUBLIC_KEY)
    (tmp/'signature').write_bytes(bytes.fromhex(sig))
    (tmp/'message').write_text(f'{NAME}\n{version}\n{sha}\n')
    verify=subprocess.run(['openssl','pkeyutl','-verify','-pubin','-inkey',tmp/'key','-rawin',
                           '-in',tmp/'message','-sigfile',tmp/'signature'],capture_output=True)
    if verify.returncode: raise UpdateError('Could not verify the update signature. Installation blocked.')
    return version,sha


def installed():
    result=subprocess.check_output(['dpkg-query','-W','-f=${Status} ${Version}',NAME],text=True)
    if result!='install ok installed '+VERSION:
        raise UpdateError('Check the installed package and restart the recorder before updating.')


def install_deb(deb):
    installed()
    # Never upgrade other packages, remove packages or change network.conf.
    plan=subprocess.run(['apt-get','-s','--no-remove','--no-install-recommends','install',deb],
                        capture_output=True,text=True,env=dict(os.environ,LC_ALL='C'))
    changes=[line.split()[1] for line in plan.stdout.splitlines() if line.startswith(('Inst ','Conf ','Remv '))]
    if plan.returncode or set(changes)!={NAME}:
        raise UpdateError('This upgrade needs manual package maintenance. Check dependencies on the recorder.')
    subprocess.run(['dpkg','--force-confold','--install',deb],check=True,stdin=subprocess.DEVNULL,umask=0o022)
    subprocess.run(['systemctl','is-active','--quiet',NAME+'.service'],check=True)


def handle(request,lock_path=LOCK,pilot_install=None):
    if request!='check' and not re.fullmatch('install '+VERSION_RE+' [0-9a-f]{64}',request):
        raise UpdateError('Invalid update action.')
    with lock_path.open('a') as lock, tempfile.TemporaryDirectory() as work:
        try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError: raise UpdateError('Another update is running.') from None
        tmp=Path(work)
        version,sha=manifest(fetch('update.json',4096),tmp)
        newer=subprocess.run(['dpkg','--compare-versions',version,'gt',VERSION]).returncode==0
        if request=='check': return dict(available=version if newer else '',digest=sha if newer else '')
        if not newer or request!='install '+version+' '+sha:
            raise UpdateError('The download changed. Check for updates again.')
        package=fetch(NAME+'.deb',32*1024*1024)
        if hashlib.sha256(package).hexdigest()!=sha:
            raise UpdateError('Package verification failed. Check for updates again.')
        deb=tmp/(NAME+'.deb')
        deb.write_bytes(package)
        for field,value in [('Package',NAME),('Version',version),('Architecture','all')]:
            if subprocess.check_output(['dpkg-deb','-f',deb,field],text=True).strip()!=value:
                raise UpdateError('Unexpected package identity.')
        if pilot_install is None: install_deb(deb)
        else: pilot_install(deb,version)
        return dict(installed=version)


def serve():
    # systemd passes one accepted Unix connection on stdin. No user paths,
    # commands, credentials or package bytes are accepted from the web app.
    with socket.socket(fileno=0) as conn:
        conn.settimeout(5)
        try:
            with conn.makefile('rb') as stream:
                line=stream.readline(120)
            if not line.endswith(b'\n'): return
            result=handle(line[:-1].decode('ascii'))
        except UpdateError as e: result=dict(error=str(e))
        except Exception: result=dict(error='Update failed. Check the recorder package and system log.')
        try: conn.sendall(json.dumps(result).encode()+b'\n')
        except OSError: pass  # A successful install restarts the caller.


if __name__=='__main__':
    os.umask(0o077)
    if sys.argv[1:]==['serve'] and os.geteuid()==0: serve()
    else: raise SystemExit('This helper runs through the updater socket.')
