<h1 align="center"><img src="flow/mark.svg" width="40" align="absmiddle" alt=""> Flow 1.39.2</h1>
<p align="center"><a href="README.md">Русский</a>　·　<strong>English</strong></p>

<p align="center">
  <strong>Download, transfer and watch videos from the macOS menu bar and Terminal</strong><br>
  Queue links and files together. Save them to your Mac, an external drive or Google Drive.
</p>

<p align="center">
  <a href="#install">Install</a>　·　<a href="#your-first-download">Get started</a>　·　<a href="#common-tasks">Common tasks</a>　·　<a href="#updates">Updates</a>　·　<a href="#help">Help</a>
</p>

<p align="center">
  <a href="docs/demo/menu-en.png"><img src="docs/demo/menu-en.png" width="36%" align="middle" alt="Flow in the macOS menu bar with a live speed graph and time remaining"></a>
  <a href="docs/demo/queue-en.png"><img src="docs/demo/queue-en.png" width="61%" align="middle" alt="Terminal queue during a transfer from Google Drive to an SSD"></a>
</p>

## Install

**[Download Flow for Apple silicon · DMG](https://github.com/Ratatuyy/flow-mac/releases/download/v1.39.2/Flow-1.39.2-arm64-test.dmg)**　·　[SHA-256](https://github.com/Ratatuyy/flow-mac/releases/download/v1.39.2/Flow-1.39.2-arm64-test.dmg.sha256)　·　[All releases](https://github.com/Ratatuyy/flow-mac/releases)

**macOS 13 or later, Apple silicon.** This test build is signed locally and has no Apple Developer ID or notarization. The DMG includes Python. You can install it without Git or Terminal. For Intel Macs, expand the source installation instructions below.

1. Open the downloaded DMG and drag **Flow** to **Applications**.
2. Open **Finder → Applications → Flow**. Quick setup appears on first launch. Later, look for Flow next to the clock in the menu bar.

> **If macOS cannot verify the developer** and you trust the download from this repository, try opening Flow once. Go to **System Settings → Privacy & Security → Security**, find the message for Flow, click **Open Anyway**, then **Open**.
>
> **If macOS says the app is damaged or will harm your Mac**, stop. Do not run that copy or disable your security settings. [Apple’s guide to these alerts](https://support.apple.com/en-us/102445) · [Guide inside the DMG](docs/Install.md)

<details>
<summary><strong>Install from source in Terminal · Intel and Apple silicon</strong></summary>

Choose one installation method. Both share the queue, history and settings. The DMG also provides `~/.local/bin/flow` after first launch. Wait for downloads to finish before switching methods.

Open a new Terminal window and type `flow`. Flow appends a single guarded line to `~/.zshrc` or your bash profile. It leaves an existing command in place. If your profile is read-only, run `~/.local/bin/flow`.

You need Git and Python 3.11–3.13. No GitHub account is required. Open Terminal in a folder that does not already contain `flow-mac`.

```sh
git clone --depth 1 --branch v1.39.2 https://github.com/Ratatuyy/flow-mac.git && bash flow-mac/install.sh --english --open
```

Run `~/.local/bin/flow` for the Terminal interface. The menu bar requires macOS 13+ and Apple Command Line Tools. The installer adds a shortcut in `~/Applications` if the name is free. If you switch methods, check which app the old shortcut opens.

**Missing a prerequisite?**

- Install [Git](https://git-scm.com/install/mac) and Command Line Tools with `xcode-select --install`. Without Git, download **Source code (zip)** from [Releases](https://github.com/Ratatuyy/flow-mac/releases/latest), unzip it and run `bash install.sh --english --open` in the extracted folder.
- If Python is missing, Flow offers to install it via Homebrew. You can also use `brew install python@3.13` or download [Python for macOS](https://www.python.org/downloads/macos/).
- The `--with-tools` flag installs missing command-line tools including Transmission. Select IINA separately.

</details>

## Your first download

1. **Choose your tools.** Direct links and file copies work with the base install. For web videos, torrents or Google Drive, select the tools you need in Quick setup. A check mark means the tool is installed. Flow will offer Homebrew if needed.
2. **Pick a folder.** Keep Downloads or choose another drive. Connect Google Drive now or later under **? → Quick setup**.
3. **Click Add.** Paste a link with ⌘V and check the destination. Choose **Size and details** to see available information, then **Start download**. Extra compression is off by default.
4. **Open Queue.** Select a file to pause, resume or remove it. Click the clock beside Settings to open **History** and see completed transfers. The back arrow returns you to the previous screen.

**YouTube.** Many videos work without signing in. If needed, click **Sign in to YouTube…** in **Quick setup**. Sign in to YouTube in the separate Chrome window, close it, select the profile and click **Save and check sign-in**.

<details>
<summary><strong>Homebrew and optional tools · install later</strong></summary>

Return to **? → Quick setup** in the panel or **F1 → Quick setup** in Terminal. Choose the tools you want and click Install. Sign in to Google separately.

Install [Homebrew](https://brew.sh/) using the [official .pkg](https://github.com/Homebrew/brew/releases/latest) or [Terminal instructions](https://docs.brew.sh/Installation). Return to setup and check again.

To run setup in an isolated test profile, use `~/.local/bin/flow setup-test`. Tool installation and Google sign-in are real.

For manual installation, use the commands below.

| Task | App | Command |
| :--- | :--- | :--- |
| Download web videos | [yt-dlp](https://github.com/yt-dlp/yt-dlp) | `brew install yt-dlp` |
| YouTube support | [Deno](https://deno.com/) | `brew install deno` |
| Audio, video details and compression | [FFmpeg and ffprobe](https://ffmpeg.org/) | `brew install ffmpeg` |
| Google Drive | [rclone](https://rclone.org/drive/) | `brew install rclone` |
| Playback | [IINA](https://iina.io/) | `brew install --cask iina` |
| Torrents | [Transmission](https://formulae.brew.sh/formula/transmission-cli) | `brew install transmission-cli` |

</details>

<details>
<summary><strong>Screenshots and a demo using sample files</strong></summary>

| Quick setup | Choose a source and destination |
| :--- | :--- |
| [![Choose apps](docs/demo/start-en.png)](docs/demo/start-en.png) | [![Add a download](docs/demo/add-en.png)](docs/demo/add-en.png) |

| Appearance and six themes | Search help |
| :--- | :--- |
| [![Settings](docs/demo/settings-en.png)](docs/demo/settings-en.png) | [![Help](docs/demo/help-en.png)](docs/demo/help-en.png) |

**Google Drive to SSD** · A nine-second walkthrough in Russian. All screenshots and the recording use sample files, sizes and speeds.

![Pick videos from Drive and follow the queue](docs/demo/drive-to-ssd.gif)

</details>

## Watch YouTube in IINA

On the main screen, click **YouTube** next to the Flow logo. Inside the panel or in Terminal, open the **YouTube** tab. Before pasting a link, you can choose the buffer, sponsor handling and download options. Paste an HTTPS link to one video. In **Add**, Flow requests details for single YouTube links in advance using your selected sign-in method. Click **Watch in IINA…** to move the link to YouTube.

Select quality, audio and subtitles. In the Mac panel, hover over the timeline to preview frames when YouTube provides thumbnails. Click to choose a starting point. For automatic skips, install Flow Skip 1.13.0 in IINA and choose **Sponsor segments → Smart Skip**. Open **Segments on the timeline** to keep individual segments. Click **Watch in IINA**.

Set the disk limit in **Buffer settings**. To save a copy, enable **Download while watching** or click **Download** later. **Maximum** tries to prepare the whole video within that limit and available space. Flow clears temporary disk segments after playback by default. Offline playback requires a downloaded file. Playback priority only affects saving the same video while watching it. Live streams and DRM-protected videos are unsupported.

Click the clock with an arrow beside the link to open **Watch history**. Pick a video to resume. Your exact position stays on this Mac.

**Watched marks are on by default with a connected sign-in.** When you reach the end and play at least 90% of the video in one session, Flow asks YouTube to mark it as watched. YouTube may decline. You can turn this off in **YouTube → Account and progress** even before pasting a link.

This also covers new, verified YouTube downloads played in IINA through **Watch** with the same sign-in used at download time. Videos with segments cut out are excluded. Switching accounts through Flow stops reporting for earlier files. Flow cannot detect a switch made directly in the browser. [More about playback and privacy](flow/help-en.md).

## Manage the cache

In **Settings → Cache**, review local playback data and select what to clear. The chart in the macOS menu shows disk use by category. Thumbnails and segments in **Browser and YouTube** can be recreated. Check the selection and confirm removal.

Google Drive copies are optional. Flow checks that each original is still available for download and matches the copy. To watch offline again, prepare the video again. Files in use, unfinished preparations, unrecognized data, downloads, history and settings are kept.

## Flow Skip for YouTube

To download a video, paste the link in **Add** and open **Options → Integrations**. New installations use **Smart Skip** for sponsor segments only. Updates keep your previous choice. Change the default for new downloads in **Settings → Flow Skip**.

| Mode | Result |
| --- | --- |
| Original | A regular download without Flow Skip processing |
| Smart Skip | Full video with chapters. In IINA, press **Watch** during the countdown or click the banner after a skip to replay the segment |
| Remove segments | An edited copy. Re-encoding video and audio takes additional time and disk space |

Open the size preview, select a video and expand **Sponsor segments** to review or exclude individual markers. Missing markers leave the video intact. Data from [SponsorBlock](https://sponsor.ajay.app/) under [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/).

Confirm the plugin installation or update in IINA. To retry, open **Settings → Flow Skip** in Flow. Adjust warning time and the Soft glide animation under **IINA → Settings → Plugins → Flow Skip**. [Details and limitations](docs/FLOW-SKIP.md).

## Common tasks

| Task | In the menu bar |
| :--- | :--- |
| Download several videos | **Add → Link**. Paste one address per line. The field accepts up to 100 lines and 32 KB of text |
| Inspect size and choose files | **Size and details**. Inspect one link or all of them. ≈ marks an estimate and ≥ shows the known part |
| Download a YouTube playlist | Copy the playlist page URL. A video URL from a mix or playlist adds just that video |
| Add a torrent | **Add → Torrent**. Paste a magnet link or drag in `.torrent` files. The × removes an attachment only from the draft |
| Copy from [Google Drive](docs/GOOGLE-DRIVE.md) to an SSD | **Add → Drive → Browse Google Drive…**. Pick the source, then **Change…** and the destination drive |
| Send a file to the cloud | **Add → File**. Pick it in Finder and select Google Drive as the destination |
| Use a previous destination | Click **Favorites and recent folders** below the destination |
| Choose audio tracks or a [smaller copy](docs/VIEWING-COPIES.md) | In Options, open **Audio tracks** or **Compression & copies** |
| [Play a video](docs/WATCH.md) | In **Watch**, choose Google Drive or a Mac folder. Choose a time on the timeline, then click the player button. Local playback requires IINA. |
| Speed up previews | In **Watch**, open a folder on your Mac or your own Drive. Choose **Prepare previews** from the source menu. Manage the cache in **Settings → Frame previews**. |
| Open a shared link | **Watch → source menu → Open Google Drive link…**. Paste a file or folder link. Flow remembers your last folder across restarts. |
| Save an archive or document | **Watch → Google Drive → file → Download…**, then choose a folder |
| Customize the panel | **⚙ → Menu bar and window**. Drag rows to reorder them. Click the category at the top to change appearance, folders, video or other settings |
| Search help or run setup again | Click **?** in the panel or press **F1** in Terminal |

<details>
<summary><strong>Settings, charts and quitting Flow</strong></summary>

Click the icon or percentage next to the clock to see speed and time left. Hover over the chart to inspect a reading. In **History → Details**, move between one-minute windows with the arrows or trackpad. On longer charts drag across an interval to zoom in. Click Reset to restore the full range.

Right-click the icon to open settings. Indicator changes take effect immediately. In the other categories click **Save**. The arrow on the right takes you back to the previous screen.

| Menu bar and window | Downloads |
| :--- | :--- |
| ![Choose and reorder indicators](docs/demo/menu-settings-en.png) | ![Download order and speed limit](docs/demo/menu-downloads-en.png) |

**Quit Flow** hides the icon until you reopen Flow from Applications. The queue continues if background transfers are enabled.

To hide the icon on future launches, open **Settings → Background**, turn off **Show Flow in the menu bar**, save and confirm. The shortcut will open Terminal. Restore the icon in the same settings or run `~/.local/bin/flow menubar on`.

</details>

<details>
<summary><strong>What happens to files and network connections?</strong></summary>

- Copying keeps the original. Moving requires confirmation. Flow verifies the result and checks the source before removal.
- **If the name is taken.** When Flow names a video on your Mac, it checks any existing file with the same name. If the contents match, Flow keeps one copy. If they differ, it keeps both. For example, the next files after “Clip.mp4” become “Clip (2).mp4” and “Clip (3).mp4”. This applies to a single original without compression or a second destination.
- Uploading a video to Drive may need temporary space on the Mac. Check free space and the staging limit. Reconnect the same disk if it goes offline.
- Torrent files and magnets use the current network on the Mac. **Uploads are unlimited by default during downloads.** Flow stops sharing when the download finishes. In **Settings → Torrents** you can limit uploads, check the incoming port and opt in to automatic port mapping.
- Flow Watch runs locally. Keep its playback address private. Smooth playback depends on the connection, stream size and codec support.

</details>

### If the queue cannot open

Open Flow from Applications or type `flow` in Terminal. Flow tries to rebuild damaged indexes on a separate copy. If that fails, check the date and choose **Restore backup**. Newer changes may be missing. Check destinations and resume the transfers you still need.

**Start over** resets the queue, history and settings after confirmation. Downloaded files stay in place. If there is no verified backup and you need the history, close the dialog and check Time Machine.

Local backups are in `~/Library/Application Support/Flow/backups`. The previous database is archived in a separate `Flow-Rescue-…` folder before replacement. Keep these files private.

## Updates

Click the **down arrow** at the top of the Flow window. If you are running 1.24.1 or earlier, let downloads finish or pause them first. Resume them manually after that upgrade.

**Once 1.25.0 is installed**, you can update while working. Flow verifies the signature and prepares the release. Torrents and resumable downloads briefly stop and continue automatically after restart. Manual pauses stay in place. The player stays open.

Updates use a classic bar to show how much of the DMG has downloaded. Your preferred download indicator stays unchanged. Flow still needs to verify the build after the download reaches 100%. For source installations, the bar advances as each step finishes. The label below shows the current step.

Flow waits for processing, verification and transfers that cannot be safely interrupted, including videos using browser sign-in. Choose Later to postpone the update while waiting. If macOS requires manual replacement, finish transfers, quit Flow and replace the app from the verified disk image.

Use **Settings → Updates** to check manually. Since 1.21.1, Flow checks GitHub about once a minute while open. Network problems delay checks. The ↻ icon means there is no recent check. For versions before 1.21, [update manually](https://github.com/Ratatuyy/flow-mac/releases/latest). macOS may ask for permissions again after an update.

<details>
<summary><strong>Terminal updates and uninstalling Flow</strong></summary>

For a source installation, use `~/.local/bin/flow update` to check and `~/.local/bin/flow update --yes` to install. On 1.11 or earlier, run the new installer from a separate folder. The menu and Terminal share one queue and use separate drafts.

**Before removing Flow**, finish transfers, close the interface and stop playback. Preview the plan with `~/.local/bin/flow uninstall --dry-run`. Run `~/.local/bin/flow uninstall` and confirm. For DMG installs, then move Flow.app from Applications to the Trash.

Downloads, settings, history, unfinished transfers, Homebrew, other tools, source files and rclone connections stay on the Mac.

</details>

## Help

<details>
<summary><strong>A video fails or a format is missing</strong></summary>

Open **Settings → Updates → Check components**. If **Update components** appears, wait for downloads to finish, click it and retry the video. Homebrew upgrades apply across your Mac. For yt-dlp installed outside Homebrew, Flow can install a verified copy in its own directory. If a site has temporarily limited requests, wait before retrying.

</details>

<details>
<summary><strong>YouTube requests sign-in or Flow cannot read Safari cookies</strong></summary>

**After an update**, Flow may offer to connect YouTube through Chrome once. If you already selected a profile, click **Check YouTube access**. To sign in later, click **Close**. You can return to **Settings → YouTube & Diagnostics** at any time.

**Signing in is optional.** You can quit Chrome after setup. To connect a profile later, open **Settings → YouTube & Diagnostics**, save your choice and check access. With **Use Chrome sign-in first** enabled, Flow uses the dedicated profile straight away for playing and downloading individual YouTube videos over HTTPS. Otherwise Flow tries to open the video without signing in first. Existing preferences are preserved.

1. Open **? → Quick setup → Apps** and click **Sign in to YouTube…**. If Chrome is missing, click **Download Chrome ↗**, [install Chrome](https://www.google.com/chrome/) and click the button in Flow again.
2. Sign in to YouTube in the separate window and close it. You can leave Chrome sync off.
3. Select **Use this Chrome profile**. Under **How do I connect YouTube with Chrome?**, click **Save and check sign-in**. This check requires yt-dlp. Flow checks the sign-in method and the download queue’s access to the Chrome profile, then requests details of a test video without downloading it. A guest response leaves sign-in unconfirmed. The check cannot guarantee access to private videos.

**If macOS blocks profile access**, click **Allow Chrome profile access…** in the window shown after an update, in Quick setup or in the error message when checking a link, watching or downloading a video. Select only the suggested “Flow YouTube-…” folder. Cancelling leaves permissions unchanged. macOS may ask you to select the folder again after an update.

After granting access, click **Check YouTube access** in the same window or in **Settings → YouTube & Diagnostics**. Retry the action or click **Resume** in the queue. If YouTube asks for sign-in or verification, reopen the separate profile from the error message or under **Settings → YouTube & Diagnostics → Sign in to YouTube…**.

**If a video fails to open**, check the video in your browser. If the selected format is unavailable, choose Best quality and automatic audio. If Flow could not read the page, click **Check components…**. Return to **YouTube** and click **Retry**. The link stays in the form.

**Switching accounts.** Open **Settings → YouTube & Diagnostics → Switch YouTube account…**. Flow immediately selects a new, separate Chrome profile. Sign in to one YouTube account, check the avatar, close the window and click **Check YouTube access** in Flow. macOS may ask for access to the new profile folder. If you change your mind, click **Switch back to the previous account…**. This option appears when the previous profile is available. Flow leaves the profiles in Chrome. Keep just one YouTube account in each.

**If IINA cannot open the stream.** Click Cancel if IINA shows a dialog with a `127.0.0.1` address. Do not enter your Google password there. Check the message in Flow, click Retry or select another quality.

**If the queue is waiting for space.** Open **Settings → Disk space → Temporary files, GB**. This limit applies to all downloads combined. Increase it or enter 0 to use available space above the reserve. Flow will recheck jobs waiting for a higher limit. If the disk itself is full, free up space and click **Resume**. The playback buffer has a separate setting.

**If Chrome sign-in failed in a previous version of Flow**, follow these steps once after updating. Flow does not transfer data from the old profile. If the error persists, try **Settings → Updates → Check components**.

**If you choose Safari**, sign in to YouTube in a regular Safari window, enable Safari sign-in in YouTube & Diagnostics and save. The downloader reads Safari’s shared cookie store, including other sites. If macOS denies access, expand “How do I allow Safari access on Mac?” and click “Show Flow and open privacy settings”.

[Full Disk Access](https://support.apple.com/guide/mac-help/mchl211c911f/mac) includes other apps’ personal data. If you trust this build, drag the current Flow.app icon from the Flow window into the list and enable it. After an update, you may need to remove a stale entry for an older build. Do not add Python or Terminal. Repeat the check in Flow.

YouTube may reject requests or [restrict accounts](https://github.com/yt-dlp/yt-dlp/wiki/Extractors#exporting-youtube-cookies). Never share cookie files.

</details>

<details>
<summary><strong>The icon is missing or the queue is stuck</strong></summary>

Open Flow in Applications. Check the icon with `~/.local/bin/flow menubar status`. To enable it again, run `~/.local/bin/flow menubar on`.

Open **Queue → Details** to see what is blocking the transfer. If a torrent stays at 0%, check the peers and seeds section. Zero connections tells you only about this client.

Use `~/.local/bin/flow service stop` and `~/.local/bin/flow service start` to control the background queue. Stop playback separately with `~/.local/bin/flow watch --stop`.

</details>

Open **Settings → YouTube & Diagnostics** or run `~/.local/bin/flow doctor --share` for a short local report. Review it before sharing. Keep player URLs, logs, rclone configuration, cookies and personal history private.

[Releases](https://github.com/Ratatuyy/flow-mac/releases) · [English guide](flow/help-en.md) · [Command reference](docs/CLI.en.txt) · [Terms](LICENSE) · [Third-party components](THIRD_PARTY_NOTICES.md)

All rights to the original Flow materials are reserved by the author.
