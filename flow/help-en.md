# Flow 1.39.2 · User guide

## Get started

After installing from a DMG, open Flow from Applications and use the menu bar icon. Flow checks GitHub about once a minute while the menu or terminal interface is running. Click the down arrow at the top of the window to update. Starting with installed version 1.25.0, torrents and resumable downloads continue automatically after a brief restart. Manual pauses stay in place and playback continues. Flow waits for processing, verification and downloads using browser sign-in to finish. Choose Later to postpone the update while waiting. If macOS requires manual replacement, finish transfers and quit Flow first. The ↻ icon means there is no recent check. Both arrows disappear when Flow has confirmed you are up to date. You can disable checks or check manually in Settings → Updates. Allow Safari access only if using Safari sign-in.

Updates use a classic bar to show how much of the DMG has downloaded. Your preferred download indicator stays unchanged. Flow still needs to verify the build after the download reaches 100%. For source installations, the bar advances as each step finishes. The label below shows the current step.

Open **Quick setup** from Help or Settings. A check mark means a tool is ready. Select a missing tool to include it in the installation. A solid dot marks your choices. Install uses Homebrew and shows the current tool. After a manual installation, check again.

Direct downloads and copying work with the basic install. Use yt-dlp for video sites, Deno for YouTube, FFmpeg and ffprobe for audio, video and metadata, rclone for Google Drive, IINA for playback and transmission-cli for torrents. Skip tools you do not need.

Pick a folder on your Mac or a connected drive, or create Documents/Flow with one click. The Drive checkmark confirms access. Next keeps your chosen folder. Save to My Drive changes the destination. The free space indicator is independent of the destination. Google Drive is optional. Confirm the summary on the last page. To change language later, save your preferences and use the language button in Settings. The interface reopens.

## Download a video or file

Open **Add**. Paste a supported website URL or a direct file link. Change the destination if needed. Select **Start download** and check **Queue**. The default is the original without extra compression. A website may provide separate video and audio tracks, which Flow can combine locally.

Press **F5** before starting for **Size and details**. Duration, resolution, audio and size depend on the source. The best quality option asks for the best available stream. A different container, audio track or quality setting can change the size. An estimate has a ≈ mark. A ≥ total includes only the known sizes.

When you paste one YouTube link in **Add**, Flow requests details in advance using your selected sign-in method. This speeds up the next step. The download starts only on your command. For a single video missing from the destination, click **Start download** once. Flow checks the video and sends it straight to the queue. For playlists, check the selected destination first. Review existing matches and select missing entries. Refresh the list after a change of folder. Make sure the checked episodes are the ones you want.

**If the name is taken.** When Flow names a video on your Mac, it checks any existing file with the same name. If the contents match, Flow keeps one copy. If they differ, it keeps both. For example, the next files after “Clip.mp4” become “Clip (2).mp4” and “Clip (3).mp4”. This applies to a single original without compression or a second destination.

## Watch YouTube in IINA

1. On the main screen, click **YouTube** next to the Flow logo. Inside the panel or in Terminal, open the **YouTube** tab. Before pasting a link, you can choose the buffer, sponsor handling and download options. Paste an HTTPS link to one published video. If the link is already in **Add**, choose **Watch in IINA…**.
2. Flow loads video details automatically. In the macOS menu, the cover and timeline appear below the link. Flow requests thumbnails near your starting point in advance. Hover over the timeline to preview a frame when YouTube provides thumbnails. Click to choose a starting point. A timestamp in the link overrides the saved position.
3. Choose an available quality, audio track and subtitles. For automatic skips, select **Sponsor segments → Smart Skip** and confirm the installation or update of Flow Skip 1.13.0 in IINA.
4. Click **Watch in IINA**. Keep Flow running during playback. You need IINA, yt-dlp and Deno. Live streams and DRM-protected videos are unsupported. If a direct stream is unavailable, try a regular download.

**Segments on the timeline.** After video details load, choose **Smart Skip** and expand this section. Use **Choose segments to skip** to toggle individual marks. Your choices apply to this video during playback and when saving a copy with sponsor processing. Automatic skipping requires matching SponsorBlock markers.

**Buffer.** Auto targets 90 seconds. Other options include 15 seconds, 5 minutes and 15 minutes. Choose **Custom** and open **Buffer settings**. **Minimum** sets the target for starting or resuming playback. **Ahead** sets how much to prepare in advance. Actual buffering depends on network speed, quality and memory. Grey sections of the timeline show the ranges the player has available.

