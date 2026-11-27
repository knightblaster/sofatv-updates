# Validation · 27 November 2026

## Completed for 0.2.0

- 33 Python tests pass in 8.302 seconds. Coverage includes concurrent first-start database initialization, configuration/catalogue/pairing behaviours, persistent timers, padded overlap limits, missing-drive rejection, restart recovery, live-viewing priority, actual MPEG-TS capture, actual HLS-to-TS stream copying using host FFmpeg, update signature/hash/path checks, successful activation, failed-health rollback, manual rollback and a simulated interrupted activation journal.
- The fresh native desktop test exposed a SQLite WAL initialization race between the interface and service. Schema setup now uses an advisory file lock; the four-thread regression test and native restart pass.
- Updated interface rendered in isolated Kodi 20.5 at 1920×1080. Recordings and Updates navigation/dialogs visually checked. Only the desktop test profile's shell GUI dependency was lowered to 5.16; the delivered Pi image retains 5.17 for Kodi 21.3.
- A future timer was scheduled against a simulated Xtream provider while the actual native background service was running. It started automatically and finished with status COMPLETE, saving 16,411,648 bytes. ffprobe identified H.264 1280×720 and AAC streams. The synthetic source's pacing does not represent provider performance.
- The pinned official LibreELEC 12.2.1 Pi 5 base was verified by SHA256. The assembled 512 MiB FAT boot partition is byte-for-byte unchanged. The new 2 GiB ext4 STORAGE passed e2fsck, and the compressed image passed gzip integrity checking.
- Inspected the assembled filesystem: stable boot helper, signed-update verification key, systemd Kodi drop-in, latest app sources and enabled add-ons are included. FFmpeg/ffprobe retain executable mode 0755. The seed contains no provider.json, private signing key, recording data or destructive first-boot resize marker.
- Original 0.1.0 artifacts remain unchanged.

## Hardware/provider validation still required

- This image has **not booted on a physical Raspberry Pi 5**. Pi boot, systemd health-check/restart integration, ARM FFmpeg shared-library loading and physical power-cut recovery need testing.
- Pi hardware decoding, 4K playback, interlacing, cooling, HDMI picture/audio/EDID, TV input switching and HDMI-CEC remote mappings need the actual Pi and TVs.
- The real provider's catalogue, EPG, TS/HLS variants, allowed connections and outage behaviour are untested. There is no measured Pi channel-change, boot-time, buffering or long-recording benchmark.
- Tests exercise the rollback state machine and filesystem logic; they do not certify storage against sudden power loss or hardware failure. App-only rollback does not roll back OS changes.

The screenshot contains synthetic channels. No subscription or channels are supplied. See build-manifest.json for the exact image checksum and size. The GitHub feed is verified separately in release-validation.json after publication.
