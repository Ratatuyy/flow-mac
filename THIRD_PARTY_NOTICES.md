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

## Dictator

The menu's removal animation adapts the motion model and Metal shader from
[SettingsDust.swift](https://github.com/TelegramMessenger/Dictator/blob/main/Sources/AgentHarnessApp/Settings/SettingsDust.swift).
The completion mark takes inspiration from the rings and burst in
[DictatorHeroMotion.swift](https://github.com/TelegramMessenger/Dictator/blob/main/Sources/AgentHarnessApp/Loom/DictatorHeroMotion.swift).
Both are covered by the same MIT notice below.

The Flow progress indicator and Flow Skip particle effects adapt
[SettingsGrains.swift](https://github.com/TelegramMessenger/Dictator/blob/f780baafd3a8a3a650ea7763d68de0058f640b03/Sources/AgentHarnessApp/Settings/SettingsGrains.swift)
and [DictatorGrainProgressView.swift](https://github.com/TelegramMessenger/Dictator/blob/f780baafd3a8a3a650ea7763d68de0058f640b03/Sources/AgentHarnessApp/Loom/DictatorGrainProgressView.swift).
Copyright (c) 2026 Telegram Messenger LLP. The [MIT license](flow/Dictator.LICENSE)
is included in Flow and in the IINA plugin archive. Flow uses AppKit and Metal
for the menu, and a Canvas implementation with glyph collisions in IINA.

## SponsorBlock

Flow Skip optionally uses [SponsorBlock](https://sponsor.ajay.app/) segment data
under [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/).
The app filters categories, merges intervals, labels chapters and shifts timestamps
when editing. The same license applies to the adapted segment data.
See the [database and API terms](https://github.com/ajayyy/SponsorBlock/wiki/Database-and-API-License).
The app and the IINA extension do not bundle a copy of the database.
