<p align="center">
  <img src="docs/banner.svg" alt="Couch Pups NVR — Self-hosted video recorder" width="100%">
</p>

<p align="center">
  <strong><a href="https://github.com/kochjoey/couch-pups-nvr/raw/refs/heads/main/downloads/couch-pups-nvr.deb">Download for Debian 13</a></strong>
  &nbsp; · &nbsp; <a href="#installation">Installation</a>
  &nbsp; · &nbsp; <a href="User-Manual.pdf">User manual</a>
  &nbsp; · &nbsp; <a href="LICENSE">GPLv3</a>
</p>

Watch your IP cameras in a browser and keep your recordings on your own server. Review the same moment from several angles, jump to a pet detection or export a clip to share.

| | |
| --- | --- |
| **Live view** | Discover ONVIF cameras or add RTSP streams. Group cameras into monitors and switch between rooms. |
| **Recording** | Record continuously, set a weekly schedule or record only when your camera reports an event. |
| **Playback** | Follow motion, pets, people and vehicles on a shared timeline. Filter events, lock clips or export MP4s. |

## Installation

Use a fresh **Debian 13** system with systemd and internet access for dependencies. Keep the recorder on a trusted private network. The default setup uses unencrypted HTTP.

1. [Download Couch Pups NVR](https://github.com/kochjoey/couch-pups-nvr/raw/refs/heads/main/downloads/couch-pups-nvr.deb) to the recorder.
2. Open a root terminal in the download folder and run

   ```sh
   apt install ./couch-pups-nvr.deb
   couch-pups-nvr setup
   ```

3. Open the address shown in the terminal. Run `couch-pups-nvr setup-code` in the same terminal and enter the code in your browser. Each code expires after 15 minutes.

## Your first recording

1. Choose **Home → Add camera → Find cameras** and test your stream.
2. In **Admin settings**, choose a drive under **Storage** and a schedule under **Recording**.
3. Once a clip finishes, open **Recordings → Video → Latest** to check playback.

For event-only recording, first check **Recordings → Events** to confirm your camera reports the detections you want.

[Read the illustrated user manual](User-Manual.pdf) for monitor layouts, playback, backups and troubleshooting.

## App updates

The recorder checks for signed updates daily and notifies administrators through the bell. No GitHub account or setup is needed. Open **Admin settings → App updates** to check now, pause daily checks or install an update.

**Offline recorder**

[Download the signed update](https://github.com/kochjoey/couch-pups-nvr/raw/refs/heads/main/downloads/couch-pups-nvr.cpupdate) on an internet-connected computer. Transfer the `.cpupdate` file to a computer on the recorder’s network. Choose **Admin settings → App updates → Upload update**, select the file and review the verified version. The recorder can stay offline. Turn off daily checks if needed.

Installation saves a configuration backup, restarts the recorder and signs everyone out. Expect a short recording gap. The app reconnects and opens sign-in. Sign back in and check **Recording**.

<details>
<summary><strong>Build from source and run tests</strong></summary>

On Debian 13, install Python 3.11 or newer, FFmpeg 7 or newer, libsodium23, tzdata, OpenSSL and dpkg. Run these commands in the project folder.

```sh
python3 -m unittest discover -s tests -p 'test_*.py'
python3 packaging/build.py releases
```

The build creates a Debian package, a source archive and checksums in `releases/`.

</details>

<details>
<summary><strong>Prepare a signed update</strong></summary>

For maintainers, increase `VERSION` in `updater.py`, test the build and sign it with the project's Ed25519 key. Keep that key outside the repository and installation. The build checks the signature against the embedded public key. Publish all three download files together with the matching source on main.

```sh
python3 packaging/build.py releases --sign-key /private/path/release.key
(cd releases && sha256sum --check SHA256SUMS)
cp "releases/couch-pups-nvr-$(python3 -c 'import updater; print(updater.VERSION)')_all.deb" downloads/couch-pups-nvr.deb
cp releases/update.json downloads/update.json
cp "releases/couch-pups-nvr-$(python3 -c 'import updater; print(updater.VERSION)').cpupdate" downloads/couch-pups-nvr.cpupdate
```

Unsigned development builds do not provide an update feed. Keep the original installer and the previous version available for recovery.

</details>

## License

Couch Pups NVR is licensed under [GNU GPL version 3 only](LICENSE). See [third-party notices](THIRD_PARTY.md) for bundled libraries.
