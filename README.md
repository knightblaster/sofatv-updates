# SofaTV 1.0 RC1 · Raspberry Pi 5

SofaTV is a remote-operated Xtream live-TV and DVR appliance built on LibreELEC 12.2.1 / Kodi 21.3. This is the **first 1.0 release candidate**, with numeric app version **0.99.1** and release tag **v1.0.0-rc.1**. It is not a hardware-qualified stable 1.0 release: physical Pi boot, the two target TVs/CEC remotes, the real IPTV provider and the seven-day soak test remain outstanding.

The [candidate release](https://github.com/knightblaster/sofatv-updates/releases/tag/v1.0.0-rc.1) is a GitHub **prerelease**, not Latest. The existing stable feed remains on 0.3.0. See [FEATURE-MATRIX.md](FEATURE-MATRIX.md) for the original 17-area roadmap and its implemented, partial and deferred items, and [VALIDATION.md](VALIDATION.md) for evidence and remaining gates.

## What is in the candidate

- Dedicated native TV home, live-channel browser, grid programme guide, programme details and recording-library screens. Recent/favourite channels, Continue Watching, channel/programme/recording search and visible recording states.
- Channel rename/number/hide controls, guide-ID mapping, remembered navigation, larger text, high-contrast focus and optional last-channel startup.
- Playback controls for pause/seek/Go Live, Record Now, previous channel, audio/subtitle tracks, synchronization and picture shape. Essential actions are reachable without a long press; TV-specific CEC mapping still needs testing.
- Record Now, guide/manual timers, padding, editable future timers, recurring series/keyword/weekly rules, duplicate handling, priorities and conflict choices. A rule can persist beyond the currently downloaded guide.
- Recording views for Recorded, Upcoming, Recording, Failed and Cloud; playback while capture continues, resume/watched state, keep-forever and explicit local/cloud deletion choices.
- Optional bounded local live-pause buffer. Recordings are captured as compressed-copy parts, normally about 15 seconds with a 64 MiB TS size cap. Actual HLS boundaries depend on stream keyframes. Part duration metadata supports one recording timeline across local and cloud playback.
- pCloud upload checkpoints per part, checksum verification, cached whole-home recording inventory, cloud playback through a loopback HLS proxy, and verified downloads. Local files are retained unless explicitly removed or an eligible cleanup operation is requested.
- Storage capacity estimates, settings-only backup/restore, optional Settings PIN and credential-free diagnostics.
- Signed app/shell OTA, startup/about-15-minute checks, Stable/Beta channels, opt-in idle installation, optional maintenance hours and rollback protection.

## Fresh installation

1. Use a spare microSD card, preferably 16 GB or larger. Flashing erases the selected card. In Raspberry Pi Imager choose **Use custom**, select the candidate `.img.gz`, then write and verify. Skip OS customization.
2. Insert the card into a Pi 5, connect HDMI0 (nearest USB-C) to the TV, a suitable cooled case and power supply. This image is Pi 5 only; Pi 4 and Android/CoreELEC ports need separate builds.
3. Ethernet works with DHCP. For Wi-Fi select **Wi-Fi / network setup** on the first screen. In LibreELEC **Network**, enable Wireless Networks and set the regulatory domain to the actual country; in the Philippines choose PH. Under **Connections**, select the Wi-Fi name and connect with its password. Return to SofaTV once connected.
4. Scan the setup QR code with a phone on the same trusted LAN and enter the provider's Xtream server, username and password. Remote-keyboard entry is also available. Pairing codes expire and are rate-limited. Guest-network isolation can prevent phone pairing.
5. Connect a USB/SSD recording drive and choose an existing folder under **Settings → Recording storage and connection budget**. SofaTV does not format drives. The drive-identity marker prevents a missing drive from silently redirecting capture to the system partition.
6. Enable HDMI-CEC on the TV if needed. Have a USB receiver remote or keyboard available for initial hardware testing.

The generic public image/source/app ZIP contain no account credentials. A separately prepared personalized image may contain a pCloud token and must stay private: never upload or share it. Neither account file is encrypted against someone reading the card. No channels or IPTV subscription are supplied.

## Guide, recording and sports

Open **Guide** for the channel/time grid. Choose a programme for Watch, Record or recording-rule actions. Use **Record Now** from playback controls, or the recording library's manual timer when the provider has not supplied the future event.

Manual times use the box's local timezone, configured as **Asia/Manila**. Keep the clock accurate and synchronized. The service avoids starting timers with an obviously unset clock; that is not proof that a plausible but wrong timezone/time is correct. Keep the Pi powered and online and the selected drive attached. There is no recording performed by a remote cloud server, wake-from-power-off guarantee or recovery of video missed during a power/provider outage.

Normal padding is two minutes before/fifteen after; the sports choice is five before/thirty after. You can extend a running recording. **Padding is not automatic sports-overrun detection.** Keyword rules can match a team or programme phrase, but a dedicated sports-discovery page and external live-event status are not included.

Series/new-only decisions depend on provider metadata. New-only rules wait when usable episode identity/new-status data is absent; they must not silently guess that every airing is new. Weekly rules provide a guide-independent alternative. Guide schedule changes and duplicate handling can only be as reliable as their source metadata.

Set the provider connections **allocated to this box**, between one and four. Overlaps include padding. Conflicts offer information and an explicit preference over lower-priority future timers; active recordings are protected. Recording takes priority over independent live viewing when no connection remains. Buffered viewing and capture of the same channel share their incoming source when available. Two boxes and other devices still share the subscription's total: **a household connection coordinator is not implemented**.

Capture uses stream copy, not video encoding. Interrupted streams produce partial results and may resume only the remaining event. TS parts rotate around 15 seconds or 64 MiB; HLS segments may be longer to respect keyframes. A recording appears as one item rather than requiring the user to manage part files. Local and cloud HLS playback use discontinuities between parts where appropriate.

## Optional live pause / rewind

Enable **Settings → Picture and playback → Timeshift** after selecting the recording drive. The default is Off. The change applies on the next tune.

Timeshift creates a local compressed-copy buffer, bounded by time and storage (defaults: 30 minutes / 2 GiB). It adds startup buffering and live delay; it is a tradeoff against the fastest direct channel tune. Pause/rewind can use only video already captured into the buffer. Go Live returns to the newest available video. Switching channels discards that channel's temporary buffer unless it is needed by recording. It is not provider catch-up and cannot recover earlier video that was never received.

The live-pause HLS target is roughly three seconds per segment; keyframes and source behaviour affect actual readiness and delay. Recording chunks use a separate approximately fifteen-second target. Native desktop testing has confirmed seekable replay, a reached rewind target, pause, Go Live without another provider connection, and shared watch/record capture with a peak of one provider connection. An injected buffer-source failure fell back to direct viewing and left the recording honestly partial. Physical Pi storage load, codec behaviour, long pause/seek and simultaneous capture still need qualification. No zero-buffering or universal tune-time claim is made.

## Library, storage and cleanup

The recording library separates active/future/finished/failed/cloud content, saves local resume state, marks sufficiently completed playback as watched and supports keep-forever. Chase playback can start from closed segments while capture continues; the first usable segment may take time to arrive. An interrupted recording remains visibly partial.

Capacity is estimated from bitrate, padding and pending timers; it cannot guarantee future provider bitrates. Reserve at least 512 MiB plus the expected event/buffer size. Prefer exFAT, NTFS or ext4. Bounded recording parts reduce FAT32 single-file problems, but filesystem/drive behaviour still needs testing.

Deleting a local copy keeps the cloud copy; cloud deletion is an explicit separate action and keeps local video. Keep-forever and active recordings are protected. **Remove old watched local copies · verified cloud only** is an explicit age-based cleanup operation. It checks verification and keep/watched state. No cleanup is enabled by default; an upload alone does not silently remove local video.

## pCloud

Record on USB first, then upload when idle. Connect pCloud through **Settings → pCloud connection** / the recording library's pCloud controls. A generic installation can be linked from a computer using:

```sh
python3 tools/link_pcloud.py --credentials /private/pcloud-link.json
```

The private JSON supplies the authorized host/token/token type. The localhost helper asks for the Pi's LAN address and temporary TV code; it never renders the token into the page. US and EU API hosts are supported. Personal provisioning files belong outside the repository and release assets.

Uploads use `nopartial`, deterministic folders/names and a persisted per-file queue. Each completed part is a checkpoint: an interrupted part retries from its beginning, not a claimed byte-offset resume. Uploaded content is checksum-verified (US SHA1; EU SHA256) before it can qualify for verified cleanup. Older 0.3 uploaded rows are unverified until checked against retained local files.

A recording manifest publishes only after its parts verify. Other boxes on the same account discover those manifests into a local cache; an independent second profile has discovered a two-part shared recording in the real-account synthetic check. Cloud views remain browsable while offline, although uncached playback/download requires a working connection. The loopback HLS proxy obtains fresh expiring pCloud links for each segment/read/seek and does not put account tokens or remote signed links into Kodi playlist paths. Verified downloads retain the remote copy.

This is **shared recording inventory**, not full two-TV synchronization: favourites, watch/resume state and recording ownership are not synchronized across boxes. Legacy 0.3 cloud folders without a verified manifest are not automatically assumed to be verified 1.0 library entries. Cloud upload is not remote/offline recording and does not remove the local-drive requirement.

## Settings, backup and recovery

The optional 4–8 digit **Settings PIN** guards entry to SofaTV settings. It is not a per-channel/adult-content parental-control system. Larger text, high-contrast focus and optional startup on the last channel are in **Accessibility and startup**.

**Backup and recovery** exports preferences, channel organization, favourites, recurring rules and available library metadata in a restricted settings ZIP. Logins, raw recording files and a full one-off timer/device image are not included. Restore validates the account and archive before applying supported settings and requires an idle box. A restricted local recovery journal restores the prior database rows and exact preference files after an interrupted restore, before the playback/cloud services start. Malformed or wrong-account journals stop startup for recovery; they are retained. Physical power-loss behaviour still needs testing. Back up video and credentials separately if needed.

Diagnostics deliberately omit provider URLs, usernames, tokens, raw logs and LAN addresses. Detailed Kodi logs remain disabled in the image because playback URLs can contain subscription details. Advanced OS display/audio/remote controls remain accessible for troubleshooting; the first-run network configuration still uses LibreELEC's native controls.

The default output is fixed 1080p60. **Use TV preferred resolution / 4K** selects the TV's advertised preferred mode for testing; confirm the actual mode in Advanced display settings. Refresh-rate/audio and codec qualification remain outstanding. Pi 5 advertises hardware HEVC decoding; this does not certify all 4K codecs, HDR modes, interlacing or simultaneous streams.

## Updates and candidate policy

- Stable is the default channel and uses GitHub Latest. This candidate is a **prerelease**, so it does not replace 0.3.0 on that feed.
- Beta is opt-in on this new app and inspects a bounded set of published releases, including candidates, selecting only a compatible, signed, newer numeric app version. Drafts and unsigned/wrong-repository assets cannot authorize an install.
- The box checks at startup and about every 15 minutes with jitter/backoff; a manual check is available. This is polling, not an instant push. Offline/powered-off boxes wait.
- Installation is manual by default. Optional idle installation also observes its local-time maintenance window, playback/uploads, active or imminent recordings and rollback guards. Manual install still obeys the playback/recording safety gates.
- Changing channels clears the old staged install selection, so opting out of Beta cannot leave a previously downloaded beta queued for automatic installation.
- The signed package replaces only the two SofaTV add-ons. Accounts, recordings and trusted helper/key remain outside it. Failed startup can restore the prior app. App rollback is not a whole-disk/power-loss guarantee.
- OS/kernel/firmware, FFmpeg tools and the stable boot helper need **separate maintenance and validation**. This is not full-system OTA.

The v0.2 numeric signed-version/bootstrap format is retained. This user-facing **SofaTV 1.0 RC1** uses app/manifest version `0.99.1`, tag `v1.0.0-rc.1` and package `SofaTV-app-0.99.1-rpi5-aarch64.zip`. A later RC uses a higher numeric version such as `0.99.2`; qualified stable uses `1.0.0`. Each is a strictly newer version for the existing updater. Never change code under an already installed numeric version; see [MAINTAINING.md](MAINTAINING.md).

Existing 0.2/0.3 clients have no Beta selector and do not discover this prerelease through Latest. Use the candidate image for first testing, or a separately validated signed migration procedure. A 0.1 image additionally lacks the signed helper and needs a one-time flash. Do not promise that simply publishing a prerelease signals old stable clients to install it.

## Rebuild and source

On Linux with Python 3.9+, OpenSSL and e2fsprogs, restore the pinned dependency in a Git checkout with `python3 tools/fetch_ffmpeg.py`, then build from the exact official LibreELEC base:

```sh
nice -n 10 ionice -c 3 python3 tools/build_image.py \
  --base /path/to/LibreELEC-RPi5.aarch64-12.2.1.img.gz \
  --output /path/to/SofaTV-Pi5-1.0.0-rc.1.img.gz \
  --work /path/to/build-work
```

The rootless builder opens regular files only, retains the official boot partition and creates a fixed 2 GiB STORAGE filesystem. The remainder of a larger card is unused; recordings/timeshift belong on USB. Do not add LibreELEC's destructive first-boot resize marker. Never point the builder at a block device.

Tests: `nice -n 10 ionice -c 3 python3 -m unittest discover -s tests -v`. HTTP integration tests need local socket permission. Original source, modified Estuary attribution and dependency/source links are in [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md). No Pi-specific performance claim follows from host tests.

## Deliberate gaps

No VOD movies/series catalogue, provider catch-up, multiview/PiP, automatic commercial skipping, automatic sports-overrun detection, authenticated away-from-home access, casting/voice integrations or non-Pi-5 port is supplied. Fully synchronized favourites/resume state and household stream coordination also remain outside this candidate. See the feature matrix before treating it as complete parity with mature TV/DVR products.
