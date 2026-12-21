<h1 align="center"><img src="docs/demo/mark.svg" width="46" alt=""> Flow 1.15.0</h1>
<p align="center"><a href="README.md">Русский</a>　·　<strong>English</strong></p>

<p align="center">
  <strong>Download, transfer and watch videos in the macOS Terminal</strong><br>
  Queue links and files together. Save them to your Mac, an external drive or Google Drive.
</p>

<p align="center">
  <a href="#install">Install</a>　·　<a href="#your-first-download">First download</a>　·　<a href="flow/help-en.md">User guide</a>　·　<a href="https://github.com/Ratatuyy/flow-mac/releases">Releases</a>
</p>

[![Flow queue with a Google Drive download, a live speed graph and the estimated time left](docs/demo/queue-en.png)](docs/demo/queue-en.png)

## Install

You need macOS, Git and access to the repository. Open Terminal in a folder that does not already contain a `flow-mac` directory. Copy the whole command to install the release and open setup in English.

```sh
git clone --depth 1 --branch v1.15.0 https://github.com/Ratatuyy/flow-mac.git && bash flow-mac/install.sh --english --open
```

**Next launch** · Run `~/.local/bin/flow`, or simply `flow` if `~/.local/bin` is in your PATH. To change languages, use the button on the welcome screen or in Settings. The command `~/.local/bin/flow language en` also selects English for the next launch.

<details>
<summary><strong>Missing Git, Python or Homebrew?</strong></summary>

- **No Git** · Download the [source ZIP](https://github.com/Ratatuyy/flow-mac/releases/latest), extract it and run `bash install.sh --english --open` inside that folder. If macOS asks to install developer tools, let it finish.
- **No Python** · Flow supports Python 3.11–3.13. The installer can offer to install Python 3.13 through Homebrew.
- **No Homebrew** · Let the installer open the download page. On Apple silicon, choose the .pkg file. On Intel, follow the [Homebrew instructions](https://brew.sh/). Alternatively, [install Python](https://www.python.org/downloads/macos/) and run the installer again.
- **Repository not found** · Check that your GitHub account has access. For updates from a private repository, sign in with [GitHub CLI](https://cli.github.com/) using `gh auth login`.

</details>

## Your first download

1. **Open Flow.** A check mark ✓ means a tool is ready. A filled circle ● means you selected it for installation. Click a row to change it. Direct downloads and file copies work with the basic install.
2. **Pick a folder.** Keep Downloads or select a connected drive in Finder. Skip Google Drive or sign in through your browser. Select **Save to My Drive** to use it as the default.
3. **Paste a URL** in Add. Press **F5** to see size, resolution and playlist items, or choose **Start download**. Extra compression is off by default.
4. **Open Queue.** See the current step, speed and time left. Pause holds a file until you act. Select the Queue button to let it continue automatically when its turn comes.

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
<summary><strong>Which apps do I need? What happens to my files?</strong></summary>

Install only the tools you need through Quick setup. If you install a tool manually, select Check again.

| Task | Tools |
| :--- | :--- |
| Video sites and audio selection | yt-dlp, FFmpeg with ffprobe and [Deno for YouTube](https://github.com/yt-dlp/yt-dlp/wiki/EJS) |
| Google Drive | rclone and your own Google account |
| Playback | [IINA](https://iina.io/) or a browser. Some formats require FFmpeg |
| Torrents | transmission-cli and a network that permits P2P |

The optional `--with-tools` installer flag adds missing command-line tools, including transmission-cli. Choose IINA separately. Installation does not start a torrent.

- Copying keeps the original. Moving requires confirmation. Flow verifies the result and checks the source before removal.
- Uploading a video to Drive may need temporary space on the Mac. Check free space and the staging limit. Reconnect the same disk if it goes offline.
- Torrent files and magnets use the current network on the Mac. Some upload is possible while downloading, with a 1 KB/s limit in Transmission. Flow checks that the torrent stops before a cloud transfer.
- Flow Watch runs locally. Keep its playback address private. Smooth playback depends on the connection, stream size and codec support.

</details>

## Update or uninstall

Open **Settings → Updates** to check for a release. Finish or pause active transfers before installing. Flow checks the new installation and background queue startup. The previous version stays on your Mac. An existing Flow Watch server keeps its version until stopped.

| Action | Command |
| :--- | :--- |
| Check for updates | `~/.local/bin/flow update` |
| Install the update | `~/.local/bin/flow update --yes` |
| Preview removal | `~/.local/bin/flow uninstall --dry-run` |
| Uninstall after confirmation | `~/.local/bin/flow uninstall` |

You can turn off automatic release checks in Settings. They run at most once a day on startup. For version 1.11 or earlier, close the old interface with Ctrl+Q and run the installer from a fresh release folder.

Close the interface and stop playback before uninstalling. Installed Flow versions, the launcher and Flow service files move to Trash. Downloads, history, settings, unfinished files, Homebrew, third-party apps, source files and rclone connections stay on your Mac.

## Get help

The queue can keep running after you close the interface. Use `flow service stop` and `flow service start` to control it. Stop playback separately with `flow watch --stop`.

Open **Settings → Diagnostics** or run `flow doctor --share` for a short local report. Review it before sharing. Keep player URLs, logs, rclone configuration, cookies and personal history private.

[English guide](flow/help-en.md) · [Command reference](docs/CLI.en.txt) · [Terms](LICENSE) · [Third-party components](THIRD_PARTY_NOTICES.md)

All rights to the original Flow materials are reserved by the author.
