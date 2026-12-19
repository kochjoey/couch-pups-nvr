"""Prepare the service directory. Only the first-run browser flow creates an owner."""
import os
from pathlib import Path


def initialize(root):
    state=root/'state'
    state.mkdir(mode=0o700,exist_ok=True)
    password=root/'admin-password'
    if state.is_symlink() or password.is_symlink():
        raise SystemExit('Check the private installation directory.')
    if password.exists() or (state/'users.json').exists() or (state/'.setup-pending').exists(): return
    if any(state.iterdir()):
        raise SystemExit('Missing administrator credentials. Restore the original private state.')


if __name__=='__main__':
    os.umask(0o077)
    initialize(Path('/var/lib/couch-pups-nvr'))