- **Disk limit** defaults to 256 MB. Select up to 4096 MB or **Memory only**. Flow respects your free space reserve.
- **Maximum** tries to prepare the whole video within the disk limit when the track sizes are known. This can use substantial data. Download the file for offline playback.
- **Increase buffering on unstable networks** fetches upcoming segments when the buffer runs low. **Prioritize playback over saving this video** only slows a simultaneous save of the same video when it uses the player’s stream.
- By default, Flow clears the temporary disk buffer after playback. Enable **Keep the buffer on disk after playback** to reuse segments after Flow checks the source again. Remove saved segments under **Settings → Cache → Browser and YouTube**.

**Save a copy.** Expand **Download options** to choose the folder, file quality and how to handle sponsor segments. For example, you can watch the original and save a copy with marked segments removed.

Enable **Download while watching** to queue the file immediately or after 30 seconds or 2 minutes of playback. Pauses and buffering do not count. **Download** queues the file immediately. Flow reuses buffered data when possible. If the selected tracks change or the buffer expires, the queue may fetch the entire video again.

**Watch history.** In the Mac panel, click the clock with an arrow beside the link in **YouTube**. In Terminal, select **Watch history**. Use **Older** and **Newer** to browse six videos at a time. Select a video or paste its link again to resume. A timestamp in the link takes precedence. Clearing this list leaves your history on the YouTube website intact.

**Watched marks.** Reporting is on by default when Chrome or Safari sign-in is connected. To turn it off before pasting a link, open **YouTube → Account and progress** and clear **Mark as watched in the current YouTube account when finished**. Flow remembers this choice.

- Flow requests a watched mark after you reach the end and play at least 90% of the video in one session. Repeated sections count once. YouTube may decline. Exact positions stay on this Mac. To continue on the website at a selected time, click **Open on YouTube at this point**.
- For new local YouTube downloads, open the file through **Watch → IINA** in Flow. Reporting requires a verified file with no segments cut out and the same sign-in connected at download time. Downloading alone sends no mark.
- Switching accounts through Flow disables reporting for older files. Flow cannot detect a switch made directly in the browser, so the request could reach another account. Check the avatar on YouTube or turn reporting off.

## Manage the cache

In **Settings → Cache**, review local playback data and select what to clear. The chart in the macOS menu shows disk use by category. Thumbnails and segments in **Browser and YouTube** can be recreated. Check the selection and confirm removal.

Google Drive copies are optional. Flow checks that each original is still available for download and matches the copy. To watch offline again, prepare the video again. Files in use, unfinished preparations, unrecognized data, downloads, history and settings are kept.

## Flow Skip for YouTube

In Add, paste a video URL and expand Integrations. Original keeps your normal download. Smart Skip embeds chapters in MP4 or MKV without re-encoding. Remove segments cuts a separate copy and re-encodes video and audio. Prefer Smart Skip for HDR. Audio-only downloads are unaffected.

New installations use **Smart Skip** for sponsor segments only. Updates keep your previous choice. Change the default for new downloads in **Settings → Flow Skip**. Expand the category list to add others. In the size preview, choose a video and open Sponsor segments to inspect the timeline or exclude specific sections. If SponsorBlock is unavailable or has no matching markers, Flow keeps the whole video.

Confirm plugin installation in IINA. To retry, open Settings → Flow Skip. When starting from the beginning, Flow Skip can skip an ad marked from the first frame. Click the confirmation, its × or press ⌥Z to replay it. Watch and seeking into the segment apply to this pass only. Rewinding before it enables skipping again. IINA plugin settings include timing, appearance, categories and the shortcut. Refresh SponsorBlock marks updates the current session only.

Open IINA → Settings → Plugins → Flow Skip. The warning appears five seconds before a marked segment. Choose a lead time from three to seven seconds. Moving the pointer deflects the particles. If you choose Watch, use Skip to skip the rest or click × to dismiss the banner. Soft glide is the default motion.

## Choose where files go

Choose a local folder in Finder for your Mac, USB drive, SSD or connected network share. If the drive disappears, reconnect the same device before resuming. A transfer may need more than the final file size for temporary video and audio tracks.

Choose **File / folder** to copy local files. Leave Move off to keep the source. Moving requires confirmation. Flow verifies the result before it removes a source. If a transfer fails, check the destination and keep the working files for the retry.

## Connect Google Drive

1. Install rclone in Quick setup. On the Google Drive step select an existing connection and choose **Check and select**.
2. For a new account use **Sign in with Google…** and approve access only on the Google page in your browser. rclone saves a new read/write connection on the Mac even if you leave setup later.
3. Flow checks that it can list the root folder. **Next** keeps your previous destination. **Save to My Drive** makes the cloud the default. Finish the wizard to save the settings.
4. For a first write test, copy a small file you own to a new folder, then check the file in Drive. If access has expired, reconnect the account. Keep credentials and rclone configuration private.

