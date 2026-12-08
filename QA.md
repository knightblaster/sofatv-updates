# SofaTV 1.5 QA and release gates

This is the repeatable QA procedure for the 1.5 candidate. It separates host tests, native desktop UI evidence and physical Pi acceptance. An unrun check is **not_run**, never an inferred pass. A test count or screenshot alone does not qualify the Pi image.

## Host checks

From the source checkout, with Python 3, OpenSSL, FFmpeg/ffprobe and Pillow installed:

```sh
nice -n 10 ionice -c 3 /usr/bin/python3 -m unittest discover -s tests -v
/usr/bin/python3 tools/qa/check_delivery.py --source .
```

The HTTP/media tests need loopback socket permission. FFmpeg-dependent tests must run rather than skip in the release qualification environment. Keep tests serial and use reduced priority. The `Host QA` workflow runs on push, pull requests and manual dispatch with read-only repository permissions and a pinned checkout action. It needs no IPTV credentials, pCloud token or signing private key and does not publish a release. Record the actual CI run URL and result in the release record; the existence of a workflow is not proof that CI passed.

`check_delivery.py` rejects runtime/account file names and PEM private keys in reusable source. Packaging must additionally scan the exact credential values and the contents of compressed archives and decompressed images. The test-only bridge is under `tools/qa`; it must never appear in `addons`, `image-seed` or the signed app package.

## Native desktop remote journeys

Use an isolated portable Kodi runtime outside reusable release source. `prepare.py` accepts only a directory named `portable_data` and refuses unmarked existing account profiles or any pCloud-linked profile. Stop Kodi before preparing/reseeding a full startup case. Preserve previous QA evidence in another directory before a fresh run.

The following commands assume the current directory is the source checkout. Substitute absolute paths outside it:

```sh
/usr/bin/python3 tools/qa/prepare.py \
  --runtime /absolute/isolated-kodi/portable_data \
  --work /absolute/qa-work \
  --desktop-gui 5.16 \
  --scenario standard \
  --media /absolute/synthetic-test-stream.ts

nice -n 10 ionice -c 3 /usr/bin/python3 tools/qa/provider.py \
  --work /absolute/qa-work \
  --media /absolute/synthetic-test-stream.ts
```

The GUI 5.16 override is exclusively for the existing isolated desktop Kodi 20.5 runtime. It modifies only the copied test skin. The Pi image retains Kodi 21.3 / GUI 5.17. Do not use the desktop override in a release source or image.

Start that isolated Kodi with `SOFATV_QA_WORK=/absolute/qa-work`, `SOFATV_HELPER_ROOT=/absolute/qa-work/helper` and, for host recording tests, `SOFATV_FFMPEG=/usr/bin/ffmpeg`. Use its normal portable-mode launch mechanism and software rendering or an isolated display as appropriate. The QA bridge opens no TCP management port; it uses correlated, permission-restricted request/response files and at most four worker threads.

Once Kodi has launched:

```sh
nice -n 10 ionice -c 3 /usr/bin/python3 tools/qa/run.py \
  --work /absolute/qa-work --output /absolute/qa-results --theme normal
```

Repeat with `--theme large`, `contrast` and `large-contrast`. For a configured profile, theme changes follow the actual product Settings → Accessibility menu using native item labels. They do not set the font directly through the test bridge. A font change must return to the requested native font and a fully initialized Home with visible Settings focus for at least one second. Results distinguish an executed product toggle from a theme that was already active. For first-run rendering, pass the same `--theme` to `prepare.py` while Kodi is stopped; a first-run journey refuses a font mismatch instead of reloading a live window.

The runner uses D-pad, OK and Back along paths from the actual XML, then checks the actual native window, focused control and selection. Visibility checks include all enclosing XML conditions: a hidden parent cannot pass merely because a child control's own flag is true. Container data comes from native info labels; a new Python wrapper around a WindowXML list is not treated as its populated model. Screen identity and initialized focus must settle before a journey begins.

The standard journey checks:

- All four Home rails, including actionable empty fallbacks.
- Home → Live categories → channel list → Back/Home, asserting the active view, actual selected channel and visible focus.
- Home → Guide → programme details → Back, with channel/time/focus restoration.
- Library series/group or recording actions → Back, with parent selection restored and cancellation leaving timers unchanged.
- With a long synthetic clip: Continue Watching → real recorded playback → compact OSD, recording-mode timeline, pause, More/cancel, paused seek, resume and product Stop. Resume progress must persist and local playback must not open an extra provider stream when synthetic stats are available.
- Guide → future programme → padding cancel; then explicit scheduling review → one future timer → decline cancellation → confirm cancellation of that synthetic timer.
- Branded Settings → navigation → Back without unintended changes.
- Help/status → recovery and storage details → Back, with a non-mutating default and no timer changes.
- Repeated top-navigation focus movement without hidden/disabled focus.

