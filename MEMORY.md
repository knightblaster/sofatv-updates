# SofaTV 2.0 memory qualification

The current software gates passed. Use a spare microSD card for the first trial. Checks on both TVs, the Pi, your provider and a seven-day run remain open.

## Current result

Current Source fingerprint `689ec8d767f8177c326c459e7ace05fca49908676e92af49fe783901e3494ecf` across 530 fingerprinted files. The current results cover these files. Historical sections identify earlier runs.

The fresh desktop workload completed 196.85 minutes, including the fixed ten-minute warmup and 120 complete measured cycles. Post-Stop RSS medians were 283.320 to 312.398 MiB. Late-window slopes were RSS 0.083474, PSS 0.083474 and private dirty 0.083110 MiB/min, within the unchanged 0.100 limit. There were no functional failures or process restarts. These measurements use a simulated provider on a desktop. The Pi still needs a seven-day test.

The current evidence must come from one fresh process and profile. Failed or interrupted attempts remain excluded. No resumed, pooled or relabelled measurements qualify this candidate.

## Workload and fixed policy

The declared workload opens Home, personal browsers and profile selection, Guide and Library, then exercises real native buffered playback, a 15-second pause while capture continues, resume, rewind, forward, Go Live, production Stop and a verified idle interval.

The existing numerical policy requires a full ten-minute workload warmup, at least 120 complete measured cycles and at least sixty measured minutes, five-second sampling, adequate sample coverage, unchanged process/source/runtime identities, verified quiescence and the original RSS/PSS/private-dirty growth and late-slope limits. The late-window slope budget remains 0.100 MiB per minute. Lifecycle counts and raw clock continuity remain mandatory.

Setup and measurement have separate recorded boundaries. Moving the measurement boundary after setup must not synthesize or backdate a sample, shorten the full workload warmup, reuse a prior attempt or change any numerical budget.

There are no forced collections, heap trims or periodic app restarts to manufacture a pass. The image retains LibreELEC's official ARM allocation defaults. The desktop comparison declares the Pi vendor mmap threshold explicitly. Only the physical Pi can establish hardware memory use.

## Preserved failed and diagnostic attempts

Earlier 2.0 attempts remain preserved separately and do not qualify this candidate. Attempt 01 stopped during QA setup, before measured cycles, because required interpreter-completion log evidence was suppressed. Attempt 02 rejected an unrelated desktop default-output change while the owned silent clock remained separate. Attempt 03 stopped on cycle 96 after 89 complete measured cycles. It recorded a playback stall and a late first sample. The full-run resident memory increase included retained allocator capacity, so the increase alone could not establish a leak. Attempt 04 failed on the first pause. Kodi reported speed zero but the clock moved backwards 0.786 seconds over 15.623 seconds, exceeding the 0.750-second limit. Attempt 05 failed its first resume check. The display clock moved from 15.386 to 24.167 seconds in about 0.3 seconds. A separate high-frequency trace showed a similar jump and a return to the expected position 23 milliseconds later. That trace cannot establish whether video frames were skipped in attempt 05. None establishes a qualified 2.0 endurance result, and none contributes samples to the current run.

The local HLS producer now starts numbering segments at one. When there is enough buffered video, the player resumes directly without discarding its decoder queues. For a starved reader with enough new material, it seeks once while paused and waits for two consistent clock readings. A timeout leaves playback paused and preserves the saved position for a retry. Playlist refresh timing uses each advertised segment duration rounded to the nearest second, while retaining the producer’s declared minimum. This avoids an unnecessary ninth second of waiting for an 8.33-second segment. Six muted replay trials held the paused position within one millisecond while the recording continued. A separate muted run checked the final build after the timeout fix. Those short trials contribute no endurance samples.

The UI suite also had an interrupted desktop session during its tenth case and a separate environment startup failure before Kodi could launch. Both were preserved and excluded. A qualifying ten-case run must start with empty profiles and record an independent successful process exit.

### Revision 07 and the first 08 run

Revision 07 completed 34 cycles, including 28 measured cycles. During cycle 35 the interface and service reported database I/O errors while saving the stopped state. The first revision 08 run passed memory analysis with 120 measured cycles out of 127. In cycles 16, 20 and 89 the saved playlist observations spanned 14.912 to 14.987 seconds, short of the 14.999-second minimum. The repeat test adds a final observation before each resume. Neither earlier run counts toward qualification.

The new run uses the original memory budget and replay checks.

## What this does not qualify

The declared workstation runtime differs from the Pi's ARM hardware, graphics, codec and audio paths. All native test playback stays silent. A desktop endurance pass does not qualify both televisions, real-provider behavior, USB failures, physical power interruption or a seven-day Pi run.

## Archived 1.5 investigation

The following is historical attribution context. Its results are **not** current 2.0 test counts, measurements or release qualification.

### Memory investigation

The RC1 desktop smoke rose from roughly 294 MiB to 710 MiB. RC2 separates playback, remote-script invocations and modal-screen lifetimes so an improvement in one path cannot conceal growth in another.

#### Original test environment and reproduced contributors

A fresh RC1 process playing and stopping the same H.264/AAC transport stream 30 times, without RunScript or guide/library navigation, rose from 312 MiB after warmup to 828 MiB after the work and a 60-second idle tail. Its live glibc allocations stayed near 95–96 MiB, while freed memory retained in allocation arenas grew from about 30 MiB to 638 MiB. Python interpreter count stayed at four. This establishes allocator retention as the main contributor in that desktop experiment; RSS alone would not establish a Python-object leak.