To download from Drive, select Google Drive as the source in Add, choose the file or folder and set a local destination. For an upload, select a local source or URL and choose a Drive folder as the destination. In sequential mode Flow stages a video, sends it, verifies it and clears eligible temporary files before starting the next item. Check both free disk space and the temporary storage limit for large videos.

## Prepare smaller versions

Choose the versions for this download and check where each should be saved. Keep the original selected if you want it as well. A smaller file can help when the network cannot keep up with playback. Encoding uses CPU and disk space. Its size and remaining time are estimates. Flow can group the versions in a folder named after the film.

## Torrents

**Lost connection?** Transmission keeps looking for peers while the torrent is running. If Transmission itself stops responding, Flow checks the connection and retries up to the configured limit. With retries set to zero, resume manually. If the transfer has already stopped with an error, choose Resume. If it fails again, check Transmission in YouTube & Diagnostics. A manual pause stays in effect.

**Stuck at 0%?** Open Queue → Details and check the connected peers. Zero means no connections yet, not that the entire swarm is empty. If the download does not start after a couple of minutes, compare with another permitted torrent. If both stall, check Transmission in YouTube & Diagnostics and confirm the network allows P2P.

Use only content you have permission to download and a network that allows P2P. Choose a .torrent or magnet link. Magnets need metadata from peers before you can choose files. Review the selection before starting. Flow uses the current network on the Mac. It does not enforce a particular VPN or route.

Peers can download parts of the file from you without a speed cap by default. Flow stops sharing on completion and checks that the torrent has stopped before sending files to Drive. Set an upload limit per torrent in **Settings → Torrents**. It takes effect on the next start or resume. Very low limits can slow requests for new blocks. After a queue crash, interrupted jobs resume. Manual pauses and cancellations are preserved.

If a torrent is slow, compare the tracker seed count, connected peers and active senders in **Queue → Details**. Flow shows the highest counts from individual trackers to avoid adding duplicates. A dash means the count is unknown.

In **Settings → Torrents**, checking the incoming port sends your IP address and peer port to Transmission’s external test service. This check leaves router settings unchanged. A closed port still allows outbound connections. Separately, you can enable automatic port mapping if your router and network support UPnP or NAT-PMP.

## Queue and history

Select a row to see details, the speed chart and any error. Pause holds the item until you act. Resume requests a start as soon as a slot is available. The Queue button restores sequential scheduling. Closing the interface can leave background jobs running.

Adding an item clears its source and temporary choices while keeping the folder. Completed items count towards the byte-weighted total until the queue finishes. Then only History shows the results.

**Delete** asks for confirmation before stopping the transfer and removing its temporary files and partial downloads. For an unfinished torrent, this includes individual files already downloaded in that torrent. The original .torrent stays. Unfinished versions stop with their source. Flow keeps original inputs, finished copies and any parts it cannot safely identify. Check History for **Parts retained**. Use **Cancel and keep parts** under queue order to skip without cleanup.

The active row describes the current stage. The summary tracks the destination as uploads begin. Remaining time depends on measured speed and known file sizes. An unknown estimate can appear later. Look in History for previous transfers.

## Flow in the macOS menu bar

During a transfer, the macOS menu bar shows the percentage for the current stage of the first active file. An empty queue shows the Flow mark. Click it for a one-minute graph, speed and time left. Hover over the line to see the local time and speed of the nearest measurement. **Add**, **Queue** and **Watch** open inside the menu.

To start, click **Add**, choose the source, check the folder and start the transfer. You can check available file sizes first. Open the versions section to choose copies for the destination and the Mac separately. Flow keeps the original by default.

Select a queue item to manage it or view details. Click the clock beside Settings to open **History** and see completed transfers. The back arrow returns you to the previous screen. In Watch, click a file to play it in IINA or your browser, prepare it or download it. Click **?** for help and quick setup. Use the back arrow to return. The terminal and the menu share the same queue and keep separate drafts.

Right-click the icon or click the gear to open Menu bar and window. Drag rows to reorder them. Indicator changes take effect immediately. Click the category at the top to switch to Appearance, Downloads or other preferences. Click Save for these settings. The arrow on the right takes you back.

In Menu bar and window → Progress bar, choose particles from 8 to 12 pt or the classic 5 pt bar. The default is 9 pt. The panel logo and progress bar follow the chosen accent. Flow uses the classic bar on macOS 13 and when Reduce Motion is on.

