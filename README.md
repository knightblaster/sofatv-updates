# SofaTV · Pi 5 preview 0.3.0

A dedicated, remote-operated Xtream live-TV interface for a Raspberry Pi 5 connected by HDMI. The supplied `.img.gz` is the flashable deliverable. This is an initial preview: it has not been boot-tested on a physical Pi 5 or validated with the intended provider or televisions.

Download the flashable image, source and setup guide from the **[latest GitHub release](https://github.com/knightblaster/sofatv-updates/releases/latest)**.

## Included

- LibreELEC 12.2.1 / Kodi 21.3 Pi 5 aarch64 playback foundation.
- A custom 1920×1080 TV interface; provider categories, paged channel lists, search, favourites, and per-channel now/next/upcoming information.
- Direct Xtream authentication and live-channel APIs; TS and HLS options.
- Ethernet or the Pi 5’s built-in Wi-Fi, with a first-setup Wi-Fi button and remote-friendly instructions for LibreELEC’s network controls.
- QR-assisted phone setup over the local network, plus an on-screen keyboard fallback.
- Pairing codes expire after ten minutes; changes require opening setup on the TV. Repeated code attempts are rate-limited. The endpoint cannot read back account credentials.
- SQLite cache and background catalogue/guide updates. A failed refresh keeps saved data. This does not make live video available without an Internet connection.
- One playback session per box, channel-change command coalescing, and up to two retries for an unsuccessful tune. No speculative background channel connections.
- Persistent future recording timers, guide selection or manual channel/date/time entry, configurable padding, and playback of saved recordings.
- Optional pCloud copies of recorded files, queued from the local USB drive and uploaded when the TV is idle, with retry status and no automatic deletion of local recordings.
- Signed GitHub Releases app updates with checksum verification, startup/15-minute polling, an available-update notice, idle-only installation, startup health checking and restoration of the previous app.
- Automatic application startup; LibreELEC's existing Kodi process supervisor restarts Kodi if it crashes. System updates are set to manual.

## Install or update, then connect

**Already running 0.2.0? Update over the air; no reflash is needed for 0.3.0.** Open **Updates → Check and download updates**, then install the downloaded version after stopping playback. The 0.2.0 background checker runs about every six hours; the manual check finds a published 0.3.0 sooner. Updating retains your account, favourites and recording timers.

For a new Pi or a box still on 0.1.0:

1. Use a spare microSD card, preferably 16 GB or larger. Flashing replaces its contents.
2. In Raspberry Pi Imager select Raspberry Pi 5, choose **Use custom**, and select `SofaTV-Pi5-0.3.0-preview.img.gz`. Select the microSD card and write/verify it. Skip OS customization if offered. The compressed file does not need manual extraction when supported by the imager.
3. Insert it into the Pi 5. Connect a micro-HDMI-to-HDMI cable from HDMI0 (nearest the USB-C power connector) to the TV, and the official 27W supply. Use an appropriately cooled case. Ethernet is optional.
4. Select that HDMI input. For wired networking, connect Ethernet and allow DHCP to supply an address. For wireless, choose the first-setup **Wi-Fi / Ethernet** button and follow the Wi-Fi steps below.
5. Once the box is connected, scan its setup QR code on a phone connected to the same home LAN and enter the provider's server address, username and password. Remote keyboard entry is also available. A phone on isolated guest Wi-Fi may not be able to reach the box.
6. Let channels load. The guide is optional provider data and may load later or be unavailable.
7. Enable HDMI-CEC in the TV's menu if necessary. If the TV's remote does not supply usable keys, use a USB receiver remote or keyboard for first testing.

A one-time reflash from 0.1.0 installs the signed update boot helper. Back up any settings you want to preserve first; flashing clears the selected card. The earlier image remains available locally.

For two TVs, use two independently configured boxes. Simultaneous viewing needs at least two provider connections. Leave boxes powered for an already-running interface when selecting the TV input. No automatic last-channel playback is enabled in this preview.

## Wi-Fi setup

Open **Wi-Fi / network setup** during first setup, or the corresponding network option in SofaTV Settings. The app opens LibreELEC’s existing network configuration; the OS handles scanning, saved Wi-Fi credentials and reconnection.

1. In LibreELEC settings, open **Network → Wireless Networks** and switch **Active** on.
2. Set **Wireless Regulatory Domain** to **Philippines (PH)**, or the country where the box is actually used.
3. Open **Connections**, select your Wi-Fi network, choose **Connect**, and enter its password.
4. Press Back to return to SofaTV. Its phone setup address/QR code appears once an address is available. Saved Wi-Fi reconnects on startup; Ethernet also works when plugged in.

Changing networks is blocked while a recording is active or due within ten minutes. Use a strong, stable Wi-Fi signal for high-bitrate channels. Wi-Fi support does not eliminate provider congestion or radio interference; physical Pi Wi-Fi and 4K throughput have not yet been validated. The app does not create a setup hotspot or bypass captive portals.

## Remote

| Control | Behaviour |
| --- | --- |
| Arrows / OK | Navigate and select a channel or category |
| Back while watching | Return to the SofaTV browser while video continues |
| Back while browsing with video playing | Return to full-screen playback |
| Menu / context menu / long OK when mapped by remote | Toggle the selected channel as a favourite |
| Info | Read the selected channel's upcoming programmes |
| Guide | Open the per-channel guide view |
| Channel up/down | Change channels within the current category/search/favourite list, where the remote sends supported keys |
| Stop | Stop playback |
| Keyboard fallback | Arrows, Enter, C for favourites, I for programme details, Page Up/Down while watching, X to stop, Home to return |

Remote keys vary by TV and receiver; HDMI-CEC mapping is not hardware-tested. The guide is a per-channel upcoming-programme view, not a time-grid EPG.

## Picture and audio

The default output is fixed **1080p60**, including downscaling higher-resolution video, to prioritize uncomplicated channel changes. A 4K television supports displaying HD content. In SofaTV Settings, **Picture: faster HD or 4K output** selects the TV's preferred output mode for 4K testing. This mode depends on the TV's HDMI capabilities/EDID and may briefly blank while changing. The TV's preferred mode is not guaranteed to be 4K on every connection; confirm in Display settings. Automatic per-channel refresh-rate switching is off. For mainly 50 fps content, choose a suitable 50 Hz display mode in system settings to avoid cadence judder.

Audio passthrough is off, with a stereo configuration for direct TV connection. HDMI audio selection and lip sync still need hardware testing. Pi 5 provides hardware HEVC decoding; H.264 and other common codecs rely on software decoding. No promise is made for demanding 4K H.264, VP9, AV1, Dolby Vision, or every interlaced stream.

## Data, storage and recovery

Account data stays on the box under `/storage/.kodi/userdata/addon_data/script.sofatv/provider.json` with restricted file permissions. It is not encrypted against someone who can physically read the card. Phone setup uses HTTP on port 8765 and should be used on the trusted home LAN. Provider URLs may also use HTTP if that is what the provider supplies. No SofaTV cloud account is required; pCloud is an optional recording destination with its own account authorization. Changing provider/account replaces the previous catalogue, guide, and favourites. A successful catalogue refresh updates the cache automatically every six hours.

The image uses a fixed **2 GiB STORAGE filesystem** and a 512 MiB boot partition. It deliberately omits LibreELEC's first-boot resize marker: the upstream resize workflow would recreate the filesystem and erase the preinstalled app. The remainder of a larger card is unused. Live-TV metadata fits in this allocation. Recordings must use a separately selected USB drive folder; this small system partition is not recording storage. Do not manually add `.please_resize_me` to this image.

Detailed Kodi logging is disabled because URLs can contain subscription credentials. No credentials, real channels, or demo provider settings are in the release image. If setup cannot obtain an IP address, check Ethernet/DHCP or open Wi-Fi / network setup to connect the wireless network. If the phone is isolated on guest Wi-Fi, use the main home Wi-Fi or the remote-entry fallback. Open Settings to renew the setup code or change the stream format. If the app does not open, Home has an **Open SofaTV** recovery button and **System settings**. Reflashing restores a clean setup and erases this card's saved account/favourites.

## Preview limits

Live TV and one-off recordings. Movies/series catalogues, catch-up, recurring/series recording rules, remote scheduling from outside the home, programme reminders, multi-box coordination, numeric channel entry and a full grid guide are not implemented. This image is for Pi 5 only; Pi 4 and Android/CoreELEC ports need their own builds. Internet/provider congestion can still cause buffering. No Pi performance or cold-boot timing benchmark has been claimed.

## Schedule a future recording

1. Connect a USB drive with enough free space. Prefer exFAT, NTFS or ext4; FAT32 has a 4 GB per-file limit. SofaTV does not format drives. At 10 Mb/s, allow roughly 4.5 GB per hour plus padding; actual provider bitrates vary.
2. Highlight the channel, open **Recordings → Recording folder**, and select an existing folder on that USB drive, normally under `/var/media/`. The folder gets a small hidden identity marker so a missing drive cannot silently redirect recording into the system partition.
3. Set **Provider connection limit** to the connections allocated to this box (1–4). With one connection, recording takes priority and live playback stops. Watching another live channel while recording needs two connections. For two boxes, budget the subscription's total across both boxes and other devices; boxes do not coordinate quotas.
4. Open **Recordings → Schedule selected channel from guide**. Choose the event, then padding. The Sports option starts five minutes early and ends thirty minutes late. It does not track overruns automatically.
5. If the provider has not published that event in its guide, choose **Schedule selected channel manually**, enter a title and the start/end using `YYYY-MM-DD HH:MM`. Times use the box's local timezone, configured as **Asia/Manila**. The software accepts guide data within a 14-day horizon, but cannot create missing provider entries. Manual timers can be entered up to a year ahead, with a maximum 48-hour event duration.
6. Leave the box powered, online, with the drive connected. The TV may be off if its power behaviour leaves the Pi running. Confirm the box clock is correct. Timers persist across restarts; restarting during an event can resume only its remaining portion. The Pi records locally; pCloud upload happens afterward. There is no wake-from-power-off or recording performed by a remote cloud server.
7. Open a finished or partial entry in **Recordings** to play it. Interrupted streams can produce several `.ts` parts, played in sequence. Cancelling keeps existing files. Delete unwanted files from the USB drive using a computer; there is no delete/retention UI yet.

TS recording copies the original transport stream. HLS recording uses the included official LibreELEC FFmpeg Tools with `-c copy`, preserving compressed video/audio without encoding. Encrypted/DRM streams and all provider formats are not guaranteed. Provider/network interruptions can still cause gaps or failed recordings. Timers reject recording overlaps beyond this box's configured connection budget, including padding. The recorder stops when free drive space falls below 512 MiB, so plan capacity in advance. A detached drive causes a visible failed/partial result; reconnect it and schedule again rather than expecting an automatic retry after a drive failure.

## Save recordings to pCloud

Recording always starts on the selected **local USB drive**, even when pCloud is enabled. This keeps a slow or interrupted Internet upload from stopping live capture. Keep enough local space for the full event and its padding.

1. Open **Recordings → pCloud uploads: Connected/Not linked → Link/relink with computer**. Run `python3 tools/link_pcloud.py --credentials /private/pcloud-link.json` on the computer and the pairing information shown on the TV. The credential file stays on your computer; do not attach it to a public release. Use the account’s correct API region: **US** (`api.pcloud.com`) or **EU** (`eapi.pcloud.com`). A token for one region is not interchangeable with the other.
2. Choose **Enable** if uploads are paused. **Pause**, **Retry** and **Disconnect** are available in the same pCloud menu. Recorded files are queued after capture stops, including partial recordings with saved video. The destination is **SofaTV Recordings**, with a separate identifiable folder for each recording and its `.ts` parts/programme information.
3. Leave the Pi powered, online and the USB drive attached. Uploads run when playback and recordings leave the box idle; they pause when the TV becomes busy. Cloud status/retry controls are available in the app.
4. If Wi-Fi or pCloud is unavailable, the local files stay in place and the persistent queue retries later with a delay. An interrupted file upload may start that part again; this is not byte-range resumable upload. Deterministic remote names avoid creating a new duplicate name on every retry.
5. Confirm the uploaded recording in pCloud before removing any local copy. SofaTV **never automatically deletes local recordings**, including after a successful upload. Removing the drive or deleting files before upload finishes prevents those files from being uploaded.

pCloud authorization is stored only in local restricted-permission userdata (`pcloud.json`), separate from the IPTV account. Uploads use HTTPS to the chosen pCloud API host. The public Pi image, app update ZIP and source archive do not include account credentials or access tokens. As with the IPTV account, local permissions do not encrypt a token against someone who can read the card. Use the pairing/link flow only on a trusted LAN and reconnect pCloud if its authorization is revoked.

pCloud copies are ordinary files in the account. They do not make SofaTV able to record while the Pi is powered off, recover missing video, or stream a recording directly into pCloud without local storage. Cloud-only playback/library browsing and automatic local retention policies are outside this preview.

## Updates over the Internet

The configured public feed is **[knightblaster/sofatv-updates](https://github.com/knightblaster/sofatv-updates/releases)**. No GitHub token is stored on the box. This image contains a public Ed25519 verification key; the private signing key stays with the maintainer. Merely changing the repository cannot authorize someone else's signing key.

- The box checks at startup and then about every **15 minutes**, with up to one minute of jitter. Failed checks retry with bounded backoff. Checks/downloads are deferred near recordings. **Updates → Check and download updates** starts a manual check.
- Publishing a newer signed **Latest GitHub release** makes it available to connected boxes. This is outbound polling, **not true push**: no inbound port, always-connected broker or remote shell is required. A box that is offline discovers the release after it reconnects; publishing alone cannot update a powered-off box.
- A downloaded version produces an in-app notice, once for that version, directing you to Updates. The same verified staged ZIP is reused on later polls instead of downloading it repeatedly.
- Installation is **manual by default**. Choose **Install downloaded update** after stopping playback. Installation is refused during recording or when a recording is due within ten minutes. The app restarts; your account, favourites, timers, pCloud settings and USB recordings are retained.
- **Automatic installation is opt-in.** Set **Updates → Install automatically when idle: On/Off** to On to enable it (the default is Off). Once enabled, a downloaded newer version installs only when the current safety checks permit an app restart. It must not interrupt active playback or active/imminent recording. Leave it off if you want to choose every restart yourself.
- The boot helper verifies the staged signature/checksum again, saves the previous app, and activates the two SofaTV add-ons. If the updated interface/service fails its startup health check, the supervisor restarts it and the helper restores the previous version. **Restore previous app version** also provides manual rollback after a successful update.
- This updater covers the **SofaTV app and shell**. LibreELEC, kernel, firmware, the stable helper and FFmpeg dependency are outside its scope. OS/bootstrap upgrades need a separately validated image or maintenance procedure. Automatic LibreELEC system updates remain disabled.
- **0.2.0 → 0.3.0 works over the air**, using the existing helper and trust key. Until 0.3.0 is installed, that box keeps its older six-hour poll interval; use a manual check to get the release sooner. **0.1.0 needs a one-time reflash**, because it lacks this boot helper.

See [MAINTAINING.md](MAINTAINING.md) for preparing and signing the next release. Keep the signing key backed up privately; losing it prevents these images trusting new app releases.

## Rebuild

On Linux with Python 3.9+, OpenSSL, `mkfs.ext4` and `e2fsck`, download the exact official base image from https://releases.libreelec.tv/LibreELEC-RPi5.aarch64-12.2.1.img.gz. The builder verifies its pinned SHA256 before using it. If using the Git checkout, first run `python3 tools/fetch_ffmpeg.py` to restore the pinned official recording dependency. The source ZIP includes it. Run:

```sh
nice -n 10 ionice -c 3 python3 tools/build_image.py \
  --base /path/to/LibreELEC-RPi5.aarch64-12.2.1.img.gz \
  --output /path/to/SofaTV-Pi5-0.3.0-preview.img.gz \
  --work /path/to/build-work
```

The builder is rootless and accepts regular files only. It never opens a block device or flashes a card. It copies the boot partition unchanged, builds the configured ext4 storage, checks that filesystem, assembles the MBR image, compresses it, and writes a checksum/manifest. A normal rebuild needs no Pillow; it uses the included XML and textures. To regenerate original UI textures/XML, install Pillow in a separate development environment and run `python3 tools/make_ui.py` before rebuilding.

Run `python3 -m unittest discover -s tests -v` for the backend tests. HTTP integration tests need permission to bind a temporary loopback socket. See `VALIDATION.md` for the exact checks completed. The full base-system source and component licenses are linked in `THIRD-PARTY-NOTICES.md`.
