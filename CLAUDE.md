# Xload for Mac (Datix AI)

Context file for Claude on any PC. Read this first. Update "Status", "Next steps" and the "Progress log" at the end of every work session.

## What the project is
macOS version of Xload, the free multi-connection download manager.
Part of the Xload family: Windows (datixai/xload), Mac (this), Linux (datixai/xload-linux), Android (datixai/xload-android). Own Datix AI product, free and open source (MIT), public on GitHub.

## Status (2026-12-06)
- Done: first release, built and tested by GitHub Actions on every push; release files are published on tags (v*).
- Waiting on: users' feedback.

## Key decisions
1. Free and open source (MIT). No ads, no pop-ups, no tracking, no paid tier.
2. Every app shows "Developed by Datix AI", which opens https://datixai.com when clicked.
3. Builds run on GitHub Actions.

## Folder structure
```
xload/        shared Python package
extension/    browser extension (Chromium and Firefox)
packaging/    build_mac.sh (.app and .dmg)
tests/        smoke_test.py
.github/workflows/build.yml
```

## How to set up and run
- From source: python3 -m pip install -r requirements.txt; python3 -m xload (python.org Python with Tk)
- Build: sh packaging/build_mac.sh on a Mac. CI builds on macos-latest (Apple Silicon).
- Data: ~/Library/Application Support/Xload

## Known problems / risks
- Not signed or notarized (needs a paid Apple developer account), so users right-click > Open the first time.
- No menu bar icon yet (pystray needs the main thread on macOS); the Dock icon is used.
- Release build is Apple Silicon only; Intel Macs run from source.
- Never tested on a real Mac by us, only on GitHub's Mac runners.

## Next steps
1. Intel (x86_64) build.
2. Menu bar icon.
3. Safari support.

## Rules for this project
- No em or en dashes anywhere.
- Keep this project's files only in this folder.
- Git: commit as the local identity, no Claude attribution, ask before every push.
- Keep the "Developed by Datix AI" credit linked to https://datixai.com.
- The Python package xload/ is shared with the Windows repo (datixai/xload). Change it there first, run tests/smoke_test.py, then copy it here.

## Progress log
- 2026-12-06: Project created from the Windows Xload core made cross-platform; packaging and CI added; pushed to GitHub (public).
- 2026-12-06: v1.1.0 released. Privacy pass: removed location, PC and local folder notes from this file; no keys, tokens or user paths in the repo.
- 2026-12-06: Security audit (docs/security in datixai/xload). Fixed local bridge Host check (DNS rebinding) and file name cleaning (path traversal). Next: release v1.1.1.