- **Quit Flow** removes the icon until you reopen Flow.app from Applications. Downloads continue in the background by default.
- To keep the icon hidden on future launches, open **Settings → Background**, turn off **Show Flow in the menu bar**, save and confirm. The shortcut will then open Terminal. Restore the icon in the same settings or run `~/.local/bin/flow menubar on` in Terminal.

The DMG includes the menu helper. Source installations build the helper locally on first launch, which requires macOS 13 or later and Swift from the Apple Command Line Tools (`xcode-select --install`). Check with `flow menubar status`, retry with `flow menubar on` or disable it with `flow menubar off`. Terminal downloads still work without the menu item.

## Watch from Drive and your Mac

Watch remembers your last source and folder across restarts. If a drive is unplugged, reconnect it and click **Refresh**.

Open the source menu and choose **Open Google Drive link…**. In the terminal interface, choose **Source → Open link…**. Paste a file or folder link and click **Open**. A file opens its action sheet. A folder opens its contents. Choose **Google Drive** to return to your own library.

Connect the account that has access. If Google asks you to accept an invitation, do so in the browser first. IINA and the Flow player need permission to download the file. If downloads are disabled, open the file in Google Drive. You can also export Google Docs, Sheets and Slides there. Flow checks access online even for prepared shared files.

In the menu bar, open **Watch**. Choose **Google Drive**, **Downloads folder** or **Choose folder…** next to Refresh. If the download destination is in the cloud, Downloads opens your Mac’s Downloads folder. Local videos open in IINA. Other local files can be revealed in Finder. Your folder stays private to the desktop app.

Once the duration is known, hover over the timeline to see a frame and its timestamp. On your own Google Drive, moving the pointer shows the nearest available preview. Pause for the exact frame. With a shared link, previews load only when you pause. Previews use data. If a frame is unavailable, the timestamp remains visible. Click or drag to choose a time, then click **IINA** or **Browser**. If you skip the timeline, the player resumes from the saved position. Browser autoplay rules may require another click on ▶.

Flow automatically prepares previews for new downloads while the video is available on your Mac. For existing files, open a folder on your Mac or your own Google Drive, then choose **Prepare previews** from the source menu. Select subfolders separately. Preparation uses data and may read an entire small video from Drive.

Flow waits until your Mac is idle and plugged in. Downloads and playback take priority. In **Settings → Frame previews**, you can turn off automatic preparation, remove a folder, change the cache limit or clear previews. The default limit is 1 GB.

The playback graph starts with the entire session. After a minute it switches to the last minute unless you select a range yourself. The 10-minute and one-hour ranges appear as you watch. Pausing freezes the graph with a Ⅱ marker. Resuming keeps the earlier readings and excludes time spent paused.

Use the back arrow to browse while the video plays. Click the title at the top of the panel or select the same file again to return to the live graph. The menu bar shows read speed during playback and a pause symbol when the player is paused. Open **Settings → Playback** to choose or rearrange indicators and sections.

The gray segment ahead of the playhead shows the buffer reported by the player. **Details** shows available transfer and buffer measurements. Seeking can cause repeat reads. Search appears at the root and in folders with more than ten items. Refresh reloads the Drive listing. Select a Drive document or archive and choose **Download…** to save a copy.

Open a folder in **Watch** and select a video. IINA plays the selected version. Browser support depends on the codec. Try compatibility mode up to 1080p if needed. For slow connections, prepare the file in advance and wait for it to finish before watching. This uses storage on your Mac.

Flow saves playback position when available. Open the same file to resume. The local browser address includes a private access key. Keep it to yourself. To stop the local player service, run `flow watch --stop`.

## Troubleshoot and update

For a stalled job open Details and check free space, the network, disk access and the status of your Google account. Press F1 to search the help cards. A diagnostic report is available with `flow doctor --share`. Review it before sharing. Keep private links, logs, account information and cookies out of reports.

To check manually, open Settings → Updates or run `flow update` to check for a release. Run `flow update --yes` to install it. You can stop or start the background queue with `flow service stop` and `flow service start`.

## Remove Flow

Finish or pause transfers, close the interface with Ctrl+Q and stop playback. Run `flow uninstall --dry-run` to review the plan. Run `flow uninstall` to confirm moving the installed versions and launcher to Trash. Downloads, settings, history, temporary data, rclone connections and third-party apps remain on your Mac.

## If YouTube asks you to sign in

