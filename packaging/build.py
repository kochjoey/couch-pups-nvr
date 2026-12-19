"""Build an installable Debian package, a clean source archive and an optional offline kit."""
import argparse
import hashlib
import json
import runpy
from pathlib import Path
import shutil
import subprocess
import tempfile

HERE=Path(__file__).resolve().parent
BASE=HERE.parent
NAME='couch-pups-nvr'
UPDATER=runpy.run_path(str(BASE/'updater.py'))
VERSION=UPDATER['VERSION']
STEM=NAME+'-'+VERSION
CODE='app.py updater.py updates.py accounts.py archive_store.py clip_timing.py discovery.py detection.py fragments.py lan_http.py media.py onvif.py operations.py portable.py recovery.py video_export.py'.split()
WEB='app.css app.js diagnostics.js direct.js favicon.svg forms.js hls-LICENSE.txt hls.min.js index.html login.html login.js nacl-fast.min.js playback.js settings.js tweetnacl-LICENSE.txt'.split()
WEB+=['manual.html','manual.css','manual.js']+['guide/'+f.name for f in sorted((BASE/'web/guide').glob('*.png'))]
SCRIPTS='preinst postinst prerm postrm'.split()
UNITS=['couch-pups-update.socket','couch-pups-update@.service']
EXTRA=UNITS+'build.py couch-pups-nvr couch-pups-nvr.service initialize.py install.sh network.conf README.md'.split()+SCRIPTS


def copy(src,dest,mode=0o644):
    if not src.is_file() or src.is_symlink(): raise ValueError(str(src))
    dest.parent.mkdir(parents=True,exist_ok=True)
    shutil.copyfile(src,dest)
    dest.chmod(mode)


def digest(file):
    with file.open('rb') as f: return hashlib.file_digest(f,'sha256').hexdigest()


def sums(root,files):
    (root/'SHA256SUMS').write_text(''.join(f'{digest(f)}  {f.relative_to(root)}\n' for f in sorted(files)))


def archive(folder,out):
    subprocess.run(['tar','--sort=name','--owner=0','--group=0','--numeric-owner','--mtime=2026-12-18 00:00 UTC',
                    '-czf',out,'-C',folder.parent,folder.name],check=True)


def build(tmp,out,offline,sign_key=None):
    pkg=tmp/'pkg'
    src=tmp/(STEM+'-source')
    lib=pkg/'usr/lib'/NAME
    for f in CODE+['web/'+w for w in WEB]:
        copy(BASE/f,lib/f)
        copy(BASE/f,src/f)
    for f in EXTRA: copy(HERE/f,src/'packaging'/f)
    for doc in ['README.md','LICENSE','THIRD_PARTY.md','User-Manual.pdf']:
        copy(BASE/doc,src/doc)
    copy(BASE/'LICENSE',pkg/'usr/share/doc'/NAME/'copyright')
    copy(BASE/'THIRD_PARTY.md',pkg/'usr/share/doc'/NAME/'THIRD_PARTY.md')
    for t in (BASE/'tests').glob('test_*.py'):
        copy(t,src/'tests'/t.name)
    copy(BASE/'.gitignore',src/'.gitignore')
    copy(BASE/'docs/banner.svg',src/'docs/banner.svg')
    copy(HERE/'initialize.py',lib/'initialize.py')
    copy(HERE/NAME,pkg/'usr/bin'/NAME,0o755)
    copy(HERE/(NAME+'.service'),pkg/'usr/lib/systemd/system'/(NAME+'.service'))
    for unit in UNITS: copy(HERE/unit,pkg/'usr/lib/systemd/system'/unit)
    copy(HERE/'README.md',pkg/'usr/share/doc'/NAME/'README.md')
    copy(HERE/'network.conf',pkg/'etc'/NAME/'network.conf')
    control=pkg/'DEBIAN'
    for f in SCRIPTS: copy(HERE/f,control/f,0o755)
    (control/'conffiles').write_text('/etc/couch-pups-nvr/network.conf\n')
    (control/'control').write_text(f"""Package: {NAME}
Version: {VERSION}
Architecture: all
Maintainer: Couch Pups NVR <admin@localhost.invalid>
Section: video
Priority: optional
Depends: python3 (>= 3.11), ffmpeg (>= 7), libsodium23, tzdata, passwd, systemd, hostname, util-linux, ca-certificates, openssl, apt
Description: Local camera monitor and network video recorder
 Browser-based live monitoring, camera control, recording and playback.
""")
    deb=out/(STEM+'_all.deb')
    subprocess.run(['dpkg-deb','--root-owner-group','--build',pkg,deb],check=True)
    outputs=[deb,out/(src.name+'.tar.gz')]
    archive(src,outputs[1])
    if offline:
        kit=tmp/(STEM+'-debian13-amd64')
        pool=kit/'pool'
        copy(HERE/'README.md',kit/'README.md')
        copy(HERE/'install.sh',kit/'install.sh',0o755)
        copy(outputs[1],kit/outputs[1].name)
        copy(deb,pool/(NAME+'.deb'))
        for row in (offline/'urls').read_text().splitlines():
            url,file,size,sha=row.split()
            path=offline/'debs'/file
            if Path(file).name!=file or path.stat().st_size!=int(size) or 'SHA256:'+digest(path)!=sha:
                raise ValueError('Bad dependency '+file)
            copy(path,pool/(file.split('_')[0]+'.deb'))
        with (kit/'Packages').open('w') as index:
            for f in sorted(pool.iterdir()):
                info=subprocess.check_output(['dpkg-deb','--field',f],text=True)
                index.write(info.rstrip()+'\n')
                index.write(f'Filename: ./{f.name}\nSize: {f.stat().st_size}\nSHA256: {digest(f)}\n\n')
        sums(kit,[p for p in kit.rglob('*') if p.is_file()])
        outputs.append(out/(kit.name+'.tar.gz'))
        archive(kit,outputs[-1])
    bundle=out/(STEM+'.cpupdate')
    bundle.unlink(missing_ok=True)
    (out/'update.json').unlink(missing_ok=True)
    if sign_key:
        sha=digest(deb)
        message=tmp/'message'
        message.write_text(f'{NAME}\n{VERSION}\n{sha}\n')
        signature=subprocess.check_output(['openssl','pkeyutl','-sign','-rawin','-inkey',sign_key,'-in',message])
        if len(signature)!=64: raise ValueError('Use an Ed25519 signing key.')
        metadata=json.dumps(dict(version=VERSION,sha256=sha,signature=signature.hex()))+'\n'
        # A wrong release key must never produce an unusable update feed.
        UPDATER['manifest'](metadata,tmp)
        info=out/'update.json'
        info.write_text(metadata)
        if len(metadata.encode())>4096 or deb.stat().st_size>UPDATER['MAX_PACKAGE']:
            raise ValueError('Update exceeds recorder size limit.')
        with bundle.open('wb') as stream,deb.open('rb') as package:
            stream.write(metadata.encode())
            shutil.copyfileobj(package,stream)
        outputs.extend([info,bundle])
    sums(out,outputs)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output',type=Path)
    parser.add_argument('--offline',type=Path,help='Directory with urls and verified debs/')
    parser.add_argument('--sign-key',type=Path,help='Offline Ed25519 key for a signed GitHub update')
    args=parser.parse_args()
    args.output.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        build(Path(tmp),args.output.resolve(),args.offline,args.sign_key)