These journeys use synthetic accounts and programme data. They do not establish decoder, real-provider, pCloud throughput, actual CEC or TV pixel-latency performance. A clip supplied with `--media` must be an authorized synthetic TS sample. Without it the fixture supports layout checks only and does not claim playable media. The recorded-controls journey needs at least 30 seconds of real native duration; a 120-second clip is recommended so all four themes can pause/seek/resume safely. Opening the OSD through the product RunScript command is recorded explicitly and does not qualify a physical CEC key mapping. Before playback, the selected synthetic Continue item is uniquely identified and its saved progress is captured. Native time must reach that offset rather than merely playing forward from zero. Product Stop must persist the actual final position.

Player operations also write bounded `phases-THEME-SCENARIO.json` traces before and after pause, seek, resume and Stop waits. Only numeric measurements and fixed phase names are stored. For a blocked test player, the test-only bridge `stacks` operation returns capped Python filename basenames/function names/line numbers without locals, arguments, source text or full paths. It bypasses occupied GUI-worker slots and invokes no Kodi GUI API. It is not included in the appliance.

## Recording fixture shape and legacy limits

When `--media` is supplied, the fixture builder stream-copies the clip into roughly 15-second MPEG-TS parts once, using FFmpeg's segment CSV for actual durations. The current shape explicitly uses MPEG-TS, continuous timestamps (`-reset_timestamps 0`) and a zero initial output offset, matching new HLS captures. Reconnected production captures offset their new timestamps by the verified duration of prior closed parts; a separate native capture/reconnect proof qualifies that join. The fixture does not transcode or guess every part's duration as exactly 15 seconds. A content-hash/shape-version cache is validated before reuse; shape version 2 invalidates the older cache. Every synthetic recording gets regular copied part files and the corresponding `parts.json`. Reusing deterministic fixture IDs removes stale old part files. The synthetic live provider still loops the original clip.

The 120-second fixture produces eight parts with individual durations of about 14.4–15.27 seconds and an actual summed duration of 120.066667 seconds. Resume progress is based on this summed duration. Render-only fixtures without `--media` never launch FFmpeg or ffprobe. Their dummy parts are explicitly estimated and are not playback evidence.

Legacy HLS chunks made with per-part timestamp resets can play from the beginning but failed saved-position and manual-seek checks in the tested desktop Kodi 20.5 runtime. New captures preserve continuous timestamps; existing reset-timestamp recordings are not rewritten automatically. Their seek/resume limitation remains a compatibility gap requiring a repair or migration workflow before claiming full legacy support.

The native recording/player qualification applies to the production segmented format. The tested desktop Kodi/HLS path can reset seek/resume for a **single long legacy TS part**, even if a transient player clock initially reports the requested offset. Such legacy playback is not fully qualified by the multipart tests. Do not claim this candidate certifies arbitrary old unsegmented recordings; preserve original files and document this limitation until a supported migration or separately tested playback path exists. Actual provider keyframes can also affect segment boundaries and remain part of physical/provider qualification.

## Edge states, scale and visual comparison

Available startup scenarios are `standard`, `longtext`, `no-guide`, `empty`, `loading`, `offline`, `error` and `first-run`. Prepare a fresh stopped runtime for each complete startup case. `first-run` removes only the synthetic account and checks visible setup focus plus the setup-checklist Back route. Its raw screenshots can contain the workstation's LAN setup address, QR code and temporary PIN: keep them local and redact those regions before any public publication.

The provider binds only to loopback and reloads scenario state per request. `offline` and `error` return a synthetic HTTP 503; they exercise source-unavailable presentation, **not** real Wi-Fi loss or Ethernet unplugging. `loading` is a cached-content/status fixture; its presentation does not prove a particular real provider's import timing. `scenario.py --notify` refreshes render fixtures only and must not be reported as a physical fault-injection result.

A large synthetic fixture can include 10,000 channels, seven guide days for up to 500 channels and 1,000 recording entries:

```sh
nice -n 10 ionice -c 3 /usr/bin/python3 tools/qa/prepare.py \
  --runtime /absolute/scale-kodi/portable_data --work /absolute/scale-qa \
  --desktop-gui 5.16 --channels 10000 --epg-channels 500 --days 7 --recordings 1000
```

