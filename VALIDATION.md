# SofaTV 1.5 RC1 validation

Release tag **v1.5.0-rc.1**, numeric app **1.4.91**. This is a software release candidate. Stable Latest remains 0.3.0. Subsequent candidates can use 1.4.92; stable 1.5.0 upgrades them normally.

## Final evidence

The final aggregate test count, native journeys/themes, screenshot review, endurance, artifact and live-feed results are recorded in the release validation JSON files. Workstation tests are separate from Pi acceptance. Targeted subset counts overlap and must not be added together.

- **Host regression:** **321 tests passed, zero skips, in 56.833 seconds** on the final frozen source. Before/after fingerprints matched across 383 app/test/tool/workflow files; host-validation.json records the fingerprint and log hash. GitHub CI is independently recorded in release-validation.json. This includes the inherited recording/cloud/OTA/recovery tests plus global inventory/grouping, account-scoped cloud verification, EPG mapping, duplicate action, safe rescheduling, bounded telemetry, native QA guards, visual comparator and focus tests.
- **Native remote journeys:** **89 checks passed** across four themes and six extra scenario/theme cases, plus a cold first-run checklist smoke. The matrix preceded the final EOF completion-order change in player.py; the UI, service and recorder were unchanged. Final-player EOF/chase/controls and shared-recovery results are recorded separately in native-validation.json. Visual review is SHA-bound in visual-validation.json; independent re-entry comparisons are recorded separately. The isolated desktop runtime is Kodi 20.5 / GUI 5.16; the image retains Kodi 21.3 / GUI 5.17. Native focus/selection observations use stable info labels and enclosing visibility conditions, with initialized-screen waits.
- **Observer crash investigation:** the initial schedule flow triggered a native crash inside a temporary custom-window wrapper used by the QA observer. GDB identified Window::GetControlById on the per-request observer thread. Removing those wrappers, without changing the production runtime, passed three consecutive schedule/cancel repetitions. Production changes and final journeys are tested separately; the earlier crash is not silently discarded.
- **Application fixes found by native QA:** post-XML footer focus no longer bounces back into Home; changing text size retires the old custom window before reloading fonts; four real menu toggles passed without a native restart. Natural recording EOF now releases its playback/deletion guard. Progress tracks were measured at 0%, 40% and 100% after fixing stretched caps and Kodi’s minimum fill width.
- **HLS recording timeline:** per-part reset timestamps reproduced a seek/resume-to-EOF failure. New HLS capture keeps continuous timestamps and applies a verified prior-duration offset after reconnect. Its first CSV interval is normalized to avoid counting the offset as video. Two independent production recorder runs produced a joined 240.077-second recording; native playback resumed after the join, paused, sought back across it, resumed and stopped with durable progress. The saved old video is never rewritten. Unverifiable continuation timing stops honestly and preserves files.
- **Scale:** a synthetic 10,000-channel, 169,000-guide-entry, 500-recording fixture exposed a nested full-guide scan in search. The corrected channel-mapping join uses the existing programme index. A VM-step-budget regression guards against the excessive work. Host measurements are in performance-validation.json; they are not full-screen or Pi response times.
- **pCloud:** the updated candidate passed authorized synthetic upload checksum verification, manifest discovery, opaque proxy HLS/byte-matching Range playback and two verified file downloads, keeping local copies. Independent-profile discovery is recorded separately. Multi-gigabyte events and physical Pi throughput remain unqualified.
- **Recording safety:** explicit rescheduling can reuse a cancelled/failed/missed zero-byte entry only after checking the original drive, actual file absence and lack of cloud transfer history. Real video and old cloud jobs are never overwritten. Repeated Record Now reuses a current capture without extending it. Native cancellation/rescheduling evidence accompanies the final workflow record.
- **Diagnostics:** fixed event/field schemas, bounded rotation, nonblocking logging, refiltered exports and real-secret artifact scans are checked. The QA bridge runs only in marked synthetic profiles, not in app/image delivery.
- **Artifacts and OTA:** public and private images passed gzip/ext4 checks and deployed source comparison; the official boot partition is unchanged. The public decompressed image and every archive entry are scanned for the actual pCloud token/private key. The final signed package passed original 0.2 helper activation, health, exact manual/failed-health rollback and userdata/recording preservation. GitHub asset hashes and anonymous signed Beta/stable-isolation checks are recorded in release-validation.json. Personalized images remain local.

## Physical acceptance still open

The full checklist and empty evidence templates are in QA.md and tools/qa/hardware-matrix.json. Each item remains not_run until performed on the target setup:

1. Physical Pi 5 boot, ARM tools, actual Kodi/systemd health/rollback and correct clock/timezone.
2. Both 4K TVs, HDMI audio/picture/EDID, power/input changes, CEC keys and a fallback USB remote.
3. Built-in Wi-Fi/regulatory domain, Ethernet, reconnect and weak/interrupted signal.
4. Real Xtream catalogue/XMLTV, representative TS/HLS/codecs/audio/subtitles and connection allowance.
5. TV-distance readability, large text/contrast, held keys and measured Pi app-focus/cached-screen targets. Proposed p95 targets remain 100 ms and 500 ms respectively, not achieved claims.
6. Multi-hour sports capture/padding/chase/resume and verified pCloud copies, including quota/revocation/retry.
7. Full/unplugged/replaced storage and power interruption during capture, playback, upload and update.
8. A seven-day physical soak. A short desktop endurance run is only a smoke test, with actual elapsed time recorded.

No universal zero-buffering, instant tuning, automatic sports-overrun detection, household stream coordinator, full-system OTA or recording while powered off is claimed. Physical qualification is a stable-release gate.

Legacy/imported recordings can have seeking limits. A single long TS part can reset to its beginning after an apparent seek, and older HLS recordings that reset timestamps in every part can reach EOF when resuming or seeking. Keep those recordings and test from the beginning before relying on resume. This candidate preserves their video; new HLS capture uses continuous timestamps and normal approximately 15-second parts, with native evidence recorded separately.