Inspecting the actual official Pi SYSTEM found a crucial test-environment difference. LibreELEC's kodi-config writes `MALLOC_MMAP_THRESHOLD_=8192` for ARM into the environment file read by kodi.service. The original desktop harness launched the bare binary without that setting. With the configured ARM threshold, the same RC1 thirty-play arm ended308.348 MiB; adding a two-arena limit ended314.246 MiB. The candidate preserves the official vendor profile. The large bare-binary growth is not an observation of Raspberry Pi behavior. Startup file hashes and the exact SYSTEM hash are recorded in pi-startup-validation.json.

Thirty acknowledged Stop commands delivered through separate Kodi script invocations retained substantially more memory and Python allocation blocks than thirty commands delivered directly to the durable queue. Merely splitting the launcher was insufficient: its thirty Stop invocations still retained about 30 MiB. RC2 therefore delivers remote actions to the existing service interpreter, and sends Controls/Guide/Recordings requests to the existing Home owner. New image keymaps invoke the service directly; old RunScript arguments use a minimal compatibility forwarder. Durable ordering, the Home activation guard and native Back restoration are preserved. UI requests carry generation/time checks and a busy guard so stale or repeated requests cannot stack screens.

Closed playback-control windows and temporary manual-scheduling contexts also held reference cycles. RC2 uses detachable observers and data-only scheduling contexts. Focus and callback guards remain in place. Deterministic lifetime tests disable cyclic collection only to prove prompt release; production does not force collection.

Thirty ordinary Guide/Library open-and-close cycles were nearly flat (less than 1 MiB of private-dirty growth). They do not explain the large playback increase.

A separate thirty-call standalone Controls arm retained about 28 MiB despite the corrected window references. This motivated resident screen delivery. Conversely, thirty empty script invocations changed RSS by only about 0.01 MiB. Python allocated-block counters increased even in that flat-RSS control, so they are diagnostic observations rather than a stand-alone leak or pass/fail criterion.

The native binding counter also found a smaller ownership cost: twenty thousand repeated `getControl` calls allocated twenty thousand extra 40-byte Python holders. Per-window control caching reuses each successful lookup, resets at XML initialization and releases its dictionary with its owner. Native cached calls returned the identical holder with essentially flat block counts. This reduces binding churn without modifying reference counts.

A final native Home test exposed an independent lifetime defect: activating Home could hide Guide while its Python modal loop remained active. Both an immediate fresh Controls request and a later request after an eight-second timeout failed. The preserved stacks still showed `show_guide` waiting inside `doModal`. The replacement must close owned child windows and complete their unwind before publishing Home readiness; visual Home visibility alone is insufficient acceptance evidence.

#### Measurement-helper allocations

The first completed fixed-policy run failed: RSS and private-dirty late slopes were 0.110841 MiB/min against the predeclared 0.100 limit. All 120 measured cycles passed, with stable descriptors, threads, child processes and interpreter counts. That failure remains preserved; it has not been reclassified as a pass.

Replacing the test observer's per-request threads with four persistent workers did not remove the drift. An idle control then exposed growth without navigation or playback. The observer created two unique response filename components per inspection request. [`pathlib` interns parsed path components](https://github.com/python/cpython/blob/v3.12.3/Lib/pathlib.py), and those strings are immortal in the tested CPython 3.12.3 runtime. The response names therefore accumulated inside the measured process.

Independent fresh-process controls processed the same 20,000 JSON requests with the original dispatcher and response payloads. Changing only the two response filename joins to plain `os.path` strings removed about 40,000 retained allocation blocks and 5.3–5.5 MiB of private memory on CPython 3.12.3, including a subinterpreter control. CPython 3.11.18 showed no comparable filename growth. These are instrumentation experiments, not physical Pi measurements. Request parsing, symlink/size guards, atomic mode-0600 responses, concurrency, sampling rate and product actions remain unchanged.

The corrected helper has four regression tests. The full 425-test host suite passes without skips. The corrected observer completed the original fixed gate: 87.10 minutes, 120 whole measured cycles, zero functional failures or restarts. Quiescent RSS medians were 302.090 to 309.246 MiB. Late-window slopes were RSS 0.059774, PSS 0.059333 and private dirty 0.059341 MiB/min, each within the unchanged 0.100 limit. The original failed data remains failed. A corrected attempt stopped during a test-host reboot and remains incomplete; the qualified data comes from a separate fresh process and profile, with no resumed or combined samples. This qualifies only the declared desktop workload, not physical Pi/TV/provider behavior or seven-day operation. Neither the optional persistent-screen candidate nor the pooled-observer experiment is part of the delivered app.

#### Validation

The retained vendor allocator profile and sustained-workload results are recorded in the accompanying memory validation artifacts. Short attribution tests and a long acceptance run serve different purposes. A five-minute functional smoke is insufficient evidence of memory stability.

The measurements use isolated synthetic desktop profiles, a loopback provider and the exact same media in each matched playback arm. Desktop Kodi versions/builds and Pi image identity are reported separately. No result here certifies physical Raspberry Pi memory, GPU/decoder behavior, HDMI-CEC, Wi-Fi, real-provider buffering or a seven-day soak.

The runtime must not use periodic restarts, forced garbage collection or explicit heap trimming to pass the gate. App/skin OTA packages retain the platform startup environment and existing/custom userdata keymaps. The fresh image includes the tested direct remote mappings; old script shortcuts remain compatible with the measured residual invocation cost.

The vendor setting changes when allocations use mmap; it is not a process memory limit. The experimental arena setting was not retained. See the [GNU C Library allocation tunables](https://sourceware.org/glibc/manual/latest/html_node/Memory-Allocation-Tunables.html).

