# Third-party notices

Flow bundles the light browser build of **hls.js 1.7.3** for local playback.
It is distributed under the Apache License 2.0; see
[flow/hls.LICENSE](flow/hls.LICENSE) and [flow/hls.VERSION](flow/hls.VERSION).
The package was obtained from the official npm registry and its SHA-512
integrity verified when vendored. Upstream: https://github.com/video-dev/hls.js.

Python dependencies are installed separately as listed in `pyproject.toml`
and constrained by `requirements.lock`; their upstream licenses remain applicable.
yt-dlp, FFmpeg, rclone, Transmission, IINA and VLC are separate external programs
and are not bundled with this source repository or its GitHub source releases.

The optional macOS disk image includes the CPython runtime, application
dependencies and the PyInstaller bootloader. The bundle contains license
notices in Contents/Resources/Licenses. The test build uses CPython 3.13
from [python-build-standalone](https://github.com/astral-sh/python-build-standalone).
See the [PyInstaller license and bootloader exception](https://pyinstaller.org/en/stable/license.html).
