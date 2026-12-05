# Validation · 5 December 2026

## 0.3.0 work and checks

- Added app-level startup/15-minute update polling with jitter, persistent once-per-version notices and optional idle-only automatic installation. Manual installation remains the default.
- Added reuse of a previously staged package only after checking a freshly verified signed manifest and the cached package size/SHA256. The manifest/bootstrap format remains compatible with the 0.2.0 boot helper.
- **14 targeted policy/cache tests pass**: startup/jitter/manual checks, recording deferral, bounded outage backoff, persistent notices, opt-in/safety gating, malformed settings, verified ZIP reuse, tampered local package redownload, invalid new feed signature rejection and refresh of signed metadata for unchanged bytes.
- Wi-Fi setup uses LibreELEC’s existing controls and retains Ethernet. The app does not itself validate the Pi’s Wi-Fi radio or throughput.
- pCloud support uses a persistent queue from local recorded files, region-specific HTTPS APIs, idle upload and retry logic. Local files are retained. Account secrets must remain outside all public artifacts.

## Completed for 0.3.0

- All **77 tests pass** in 13.032 seconds, including persistent timers, TS/HLS capture, Wi-Fi launcher/recording guards, cloud streaming/retries/account isolation, real loopback PIN pairing, local linking-tool security, signed updates and prevention of automatic reinstall loops after rollback.
- Native Kodi 20.5 rendered the updated first-setup Wi-Fi button, scheduled recording/pCloud menu and update controls. The desktop-only shell API adjustment remains confined to this test profile.
- The actual background service scheduled and finished a synthetic recording (8,663,040 bytes), then automatically uploaded the video and programme metadata to the authorized real pCloud account. ffprobe identified H.264 1280×720 and AAC; local files were preserved.
- A separate 1,908,388-byte synthetic file and metadata also passed the real streaming upload queue. Only synthetic media was uploaded. The local linking tool successfully paired the running native service with the existing pCloud login; no credential was returned to its browser or printed.
- The public image and signed app update package are built without credentials. A separately named, restricted local image is personalized with the user's pCloud connection; it is excluded from GitHub, source ZIP and public checksums.
- See build-manifest.json and release-validation.json beside the release for final filesystem, archive, source-content and published-feed verification. Physical Pi testing remains outstanding.

## Completed for 0.2.0 · 27 November 2026

- 33 Python tests pass in 8.302 seconds. Coverage includes concurrent first-start database initialization, configuration/catalogue/pairing behaviours, persistent timers, padded overlap limits, missing-drive rejection, restart recovery, live-viewing priority, actual MPEG-TS capture, actual HLS-to-TS stream copying using host FFmpeg, update signature/hash/path checks, successful activation, failed-health rollback, manual rollback and a simulated interrupted activation journal.
- The fresh native desktop test exposed a SQLite WAL initialization race between the interface and service. Schema setup now uses an advisory file lock; the four-thread regression test and native restart pass.
- Updated interface rendered in isolated Kodi 20.5 at 1920×1080. Recordings and Updates navigation/dialogs visually checked. Only the desktop test profile's shell GUI dependency was lowered to 5.16; the delivered Pi image retains 5.17 for Kodi 21.3.
- A future timer was scheduled against a simulated Xtream provider while the actual native background service was running. It started automatically and finished with status COMPLETE, saving 16,411,648 bytes. ffprobe identified H.264 1280×720 and AAC streams. The synthetic source's pacing does not represent provider performance.
- The pinned official LibreELEC 12.2.1 Pi 5 base was verified by SHA256. The assembled 512 MiB FAT boot partition is byte-for-byte unchanged. The new 2 GiB ext4 STORAGE passed e2fsck, and the compressed image passed gzip integrity checking.
- Inspected the assembled filesystem: stable boot helper, signed-update verification key, systemd Kodi drop-in, latest app sources and enabled add-ons are included. FFmpeg/ffprobe retain executable mode 0755. The seed contains no provider.json, private signing key, recording data or destructive first-boot resize marker.
- Original 0.1.0 artifacts remain unchanged.

## Hardware/provider validation still required

- This image has **not booted on a physical Raspberry Pi 5**. Pi boot, systemd health-check/restart integration, ARM FFmpeg shared-library loading and physical power-cut recovery need testing.
- Pi hardware decoding, 4K playback, interlacing, cooling, HDMI picture/audio/EDID, TV input switching and HDMI-CEC remote mappings need the actual Pi and TVs. Built-in Wi-Fi scanning, country/channel selection, saved-network reconnection, signal loss/recovery and simultaneous recording/upload behaviour also require the physical Pi.
- The real provider's catalogue, EPG, TS/HLS variants, allowed connections and outage behaviour are untested. There is no measured Pi channel-change, boot-time, buffering or long-recording benchmark.
- End-to-end long-duration USB recording followed by pCloud upload still needs real-device/provider/network testing. A mock API or small live upload does not establish performance for multi-gigabyte recordings.
- Tests exercise the rollback state machine and filesystem logic; they do not certify storage against sudden power loss or hardware failure. App-only rollback does not roll back OS changes.

The screenshot contains synthetic channels. No subscription or channels are supplied. See build-manifest.json for the exact image checksum and size. The GitHub feed is verified separately in release-validation.json after publication.