**After an update**, Flow may offer to connect YouTube through Chrome once. If you already selected a profile, click **Check YouTube access**. To sign in later, click **Close**. You can return to **Settings → YouTube & Diagnostics** at any time.

**Signing in is optional.** You can quit Chrome after setup. To connect a profile later, open **Settings → YouTube & Diagnostics**, save your choice and check access. With **Use Chrome sign-in first** enabled, Flow uses the dedicated profile straight away for playing and downloading individual YouTube videos over HTTPS. Otherwise Flow tries to open the video without signing in and can retry with the selected browser if YouTube requests sign-in. Existing preferences are preserved. Background size estimates always run signed out. Flow keeps the same account once the transfer starts.

1. Open **? → Quick setup → Apps** and click **Sign in to YouTube…**. If Chrome is missing, click **Download Chrome ↗**, [install Chrome](https://www.google.com/chrome/) and click the button in Flow again.
2. Sign in to YouTube in the separate window and close it. You can leave Chrome sync off.
3. Select **Use this Chrome profile**. Under **How do I connect YouTube with Chrome?**, click **Save and check sign-in**. This check requires yt-dlp. Flow checks the sign-in method and the download queue’s access to the Chrome profile, then requests details of a test video without downloading it. A guest response leaves sign-in unconfirmed. The check cannot guarantee access to private videos.

**If macOS blocks profile access**, click **Allow Chrome profile access…** in the window shown after an update, in Quick setup or in the error message when checking a link, watching or downloading a video. Select only the suggested “Flow YouTube-…” folder. Cancelling leaves permissions unchanged. macOS may ask you to select the folder again after an update.

After granting access, click **Check YouTube access** in the same window or in **Settings → YouTube & Diagnostics**. Retry the action or click **Resume** in the queue. If YouTube asks for sign-in or verification, reopen the separate profile from the error message or under **Settings → YouTube & Diagnostics → Sign in to YouTube…**.

**If a video fails to open**, check the video in your browser. If the selected format is unavailable, choose Best quality and automatic audio. If Flow could not read the page, click **Check components…**. Return to **YouTube** and click **Retry**. The link stays in the form.

**Switching accounts.** Open **Settings → YouTube & Diagnostics → Switch YouTube account…**. Flow immediately selects a new, separate Chrome profile. Sign in to one YouTube account, check the avatar, close the window and click **Check YouTube access** in Flow. macOS may ask for access to the new profile folder. If you change your mind, click **Switch back to the previous account…**. This option appears when the previous profile is available. Flow leaves the profiles in Chrome. Keep just one YouTube account in each.

**If IINA cannot open the stream.** Click Cancel if IINA shows a dialog with a `127.0.0.1` address. Do not enter your Google password there. Check the message in Flow, click Retry or select another quality.

**If the queue is waiting for space.** Open **Settings → Disk space → Temporary files, GB**. This limit applies to all downloads combined. Increase it or enter 0 to use available space above the reserve. Flow will recheck jobs waiting for a higher limit. If the disk itself is full, free up space and click **Resume**. The playback buffer has a separate setting.

Flow’s separate profile may appear in Chrome’s profile list. Use it only for YouTube. Flow reuses your session while it remains valid.

**Older Chrome profiles.** Flow keeps using your old profile until you click **Sign in to YouTube…**. If Flow reported a Chrome compatibility error, follow the steps above once. Flow does not transfer data from the old profile. If the error persists, check for component updates or select Safari.

**Optional Safari sign-in**

Sign in to YouTube in a regular Safari window. In **Settings → YouTube & Diagnostics**, enable **Use Safari for YouTube sign-in** and save. The downloader reads Safari’s shared cookie store, including other sites. If macOS denies access, expand **How do I allow Safari access on Mac?** and click **Show Flow and open privacy settings**.

[Full Disk Access](https://support.apple.com/guide/mac-help/mchl211c911f/mac) covers other apps’ personal data and can extend to processes started by Flow. If you trust this build, drag the current Flow.app icon from the Flow window into the list and enable it. After an update you may need to remove the old entry and add the current build. Do not add Python or Terminal. Check access again in Flow.

YouTube can reject requests or [restrict an account](https://github.com/yt-dlp/yt-dlp/wiki/Extractors#exporting-youtube-cookies). Never share cookie files. Turn off the switch and save to stop using your account on future launches. To sign out, use the YouTube website in the same browser profile.

Open **Settings → Updates → Check components**. If **Update components** appears, wait for downloads to finish, click it and retry the video. Homebrew upgrades apply across your Mac. For yt-dlp installed outside Homebrew, Flow can install a verified copy in its own directory. If a site has temporarily limited requests, wait before retrying.