For a host-only database benchmark use `nice -n 10 ionice -c 3 /usr/bin/python3 tools/qa/benchmark.py --work /absolute/new-benchmark-work`. It seeds a guarded synthetic profile and bounds individual SQL work; `--reuse` only accepts that synthetic profile. Results include exact data counts and query median/p95, not screen or Pi timing.

Keep scale import/load timings separate from cached screen timings. Do not infer a Pi response time from a desktop database query benchmark. Retain fixture counts, selected timestamp, build hash and runtime details with each result.

Screenshots are saved with SHA256 hashes and `review_required` until explicitly compared to an existing reviewed baseline. Before a qualifying capture, the native screen, focus and topmost dialog must remain stable for at least half a second; a closing modal cannot qualify the Home underneath it. Before/after native state and capture timestamps are recorded, and a transition during capture rejects that image. This wait allows logical window changes to reach the rendered frame; direct visual review still verifies the actual pixels. Failure-diagnostic captures are explicitly marked and cannot earn this readiness claim. Nonstandard scenarios include their scenario name in the filename, so a long-text or first-run capture cannot overwrite the standard evidence. Delete-and-verify capture handling prevents an older same-name PNG from being mistaken for a new render. To compare:

```sh
/usr/bin/python3 tools/qa/visual.py \
  --actual /absolute/current/normal-home.png \
  --baseline /absolute/reviewed/normal-home.png \
  --diff /absolute/results/home-diff.png --output /absolute/results/home-diff.json
```

The comparator checks dimensions, bounded pixel differences and mean channel differences, masking the clock/date header by default. It refuses oversized files, excessive dimensions and masks hiding half the image. Review changes to focus styling, typography, long-title ellipses, glyph coverage, clipping and action placement at TV distance. New baselines require visual review; automatically accepting the current render would make the regression test meaningless. An executed regression proof requires a genuinely new capture against that reviewed first capture, with matching scenario, theme, selection and fixture contents. Record both hashes, capture provenance, masks and tolerances; comparing a file to itself does not count. Passing pixel comparison does not prove action correctness or accessibility.

Journey latency is labelled **file-bridge/JSON-RPC input to native focus-state acknowledgement**, including QA transport overhead. It is neither photon latency nor a Pi result. Proposed Pi gates remain p95 app focus feedback ≤100 ms and cached primary screen display ≤500 ms. Measure real remote/CEC end-to-end latency separately and publish cold boot, direct tune and buffered tune median/p95 with provider response separated.

## Bounded native endurance

After the remote journeys pass, keep the same isolated synthetic provider and player running. The endurance tool refuses real accounts, non-loopback providers, unmarked profiles and any pCloud-linked profile:

```sh
nice -n 10 ionice -c 3 /usr/bin/python3 tools/qa/soak.py \
  --work /absolute/qa-work --output /absolute/endurance-results \
  --duration-minutes 5
```

It repeatedly uses the basic remote routes through Home, Guide and Library, then exercises synthetic live playback and the product Stop command when a synthetic clip is available. Native RSS, host temperatures where readable, process restarts, failures and bounded diagnostic event counters are sampled. Output includes both requested and actual elapsed time. Five minutes is an **endurance smoke test**, never a seven-day pass. `--duration-minutes 10080` requests seven actual days; it does not set a pre-filled result. The tool stops after three consecutive failures, writes an interrupted result on Ctrl-C, retains at most 2,048 resource samples and 1,000 failure descriptions, and opens no external reporting connection.

An initialized Home is reused without launching another app interpreter. At most 128 phase records retain the actual favourite selection, command sequence and observed tune counters around OK. Failure evidence includes native state, failure-time metrics and the synthetic provider's numeric counters when reachable; a timeout alone cannot establish which stage failed. The durable command sequence survives queue consumption but may include unrelated commands, so compare it with selected channel, pending intent and tune events. Keep a failed output directory intact and use a different directory for a rerun.

Desktop host temperature and focus-state metrics are labelled accordingly. A timeout is not automatically called a crash, and a short RSS trend is not proof of a memory leak or its absence. Diagnostic counts describe observed rotating records, not a complete audit log. Even a full seven-day desktop run does not replace the physical Pi/TV/provider matrix below. Only one actor may control the isolated native player at a time.

## Physical acceptance matrix

Copy `tools/qa/hardware-matrix.json` into the release evidence directory and fill it using the exact candidate build. Record hardware aliases, not passwords, account tokens, stream URLs or Wi-Fi credentials. Each target TV requires its own result.

