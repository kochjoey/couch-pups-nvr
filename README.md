# Couch Pups NVR

Watch your IP cameras in a browser, save video on your own server and review several cameras together on one timeline.

[Illustrated user manual](User-Manual.pdf) · [Installation](#installation) · [License](#license)

- Find ONVIF cameras on your network or add an RTSP stream.
- Group cameras into live monitors and control supported pan, tilt and zoom cameras.
- Record continuously, on a schedule or when a camera reports an event.
- Filter detections, protect clips from automatic deletion and export MP4s.

## Installation

**Preview for Debian 13.** The installer is in testing. There’s no published release yet. If you have a preview `.deb` file, use a fresh Debian 13 system with systemd on a trusted private network.

1. Open a root terminal in the download folder and install the package with `apt install ./couch-pups-nvr-*_all.deb`.
2. Run `couch-pups-nvr setup` and open the address it displays in your browser.
3. Run `couch-pups-nvr setup-code` in the same terminal. Enter the code within 15 minutes and create your administrator password.

The default LAN setup uses unencrypted HTTP. Keep the recorder off the public internet.

## First recording

Choose **Home → Add camera → Find cameras**. Test the stream, then choose a drive under **Admin settings → Storage** and a schedule under **Recording**. Play a completed clip in **Recordings** to check your setup.

For event-only recording, first check **Recordings → Events** to confirm your camera reports the detections you want.

<details>
<summary>Run the demo, build a package or work from source</summary>

### Try the demo

[Preview the demo timeline](web/guide/review.png)

Use a Linux machine with Python 3.11 or newer, FFmpeg 7 or newer (including ffprobe), libsodium and time zone data. On Debian 13, the runtime packages are `python3 ffmpeg libsodium23 tzdata`. The app uses the Python standard library.

From the project directory, run as an ordinary user.

```sh
python3 app.py --demo --data ./demo-data
```

In another terminal, use the same directory and account.

```sh
python3 app.py --data ./demo-data --setup-code
```

Open [the local recorder](http://127.0.0.1:8787), enter the one-time code and choose an administrator password. Each code expires after 15 minutes. Run the second command again to replace an expired code. The demo uses generated video. Stop it with Ctrl+C before starting a real recorder on the same port.

### Connect your cameras

Use a separate data directory outside the source tree. Replace the example private network with your camera subnet. Restrict it to individual camera addresses using comma-separated /32 entries if appropriate.

```sh
export NVR_CAMERA_SUBNETS=192.168.1.0/24
python3 app.py --data "$HOME/.local/share/couch-pups-nvr"
```

For the first sign-in, run the following in a second terminal.

```sh
python3 app.py --data "$HOME/.local/share/couch-pups-nvr" --setup-code
```

The server listens on loopback by default. For LAN access, set `NVR_BIND` to a specific private server address, `NVR_ALLOW_SUBNETS` to trusted viewer networks, and `NVR_TLS_CERT` and `NVR_TLS_KEY` to the certificate and key paths. Keep these files and the data directory private. Avoid exposing the recorder directly to the internet.

### Development

Run the Python tests from the project root.

```sh
python3 -m unittest discover -s tests -p 'test_*.py'
```

Browser tests also use Playwright for Python and a Chromium executable specified by `NVR_CHROMIUM`. Run them in an isolated test environment. `tests/capture_manual.py` regenerates the screenshots and PDF using demo feeds.

The [Debian packaging scripts](packaging/) are for testing on a separate Debian 13 system. Build with `python3 packaging/build.py releases`. Keep generated files outside version control.

### Updating

Before upgrading, save an encrypted backup on separate storage and verify it. Back up the private data directory and recording archive separately. An encrypted backup includes only locked clips from the active archive alongside your configuration and optional snapshots.

For a source installation, stop the recorder, update the code to the chosen version, and start it again with the same data directory and network settings. Check camera status and play a new recording. The app does not automatically install updates.

</details>

## License

The original Couch Pups NVR code and documentation are available under the [GNU General Public License, version 3 only](LICENSE) (SPDX identifier `GPL-3.0-only`). Distributed without warranty. Bundled third-party software retains its own [notices and licenses](THIRD_PARTY.md).
