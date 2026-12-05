<p align="center"><img src="assets/xload.png" width="96" alt="Xload logo"></p>

# Xload for Mac

Free, open source download manager for macOS, built for slow and unstable internet. It downloads each file over many connections at the same time and resumes exactly where it stopped.

**[Developed by Datix AI](https://datixai.com)**

## Features

- **Many connections per file** (up to 32), with dynamic splitting so no connection sits idle
- **Pause and resume** at any time, even after a crash, power cut or restart
- **Live progress window** for every download: total size, downloaded, speed, time left, and a table of every connection with its own speed and status
- **Safe for huge files** (100 GB and more): data is forced to disk every 2 seconds, the server file version is checked on resume, every byte range is checked, free space and FAT32 limits are checked before starting
- **Queue and scheduler**: start at night, stop in the morning, then sleep or shut down
- **Speed limiter** for all downloads and per file
- **Browser capture** for Chrome, Edge, Brave, Opera, Vivaldi and Firefox, plus right-click "Download with Xload"
- **Clipboard watcher**, batch download (`file[001-100].jpg`), site link grabber, video grabber (with yt-dlp)
- **Checksum check** (SHA-256 or MD5)

## Install

1. Download `Xload-mac-arm64.dmg` from the [Releases page](https://github.com/datixai/xload-mac/releases).
2. Open it and drag **Xload** into **Applications**.
3. The first time, **right-click Xload and choose Open**, then click **Open**. macOS asks this once because the app is not signed with a paid Apple developer certificate. If macOS still blocks it, run:

```sh
xattr -dr com.apple.quarantine /Applications/Xload.app
```

The release build is for Apple Silicon Macs (M1 and newer). On an Intel Mac, run it from source:

```sh
python3 -m pip install -r requirements.txt
python3 -m xload
```

(Use Python from python.org, which includes Tk.)

## Browser capture

1. In Xload, open **Options > Browser** and click **Open extension folder** (it is `~/Library/Application Support/Xload/extension`).
2. Chrome, Edge, Brave: open the extensions page, turn on **Developer mode**, click **Load unpacked** and choose that folder.
3. Firefox: open `about:debugging`, click **This Firefox**, then **Load Temporary Add-on** and pick `manifest.json`.

Safari is not supported yet. Copying a link also works: Xload watches the clipboard for download links.

## Build it yourself

```sh
python3 -m pip install -r requirements.txt pyinstaller
sh packaging/build_mac.sh    # makes dist/Xload.app and dist/Xload-mac-<arch>.dmg
```

Every push is tested and built automatically on a Mac by GitHub Actions (see `.github/workflows/build.yml`).

Settings and the download list are kept in `~/Library/Application Support/Xload`.

## Xload on every platform

| Platform | Repository | Download |
|---|---|---|
| Windows 10 and 11 | [datixai/xload](https://github.com/datixai/xload) | Xload.exe |
| macOS (Apple Silicon) | [datixai/xload-mac](https://github.com/datixai/xload-mac) | Xload-mac.dmg |
| Linux (Ubuntu, Debian, Mint, Fedora, Arch...) | [datixai/xload-linux](https://github.com/datixai/xload-linux) | .deb or .tar.gz |
| Android 10 and newer | [datixai/xload-android](https://github.com/datixai/xload-android) | Xload.apk |

All versions are free and open source (MIT licence): no ads, no pop-ups, no tracking, no paid version.

---

**[Developed by Datix AI](https://datixai.com)**. Free and open source under the [MIT licence](LICENSE).