| Area | Required evidence |
| --- | --- |
| Boot and runtime | Pi 5 microSD boot, ARM FFmpeg dependencies, correct Kodi version, clock recovery and clean restart |
| TV and remote | Both TVs: HDMI0 picture/audio, EDID/preferred mode, power/input transitions, CEC arrows/OK/Back and fallback USB remote |
| Network | Ethernet and built-in Wi-Fi; saved-network reconnect, temporary outage and wired/wireless transition without lost timers |
| Provider and codecs | Real catalogue/guide mapping, metadata, TS/HLS, representative supported codecs/resolutions/audio/subtitles and actual connection allowance |
| UI | Normal/large/contrast text at viewing distance, long names, missing artwork/guide, focus restoration, repeated and held keys |
| Long recording | Multi-hour sports event with padding, playback while recording, seek/resume after restart, complete verified cloud copy |
| Failures | Source errors, full/missing/replaced USB drive, bad clock and restart; explicit partial/error states and intact existing video |
| pCloud | Actual multi-gigabyte upload/retry/checksum, cloud playback/expired-link renewal, verified download, revoked access and offline cached library |
| OTA | Physical signed upgrade, preservation, active/imminent-recording/cloud-work deferral, failed-start rollback and deliberate power-loss cases |
| Endurance | Seven-day soak with repeated viewing/recording/transfers, no unreconciled missed eligible timers, crashes, hangs or growing resource leak |

Use `tools/qa/soak-template.csv` for daily measurements and incident references. Do not backfill unobserved periods as passes. Collect bounded local diagnostic events and resource/thermal readings; share exports deliberately. No automatic remote reporting is required.

## Promotion decision

No unresolved critical or major defect may remain in a supported configuration. Critical examples include unbootable updates, secret/account exposure and unintended deletion. Major examples include a focus trap, reproducibly missed healthy-source recordings, false verified copies, corrupt playback or installation interrupting protected work. Cosmetic issues outside essential viewing flows can be documented.

The release record must include the exact source/build hashes, host and actual CI results, native journey JSON, reviewed screenshots/diffs, performance scope, hardware matrix, soak record and known limitations. Until physical gates are completed, publish a candidate and leave the stable feed unchanged. App/shell OTA is not OS/kernel/firmware/FFmpeg/helper maintenance.

## RC2 sustained memory gate

Use the fixed root `memory-acceptance-policy.json` and `tools/qa/memory.py`. The primary workload exercises the replacement image's direct remote Stop mapping, alongside the same Home/Guide/Library/live actions. Keep compatibility-invoker attribution results separate. Ten minutes of fixed workload warmup precede at least sixty measured minutes and 120 complete cycles. Sample every five seconds, verify post-Stop quiet, and retain RSS/PSS/private dirty, host PID/start ticks, FD/thread/child/interpreter counts and exact source/startup configuration.

```sh
python3 tools/qa/memory.py --input /path/to/memory-run.json \
  --policy memory-acceptance-policy.json --output /path/to/memory-result.json
```

A short or undersampled run is incomplete. Do not extend warmup until flat, change thresholds after observing a candidate, hide failures, force collection/heap trimming, or periodically restart the player. Native runs must use a separately marked, unlinked synthetic profile and one controller. Desktop acceptance does not replace the Pi/TV/provider matrix or the seven-day target soak. Use the inspected ARM allocator environment (MALLOC_MMAP_THRESHOLD_=8192, no extra arena override), rather than a bare desktop launch. Signed app/skin OTA retains older/custom userdata keymaps; use the replacement image for the complete tested direct-remote profile.


The optional [memory investigation tools and exact synthetic inputs](https://github.com/knightblaster/sofatv-updates/releases/download/v1.5.0-rc.2/memory-investigation-tools.zip) include the canonical collector, seventeen offline collector checks, both predeclared policies, target-startup provenance and the pinned response-filename reproducer. Twenty-one checks pass from the extracted archive; four response semantics checks overlap the Source suite, so the counts must not be added together. Its README describes the pinned desktop runtime, fresh isolated workspace and separate offline filename controls. The separate memory-endurance-evidence.zip contains the final canonical run/result/policy, preserved failed run and attribution reports for reanalysis. Existing native runtimes/profiles, raw account files and private images are excluded.

List observations use Container.CurrentItem-1 for absolute zero-based selection in SofaTV's plain lists. Container.Position is separately exposed as selected_viewport_position. Native verification demonstrated absolute7 versus viewport3 on the scrolled weekdays list; absence of absolute data is never silently treated as zero.
