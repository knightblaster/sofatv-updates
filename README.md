# SofaTV 1.5 RC2 · Raspberry Pi 5

SofaTV is a remote-operated Xtream live-TV and DVR appliance on LibreELEC 12.2.1 / Kodi 21.3. This candidate emphasizes TV usability and repeatable QA. The public tag is **v1.5.0-rc.2**, with numeric app version **1.4.92**. Physical Pi/TV/provider qualification and a seven-day soak are required before stable 1.5.

[Release and public image](https://github.com/knightblaster/sofatv-updates/releases/tag/v1.5.0-rc.2) · [Feature scope](FEATURE-MATRIX.md) · [Validation](VALIDATION.md) · [Repeatable QA](QA.md)

## Memory changes in RC2

The original desktop smoke omitted the Pi image's existing allocator setting. Matching the official ARM profile (`MALLOC_MMAP_THRESHOLD_=8192`) kept the same short playback test near308 MiB; an additional arena limit gave no benefit, so the image preserves vendor defaults.

RC2 fixes separately reproduced application retention: normal remote actions and screen requests use persistent owners, native control wrappers are reused, and Home closes owned windows instead of hiding a still-running modal. Nested picker workflows cancel cleanly; first-run and font reentry restore visible focus. See [the investigation](MEMORY.md) and measured release evidence in [Validation](VALIDATION.md).

The fresh image includes direct remote mappings. App/skin OTA carries the application fixes, while retaining older/custom userdata keymaps. Legacy RunScript shortcuts remain functional through a minimal forwarder; the desktop SDK still showed a small per-invocation cost. Use the replacement image for the complete tested remote profile.

## New in 1.5

- A Home dashboard shows Continue Watching, favourite/recent channels, On Now and upcoming recordings together. It uses cached artwork, useful text fallbacks and actionable empty states.
- Playback has a compact primary strip, a seekable recording/replay timeline, explicit Live/Replay/Paused state and a More menu. Direct live playback does not invent a seekable timeline; buffered live shows its captured range. Rewind switches to the captured replay snapshot without another provider connection.
- The library groups local recordings globally by an actual series rule or exact normalized programme title. Episode identifiers appear only when supplied. Progress, watched/keep state and On USB / verified backup / cloud-only / pending / failed states distinguish availability from protection. Local and cloud deletion remain separate, confirmed actions.
- Guide navigation preserves its time anchor, returns to the selected event after details, shows recording/budget information and works with arrows, OK and Back.
- Branded settings, confirmations, recording review and date/time/day/duration pickers replace routine typed date syntax. An optional setup checklist covers network, account, USB, pCloud and remote use. Advanced OS controls remain available.
- Help / status offers cached health information and recovery actions. Sensitive settings still respect the optional Settings PIN. Larger text, high-contrast focus and international body fonts are included.
- Repeated Record Now requests reuse the current capture without silently extending it. Continue Watching filters before paging, and local library metadata uses batch queries. Cloud group headers avoid probing every USB file.
- A repeatable, isolated native QA harness drives remote journeys, records visible focus/Back/cancellation, captures screenshots and compares reviewed baselines. Synthetic fixtures, a host scale benchmark, an endurance runner, CI host checks and a physical qualification template accompany the source.
- Small rotating local event records help diagnose tune timing, recording/upload states and recovery. They accept only fixed event/field schemas, never arbitrary URLs, tokens or titles. Diagnostics export these filtered events; nothing is sent remotely.

## Flash and set up

1. Use Raspberry Pi Imager → **Use custom** and select `SofaTV-Pi5-1.5.0-rc.2.img.gz`. Prefer a spare 16 GB or larger microSD. Writing erases the selected card. Skip OS customization.
2. Connect HDMI0 (nearest USB-C), a suitable power supply and cooled Pi 5 case. This image is Pi 5 only.
3. Ethernet uses DHCP. For wireless choose **Wi-Fi / network setup**. In LibreELEC Network enable Wireless Networks, set the actual country (Philippines: PH), then select the network under Connections and enter its password.
4. Scan the TV setup QR on a phone on the same network, enter the displayed temporary code and supply your Xtream server/username/password. Remote account entry is also available. Your own subscription is required.
5. Use **Settings → First-run checklist** to choose a USB recording folder, confirm the provider connections allocated to this box, link pCloud and check the remote. Keep the Pi powered and online for future timers, even if the TV is off.
6. For candidate OTA fixes select **Settings → Software updates → Release channel → Beta**. Stable remains the default; it does not discover this prerelease.

The public image contains no account credentials. To link pCloud from a computer use `python3 tools/link_pcloud.py --help`; the helper supports the existing verified desktop-account workflow and PIN-protected LAN linking. A personalized pCloud-linked image is local-only and contains an account token: never publish or share it.

## Watching and recording

Arrows move focus, OK selects and Back returns. OK/Info while watching opens playback controls. Left/right step through captured replay or a recording. Essential actions do not require coloured buttons or long presses; exact HDMI-CEC keys still require TV testing.

Choose an event in Guide to watch, record one airing or create a series/keyword rule. Manual and weekly timers use remote-friendly pickers. Review the channel, dates, duration and padding before confirming. Sports padding adds time before/after the scheduled event; extension is manual, not automatic overtime detection. Provider guide/episode/new-airing data determine rule quality. Conflicts respect the configured connection allowance and protect active captures.

The library provides Recorded, Upcoming, Recording, Failed and pCloud views. Select a programme group to view its recordings; Back returns to that group. Resume, watched/keep controls, extension, download and separate local/cloud deletion are contextual. Long recordings use compressed-copy parts, normally about 15 seconds; direct TS capture also has a 64 MiB part cap. HLS part size depends on bitrate and keyframe boundaries. Early chase playback waits for a closed segment.

Enable **Settings → Picture and playback → Timeshift** after selecting USB storage. Direct live remains the faster-tuning option. The bounded live buffer only contains video captured since it started. Replay uses a frozen seekable window; EOF or storage pressure may return to live. Its behind-live estimate includes the age of that snapshot. Failure can leave a partial recording; missed video cannot be reconstructed.

## pCloud and storage

Finished parts upload when idle. A part is marked backed up only after its remote checksum verifies; interrupted work retries the current bounded part, not a byte offset. Local video stays unless explicitly deleted or an eligible opt-in cleanup is requested. Another linked box can discover the shared recording inventory, but favourites/resume positions and stream budgets remain per box.

Cloud metadata is cached for browsing, with a visible 2,000-recording inventory cap for this candidate. Playback refreshes private links through a loopback proxy and verified downloads check every file. No cloud recording occurs while the Pi is off. Quota, revocation and very large transfers still require physical/long-duration qualification.

The image has fixed **2 GiB system storage**; the rest of a larger card is unused. Use USB for recordings and timeshift. Prefer exFAT, NTFS or ext4. Reserve space and free-hours estimates depend on actual bitrate. Keep-forever and verified/watched cleanup guards prevent routine retention from deleting protected video.

## Updates and recovery

Signed app/shell OTA checks at startup and about every 15 minutes, with jitter/backoff. This is polling, not instant push. Automatic idle installation is opt-in and observes maintenance hours, playback, cloud work and active/imminent recordings. Failed startup can restore the prior app; settings, accounts and recordings sit outside the replaced add-ons.

The numeric candidate sequence is **1.4.91 → 1.4.92 → stable 1.5.0**. Existing Beta-enabled 1.0 RC1 clients can discover it. Older stable clients without a Beta selector continue to use Latest 0.3.0; use the fresh image for initial testing. Never replace published bytes under an already installed numeric app version.

OS/kernel/firmware, FFmpeg and the trusted helper require separate maintenance. This is not whole-system OTA. Settings-only backups exclude account logins and video. A journal restores interrupted settings changes before playback/cloud services start. The Settings PIN protects settings; it is not a household profile or per-channel parental-control system.

## QA and rebuild

See QA.md for native desktop journeys, synthetic edge cases, baseline review, scale/endurance tools and physical acceptance. CI runs host unit/integration tests and source-delivery checks. A higher test count or desktop screenshot cannot certify Pi boot, HDMI/CEC, Wi-Fi, decoding, response time or power-loss behaviour.

Rebuild on Linux with Python 3.9+, OpenSSL and e2fsprogs. A clean Git checkout restores the pinned ARM tools with `python3 tools/fetch_ffmpeg.py`. Then:

```sh
nice -n 10 ionice -c 3 python3 tools/build_image.py \
  --base /path/to/LibreELEC-RPi5.aarch64-12.2.1.img.gz \
  --output /path/to/SofaTV-Pi5-1.5.0-rc.2.img.gz \
  --work /path/to/build-work
```

The rootless builder opens regular workspace files only, preserves the official boot partition and verifies its checksum and ext4 filesystem. It never flashes a device. Do not add the destructive first-boot resize marker.

No VOD/catch-up catalogue, multiview, automatic commercial skip, automatic sports-overrun detection, away-from-home service, household sync/stream coordination or non-Pi-5 port is included. Existing licenses and pinned dependency/source links are in THIRD-PARTY-NOTICES.md.

Legacy/imported recordings can have seeking limits. A single long TS part can reset to its beginning after an apparent seek, and older HLS recordings that reset timestamps in every part can reach EOF when resuming or seeking. Keep those recordings and test from the beginning before relying on resume. This candidate preserves their video; new HLS capture uses continuous timestamps and normal approximately 15-second parts, with native evidence recorded separately.