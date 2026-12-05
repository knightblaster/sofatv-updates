# Validation · SofaTV 1.0 RC1 · 5 December 2026

## Release status

This is a software release candidate, not qualified stable 1.0. The user-facing SofaTV 1.0 RC1 app reports numeric version **0.99.1** for the existing signed bootstrap; the public GitHub tag is **v1.0.0-rc.1** and must be published as a prerelease rather than Latest. Stable 0.3.0 remains unchanged. Subsequent RCs can use 0.99.2 and qualified stable can use 1.0.0, keeping every app update strictly newer. [FEATURE-MATRIX.md](FEATURE-MATRIX.md) separates implemented software from partial/deferred features and hardware-blocked acceptance.

## Current software evidence

Targeted development checks cover recurring rules/conflicts, bounded segmented capture, recording inventory/resume/deletion, timeshift/media endpoints, channel/search/preferences/PIN, settings backup/restoration and diagnostics, cloud checksum/manifests/cache/download/playback, and signed update/channel/maintenance-window behaviour. The final aggregate result is below; targeted sub-suite totals are not added together because some tests overlap.

The cloud worker no-account startup failure found during native integration was corrected and given a bounded five-idle-iteration regression. Update tests cover signed Beta discovery, wrong-repository/tampered assets, Stable feed isolation, leaving Beta cancelling its staged selection, overnight maintenance windows and rollback-loop protection. The actual signed 0.99.1 package also passed staging, activation, health confirmation, manual rollback and failed-health rollback with the original 0.2 helper/bootstrap in temporary storage, preserving userdata and recordings. See `ota-compatibility-validation.json`.

### Final release verification record

- **Aggregate suite:** **193 tests passed in 57.689 seconds**, including the final async-stop and HTTP HEAD regressions. This is one aggregate run, not a sum of overlapping suites.
- **Native TV interface:** Home, Guide, programme actions, recording library and playback controls rendered and were inspected in isolated native Kodi. Final screenshots are release assets. Actual TV/CEC and first-boot network setup remain physical gates.
- **Synthetic media:** the current native desktop record confirms seekable replay, a reached rewind target, pause at speed zero, Go Live without another provider connection, and watch/record sharing with a peak of one provider connection. Injected buffer-source failure fell back to direct-provider capture and preserved an honestly partial recording: 71,996,668 bytes in five closed parts. Finished recording playback was seekable. This evidence is in `native-validation.json`; the separate `timeshift-native-validation.json` records replay/pause/Go Live. The final 193-test aggregate includes both recovery regressions. These desktop checks do not qualify Pi storage/decoders or long recordings.
- **Authorized real pCloud:** checksum-verified uploaded parts, the recording manifest, opaque loopback HLS playback and a byte-matching HTTP Range request succeeded; two files completed verified downloads and local copies were retained. An independent second profile discovered the two-part shared recording. Evidence is in `pcloud-validation.json` and `whole-home-validation.json`. This is current candidate-path evidence rather than the older 0.3 size-only upload check; these small synthetic checks do not qualify multi-gigabyte events, two physical boxes or Pi throughput.
- **Settings restore recovery:** ten targeted recovery tests passed, including a failed second preference write, interruption after database commit, exact old preference bytes/missing-file restoration, persistent storage failure/retry, malformed/wrong-account journal retention, omitted account columns and cross-account primary-key collisions. Six existing experience tests also passed. Startup recovery runs before playback/cloud consumers; physical power loss remains unqualified.
- **Artifacts:** Both public and private images passed gzip, ext4 filesystem, installed-code, trust-key/helper, executable FFmpeg and test-addon-exclusion checks. Their official boot partition is unchanged. The public decompressed image, source tree and app ZIP passed a scan for the actual pCloud token and signing private key. The private image has its verified pCloud config at mode 600 and stays in a mode-700 local directory. Public records are `image-validation.json` and `build-manifest.json`; private hashes stay local.
- **Published candidate:** The anonymous signed-download/Beta-discovery and GitHub asset comparisons are recorded separately in `release-validation.json` after publication. Stable Latest must remain 0.3.0; do not treat this candidate as promoted to stable.

Use the release's build/validation JSON and checksum files as the exact artifact record after these entries are completed. No account secrets, raw credential-bearing logs or signed playback URLs belong in evidence files.

## Physical Pi/provider gates still open

1. Boot the candidate microSD on a physical Raspberry Pi 5. Validate ARM FFmpeg/library loading, the actual Kodi/systemd supervisor/drop-in and failed-start rollback.
2. Test both 4K TVs: HDMI0 picture/audio/EDID, preferred-resolution selection, power/input transitions and HDMI-CEC keys. Test the fallback USB remote. A 4K TV does not establish support for every codec/HDR/interlaced source.
3. Test built-in Wi-Fi scanning, correct regulatory domain, saved-network reconnect, weak/interrupted signal, Ethernet and reconnect without lost timers.
4. Test the real Xtream provider: catalogue size, XMLTV mapping/new/episode metadata, TS/HLS behaviour, connection limits, outage/retry behaviour and clock/timezone accuracy.
5. Measure cold boot, focus response, grid scrolling, channel changes separately for direct TS/HLS and buffered playback, frame drops, temperature/throttling and storage load. The proposed 100 ms focus target is not a measured Pi result.
6. Complete a **seven-day soak**, long sports recordings including padding, cloud transfer/retry of multi-gigabyte events and playback/resume after restart.
7. Exercise real power loss and USB removal/replacement during capture, upload, playback and update. Host filesystem/journal tests do not certify hardware against all power-loss failures.

These are stable-release gates, not optional marketing polish. No universal zero-buffering, instant channel tune, automatic sports-overrun recovery or cloud recording while powered off is claimed.

## Historical baseline, not current release qualification

0.3.0 had 77 passing automated tests, native desktop scheduled recording, a small authorized real-pCloud upload and signed public-feed checks. It had no physical Pi test. Earlier 0.2 image checks retained the official FAT boot partition and validated a fixed 2 GiB ext4 filesystem; the 1.0 candidate independently repeated image verification after all final source changes.

Desktop validation uses isolated Kodi 20.5 with a test-only GUI dependency adjustment. The delivered Pi image uses Kodi 21.3 / GUI API 5.17. The desktop runtime is not a Pi emulator and is excluded from release artifacts. Synthetic channel names/media do not provide an IPTV subscription.
