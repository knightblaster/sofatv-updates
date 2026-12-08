# SofaTV 1.5 RC2 validation

Tag **v1.5.0-rc.2**, numeric app **1.4.92**. Stable Latest remains 0.3.0. This is a release candidate; physical Pi/TV/provider qualification and a seven-day soak remain open.

## Current source and artifacts

- **425 host tests passed**, zero skips, in **67.249 seconds**. Before/after fingerprints matched across 399 application, test, tool and workflow files. This includes 19 semantic memory-analyzer tests, four response-path regression tests, native-boundary stubs, actual generated remote-message wire tests, window-lifetime/cache tests, and the inherited recording, pCloud, recovery, HTTP and OTA regressions. Subset counts overlap and must not be added together.
- Both Pi 5 images passed gzip/ext4 inspection, deployed-source comparison and actual-secret exclusion checks. The official LibreELEC 12.2.1 boot partition is byte-identical. The official ARM startup already supplies `MALLOC_MMAP_THRESHOLD_=8192`; no extra allocation override is shipped. Actual generated remote mappings carry valid JSON and use persistent owners.
- The signed app/skin package passed original 0.2 helper activation, health confirmation, exact manual rollback and failed-health rollback, preserving synthetic userdata and recordings. These are workstation helper tests, separate from physical systemd and power-loss testing.
- Rendering assets are unchanged from RC1: 143 compared files match byte-for-byte. Fourteen final normal-theme native captures were independently inspected with matching SHA hashes; seven supply the public previews. Other-theme visual evidence remains inherited from RC1. Physical TV/4K review is still open.

## Memory evidence

The initial RC1 smoke rose roughly 294 → 710 MiB. Matched short attribution tests reproduced the dominant increase through playback alone: 312 → 828 MiB after 30 play/stop cycles and idle, while live glibc allocations stayed near 95–96 MiB. Freed allocation arenas accounted for most of that reserve. Two arenas reduced that bare-binary arm to about440 MiB. Inspecting the actual Pi SYSTEM then established that the original test omitted its existing ARM mmap threshold8192. A matched RC1 arm with that configured threshold ended308.348 MiB with vendor/default arenas; adding two arenas ended314.246 MiB. The extra override is therefore excluded. These are short desktop attribution tests, not observed Pi growth or sustained acceptance.

Repeated full-import script invocations and standalone screen invocations retained additional memory. Splitting the launcher alone was insufficient. The replacement image routes ordinary remote actions, Home and screen requests through persistent owners. Thirty acknowledged direct remote Stop commands stayed flat. Old external RunScript commands remain compatible; their minimal SDK invocation still showed about 0.1 MiB per call on the desktop. The fresh image includes direct mappings; app-only OTA preserves older/custom userdata keymaps and their functional minimal compatibility route. The vendor startup policy is unchanged.

The fixed acceptance policy is `memory-acceptance-policy.json`: ten minutes of workload warmup, at least sixty measured minutes and 120 complete cycles, five-second sampling and verified post-Stop quiescence. It checks RSS, PSS/private dirty, PID/start identity, native lifecycle counts, unchanged runtime source/configuration, and absence of restarts, forced collection or heap trimming. The v2 workload uses the replacement image's actual direct remote Stop transport with the original Guide/Library/play/Stop/Home actions. The earlier compatibility-transport policy and its short result are preserved; neither is relabeled a sustained pass.

The first completed run failed the unchanged RSS/private late-slope limit (0.110841 versus 0.100 MiB/min), despite all 120 measured cycles passing. Independent controls subsequently isolated two immortal request-filename strings per observer response in the tested CPython 3.12.3 runtime. Changing only those two filename joins removed about 40,000 retained blocks across 20,000 identical offline requests. Per-request threads, original workload, sample rate, thresholds and delivered app remain unchanged. Failed evidence is preserved; the pooled observer and optional screen-reuse candidate are not delivered.

The corrected observer completed the original fixed gate: 87.10 minutes, 120 whole measured cycles, zero functional failures or restarts. Quiescent RSS medians were 302.090 to 309.246 MiB. Late-window slopes were RSS 0.059774, PSS 0.059333 and private dirty 0.059341 MiB/min, each within the unchanged 0.100 limit. The original failed data remains failed. A corrected attempt stopped during a test-host reboot and remains incomplete; the qualified data comes from a separate fresh process and profile, with no resumed or combined samples. This qualifies only the declared desktop workload, not physical Pi/TV/provider behavior or seven-day operation. Detailed attribution, residual compatibility scope and target-runtime distinctions are in MEMORY.md.

## Native verification

Final desktop Kodi20.5 passed fourteen staged direct-key, owned-Home, manual/edit picker, weekly-warning, Live/Search, legacy-shortcut, font and recorded-controls checks. Recordings/rules/update-option snapshots verified Home cancellation did not create or edit work. The final standard recording journey contains ten functional checks. Fresh first-run online and process-only offline profiles passed four checks each, with visible focus and no host network changes. Earlier cache-counter proofs also established identical reused holders over twenty thousand lookups.

Supplementary Flathub Kodi21.3 instantiated all six custom screen classes and passed direct Controls, held-input/Back, Guide/Library and owned-Home transitions. Its same-media live→Home stage then encountered Kodi's foreign Busy dialog10138; the guard refused to close an unowned dialog. Recording/font/cache sub-stages were not reached. A prior SDK launch also exited before add-on startup; the cause remains unconfirmed. These attempts are preserved, and the supplementary runtime is not labeled an overall pass.

The original growth runtime is isolated desktop Kodi 20.5 / GUI 5.16. The supplementary Flathub Kodi 21.3 build uses different SWIG/Python/glibc dependencies from the image. The image remains official LibreELEC Kodi 21.3 / GUI 5.17. Neither desktop build is an exact physical Pi runtime.

RC1's broader prior functional, scale, cloud and visual evidence remains available in its immutable [release](https://github.com/knightblaster/sofatv-updates/releases/tag/v1.5.0-rc.1). Inherited evidence is not represented as a new RC2 hardware test.

## Physical acceptance

QA.md and tools/qa/hardware-matrix.json retain the unperformed target checks: Pi boot/ARM tools/systemd/rollback; both 4K TVs and HDMI audio/CEC; Wi-Fi/Ethernet/reconnect; representative real-provider codecs and stream allowance; actual response times; multi-hour sports capture and verified pCloud copies; storage removal/full/replacement and power interruption; seven-day operation.

Legacy single long TS parts and older HLS recordings with per-part timestamp resets retain their documented seeking limits. Existing video is preserved. No universal zero-buffering, automatic sports-overrun detection, full-system OTA or recording while powered off is claimed.
