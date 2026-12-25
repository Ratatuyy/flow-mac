<h1 align="center"><img src="flow/mark.svg" width="40" align="absmiddle" alt=""> Flow 1.21.3</h1>
<p align="center"><a href="README.md">Русский</a>　·　<strong>English</strong></p>

<p align="center">
  <strong>Download, transfer and watch videos from the macOS menu bar and Terminal</strong><br>
  Queue links and files together. Save them to your Mac, an external drive or Google Drive.
</p>

<p align="center">
  <a href="#install">Install</a>　·　<a href="#your-first-download">First download</a>　·　<a href="flow/help-en.md">User guide</a>　·　<a href="https://github.com/Ratatuyy/flow-mac/releases">Releases</a>
</p>

<p align="center">
  <a href="docs/demo/menu-en.png"><img src="docs/demo/menu-en.png" width="36%" align="middle" alt="Flow in the macOS menu bar with a live speed graph and time remaining"></a>
  <a href="docs/demo/queue-en.png"><img src="docs/demo/queue-en.png" width="61%" align="middle" alt="Terminal queue during a transfer from Google Drive to an SSD"></a>
</p>

## Install

### Finder · Apple silicon

[Download the test DMG](https://github.com/Ratatuyy/flow-mac/releases/download/v1.21.3/Flow-1.21.3-arm64-test.dmg) · [SHA-256](https://github.com/Ratatuyy/flow-mac/releases/download/v1.21.3/Flow-1.21.3-arm64-test.dmg.sha256)

**If macOS cannot verify the developer.** Only proceed if you trust this release. Try opening Flow from Applications. After the warning, go to **System Settings → Privacy & Security → Security → Open Anyway** next to Flow and confirm. Never bypass a malware or damage warning. [Apple instructions](https://support.apple.com/en-us/102445)

1. Open the image and drag **Flow** onto **Applications**.
2. Open Flow from Applications. Look in the menu bar next to the clock.
3. Choose English in setup. The app includes its own Python runtime. Setup offers optional tools for video and cloud storage through Homebrew.

**Test build for macOS 13 or later.** This image lacks Developer ID signing and Apple notarization. macOS may refuse to open it. Keep system protection enabled and use the source installation below if needed.

Opening the installed app also creates `~/.local/bin/flow`. Both installation methods share a queue, history and settings. Pick one method and wait for an idle queue before switching. An old shortcut in your personal Applications folder may still point to the previous build.

### Terminal

You need macOS and Git. No GitHub account is required. Open Terminal in a folder that does not already contain a `flow-mac` directory. Copy the whole command to install the release and open setup in English.

```sh
git clone --depth 1 --branch v1.21.3 https://github.com/Ratatuyy/flow-mac.git && bash flow-mac/install.sh --english --open
```

With Command Line Tools, setup adds a Flow shortcut to your personal Applications folder (`~/Applications`) if the name is available. Double-click to show the menu bar panel. If the panel is disabled, Flow opens in Terminal. Closing the panel leaves the queue running. This build is tied to the installation. Run setup again on a different Mac.

**Launch in Terminal** · Run `~/.local/bin/flow`, or simply `flow` if `~/.local/bin` is in your PATH. To change languages, use the button on the welcome screen or in Settings. The command `~/.local/bin/flow language en` also selects English for the next launch.

<details>
<summary><strong>Missing Git, Python or Homebrew?</strong></summary>

**1. [Git for macOS](https://git-scm.com/install/mac)** lets you use the command above. Run this command and confirm installation of the Apple developer tools.

```sh
xcode-select --install
```

You can also get **Source code (zip)** from the [release page](https://github.com/Ratatuyy/flow-mac/releases/latest), extract it and run `bash install.sh --english --open` inside that folder.

**2. [Homebrew](https://brew.sh/)** lets Flow install the tools you select. On Apple silicon, you can [download the .pkg installer](https://github.com/Homebrew/brew/releases/latest). On Intel or Apple silicon you can use the [official command](https://docs.brew.sh/Installation).

```sh
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
```

Review the changes before confirming. Follow **Next steps** when it finishes and open a new Terminal window.

**3. [Python for macOS](https://www.python.org/downloads/macos/)** runs Flow. Choose version 3.11–3.13. If Python is missing, the Flow installer will offer to install it with Homebrew. To handle this yourself, run

```sh
brew install python@3.13
```

**Can’t download?** Open the [latest release](https://github.com/Ratatuyy/flow-mac/releases/latest) and choose the `.dmg` file under Assets.

</details>

<details>
<summary><strong>Optional apps · install later from Flow</strong></summary>

You can skip these tools during installation. Open **F1 → Quick setup**, choose the apps you want and select **Install**. Flow checks your Mac, installs the missing apps you selected through Homebrew and checks again. Google sign-in is separate.

For a manual install, use the command for the tool you need, then select **Check again** in the wizard.

| Task | App | Command |
| :--- | :--- | :--- |
| Download web videos | [yt-dlp](https://github.com/yt-dlp/yt-dlp) | `brew install yt-dlp` |
| YouTube support | [Deno](https://deno.com/) | `brew install deno` |
| Audio, video details and compression | [FFmpeg and ffprobe](https://ffmpeg.org/) | `brew install ffmpeg` |
| Google Drive | [rclone](https://rclone.org/drive/) | `brew install rclone` |
| Playback | [IINA](https://iina.io/) | `brew install --cask iina` |
| Torrents | [Transmission](https://formulae.brew.sh/formula/transmission-cli) | `brew install transmission-cli` |

The optional installer flag `--with-tools` adds missing command-line tools including Transmission. Choose IINA separately.

</details>

**Try a fresh setup** · Run `~/.local/bin/flow setup-test` for all four steps in an isolated profile. This keeps your normal queue and connections separate. Tool installation and Google sign-in are real. A new connection stays in the test profile on this Mac.

## Your first download

1. **Open Flow.** A check mark ✓ means a tool is ready. A filled circle ● means you selected it for installation. Click a row to change it. Direct downloads and file copies work with the basic install.
2. **Pick a folder.** Keep Downloads or select a connected drive in Finder. Skip Google Drive or sign in through your browser. Select **Save to My Drive** to use it as the default.
3. **Paste a URL** in Add. Press **F5** to see size, resolution and playlist items, or choose **Start download**. Extra compression is off by default.
4. **Open Queue.** See the current step, speed and time left. Pause holds a file until you act. Select the Queue button to let it continue automatically when its turn comes.

A YouTube video link from a mix or playlist selects just that video. To review the whole playlist, copy the link from the playlist page. Check the selected file count in **Size and details** before starting.

| Quick setup | Choose a source and destination |
| :--- | :--- |
| [![Choose apps](docs/demo/start-en.png)](docs/demo/start-en.png) | [![Add a download](docs/demo/add-en.png)](docs/demo/add-en.png) |

<details>
<summary><strong>Preview themes, searchable help and a transfer</strong></summary>

| Appearance and six themes | Search help |
| :--- | :--- |
| [![Settings](docs/demo/settings-en.png)](docs/demo/settings-en.png) | [![Help](docs/demo/help-en.png)](docs/demo/help-en.png) |

**Google Drive to SSD** · A nine-second walkthrough in Russian. All screenshots and the recording use sample files, sizes and speeds.

![Pick videos from Drive and follow the queue](docs/demo/drive-to-ssd.gif)

</details>

## Flow in the macOS menu bar

| Speed at the cursor | Customize the menu |
| :--- | :--- |
| [![Inspecting a sample transfer on the graph](docs/demo/menu-graph-en.png)](docs/demo/menu-graph-en.png) | [![Choose and reorder indicators](docs/demo/menu-settings-en.png)](docs/demo/menu-settings-en.png) |

After wake, Flow refreshes the icon once the panel is closed. If the panel exits unexpectedly, the background service usually brings it back within 15 seconds. An icon you hid stays hidden. If the icon is visible but unresponsive, run `flow menubar off`, wait for it to disappear, then run `flow menubar on`. The queue keeps running.

During a transfer, the macOS menu bar shows the percentage for the current stage of the first active file. An empty queue shows the Flow mark. Click it for a one-minute graph, speed and time left. Hover over the line for local time and speed. The ≈ symbol marks an estimate. **Add**, **Queue** and **Watch** open inside the menu.

To start, click **Add**, choose the source, check the folder and start the transfer. You can check available file sizes first. Open the versions section to choose copies for the destination and the Mac separately. Flow keeps the original by default.

Paste links with ⌘V. Each new link starts on its own line. Select several `.torrent` files in Finder or drag them into the panel. The × removes a file from the draft and leaves it on disk. For multiple sources, **Size and details** lets you inspect one or all of them. A draft can contain up to 100 lines and 32 KB of text.

<details>
<summary>The video plays in Safari but Flow asks for YouTube verification</summary>

Try **Size and details** without signing in. If prompted, open **Settings → Diagnostics**.

1. Click **Sign in to YouTube…**. If Chrome is missing, **Download Chrome** opens the [official website](https://www.google.com/chrome/). Install it, return to Flow and click again.
2. Sign in to YouTube in the separate Chrome window for Flow. Close that window and click **Save** in Flow. Your usual Chrome profile stays separate. Keep this window for YouTube only.
3. Retry **Size and details**. For a failed queue item, click **Resume**.

Sign-in is off by default. For individual HTTPS YouTube video links, the downloader can [use the selected browser](https://github.com/yt-dlp/yt-dlp#filesystem-options). Safari is also available. It reads the shared Safari cookie store, including other sites. If macOS denies access, Flow tries the public video without signing in. Leave Safari privacy settings unchanged.

If macOS denies access after you enable Safari sign-in, open **Settings → Diagnostics → How do I allow Safari access on Mac?**. The same guide is available during the first setup step.

1. Click **Open Finder and privacy settings**. Finder will select the current Flow.app.
2. If you trust this build, drag Flow.app into the Full Disk Access list and turn on Flow. You do not need to add Python or Terminal.
3. When the queue is idle, restart the service with `flow service stop` followed by `flow service start`. Check **Size and details** from the Mac menu bar. Terminal can have different permissions.

[Full Disk Access](https://support.apple.com/guide/mac-help/mchl211c911f/mac) covers other apps’ personal data and can extend to processes started by Flow. You can skip this step or revoke access in macOS settings. Ordinary downloads without Safari sign-in do not require it. Flow.app is built and signed locally during installation with Command Line Tools. After updates you may need to select the new app again.

Some Chrome versions on Mac are incompatible with yt-dlp. If Flow reports this error, check component updates instead of entering your password again. If there is no compatible version, try Safari. If both are unavailable, wait for a downloader fix.

YouTube can reject requests or [restrict an account](https://github.com/yt-dlp/yt-dlp/wiki/Extractors#exporting-youtube-cookies). Never share cookies files. Turn off the switch and save to stop using your account on future launches. To sign out, use the YouTube website in that same Chrome window.
</details>

<details>
<summary>Previously available video formats have disappeared</summary>

Open **Settings → Updates → Check components**. If **Update components** appears, wait for downloads to finish, click it and retry the video. Homebrew upgrades apply across your Mac. For yt-dlp installed outside Homebrew, Flow can install a verified copy in its own directory. If a site has temporarily limited requests, wait before retrying.
</details>

Select a queue item to manage it or view details. Completed transfers are in History. In Watch, click a file to play it in IINA or your browser, prepare it or download it. Click **?** for help and quick setup. Use the back arrow to return. The terminal and the menu share the same queue and keep separate drafts.

In **History → Details**, use the arrows or swipe horizontally on the trackpad to browse one-minute intervals. On a longer chart, drag across a range to zoom in. **Reset zoom** restores the previous period. Torrent details show connected peers, seeds and traffic in both directions when recorded.

Right-click the icon or use the gear to choose indicators and drag rows into the order you want.

- **Quit Flow** removes the icon until you reopen Flow.app from Applications. Downloads continue in the background by default.
- To keep the icon hidden on future launches, open **All settings → Background**, turn off **Show Flow in the menu bar**, save and confirm. The shortcut will then open Terminal. Restore the icon in the same settings or run `~/.local/bin/flow menubar on` in Terminal.

The DMG includes the menu helper. When installed from source, Flow builds the helper locally on first launch. The build requires macOS 13 or later and Swift from the Apple Command Line Tools (`xcode-select --install`). Check with `flow menubar status`, retry with `flow menubar on` or disable it with `flow menubar off`. Terminal downloads still work without the menu item.

## Common tasks

| I want to… | Where to go |
| :--- | :--- |
| Save a video from YouTube, Rutube or VK | Add → Video / URL. Use Audio tracks… to choose available tracks |
| Get the missing episodes | Choose the season folder → F5 → Select missing. ≈ marks an estimate, ≥ shows the known part |
| Copy a folder from Drive to an SSD | Google Drive → Browse… → select a folder → Change folder… → SSD |
| Upload my own files | File / folder → choose the source in Finder → Change folder… → Google Drive |
| Make a smaller viewing copy | Choose versions… → select the resolution and destination for each copy. Applies to this download |
| Watch a video from Drive | Watch → select a video → IINA or browser |
| Change themes or fit more rows | Settings → Appearance → try a theme and layout → Save |
| Find help or reopen setup | Press F1 and search or select Quick setup |

<details>
<summary><strong>What happens to files and network connections?</strong></summary>

- Copying keeps the original. Moving requires confirmation. Flow verifies the result and checks the source before removal.
- Uploading a video to Drive may need temporary space on the Mac. Check free space and the staging limit. Reconnect the same disk if it goes offline.
- Torrent files and magnets use the current network on the Mac. Some upload is possible while downloading, with a 1 KB/s limit in Transmission. Flow checks that the torrent stops before a cloud transfer.
- Flow Watch runs locally. Keep its playback address private. Smooth playback depends on the connection, stream size and codec support.

</details>

## Update or uninstall

**Menu bar updates.** Starting with Flow 1.21, an arrow appears beside Settings when a new release is available. Finish or pause transfers, then click the arrow once to install and restart. From 1.21.1, Flow checks GitHub about once a minute while running. Network failures delay the next check. Installation requires your click. The ↻ icon means there is no recent check. Both arrows disappear when Flow has confirmed you are up to date. To check manually, open Settings → Updates.

Flow verifies the release signature with a built-in public key. If macOS prevents automatic replacement, drag Flow from the installer into Applications and reopen it. Versions older than 1.21 need a [manual update](https://github.com/Ratatuyy/flow-mac/releases/latest) first. Updating a test build may require granting permissions again.

**Uninstalling a DMG installation.** The uninstall command removes your launcher and services. You can then move Flow.app to the Trash.

**Source installation.**

Open **Settings → Updates** to check for a release. Finish or pause active transfers before installing. Flow checks the new installation and background queue startup. The previous version stays on your Mac. An existing Flow Watch server keeps its version until stopped.

| Action | Command |
| :--- | :--- |
| Check for updates | `~/.local/bin/flow update` |
| Install the update | `~/.local/bin/flow update --yes` |
| Preview removal | `~/.local/bin/flow uninstall --dry-run` |
| Uninstall after confirmation | `~/.local/bin/flow uninstall` |

You can turn off automatic release checks in Settings. For version 1.11 or earlier, close the old interface with Ctrl+Q and run the installer from a fresh release folder.

Close the interface and stop playback before uninstalling. Installed Flow versions, the launcher and Flow service files move to Trash. Downloads, history, settings, unfinished files, Homebrew, third-party apps, source files and rclone connections stay on your Mac.

## Get help

The queue can keep running after you close the interface. Use `flow service stop` and `flow service start` to control it. Stop playback separately with `flow watch --stop`.

Open **Settings → Diagnostics** or run `flow doctor --share` for a short local report. Review it before sharing. Keep player URLs, logs, rclone configuration, cookies and personal history private.

[English guide](flow/help-en.md) · [Command reference](docs/CLI.en.txt) · [Terms](LICENSE) · [Third-party components](THIRD_PARTY_NOTICES.md)

All rights to the original Flow materials are reserved by the author.
