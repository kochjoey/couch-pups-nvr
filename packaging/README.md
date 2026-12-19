# Couch Pups NVR

On a new recorder, run `couch-pups-nvr setup` in the private root console to configure your trusted LAN. Open the displayed address. Run `couch-pups-nvr setup-code` in that console and enter the code on the login page within 15 minutes. Choose and confirm your admin password. Keep your login in a password manager. The setup command cannot recover an existing password.

Use a trusted private network. HTTP exposes cookies and media. Keep this service off the public internet. Preserve the private service directory when upgrading. The in-app manual includes camera setup, storage, recovery and diagnostics.

## App updates

The recorder checks GitHub daily for signed updates. No GitHub account or setup is needed. Open **Admin settings → App updates** to pause checks, check now or approve an upgrade. The administrator bell links to this panel.

For offline updates, download the signed .cpupdate file linked in the project README on a connected computer. Transfer it to a computer on the recorder’s LAN and choose **Upload update**. Review the verified version and confirm within 15 minutes. No internet connection is needed on the recorder. Updates requiring additional Debian packages need separate maintenance.

Installing saves a local configuration backup, interrupts recording and signs everyone out. Sign back in and check the installed version and recording count. Keep a separate backup of the system and private data. A configuration backup cannot reverse a package change.

The updater checks the signature with the embedded public key and verifies the package hash, identity and version before installing. If other packages need changes, handle those separately. For a failed install, check the systemd journal for couch-pups-update@* and couch-pups-nvr.service, then inspect dpkg status before retrying.
