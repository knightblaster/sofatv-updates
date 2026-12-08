# Memory investigation

The RC1 desktop smoke rose from roughly 294 MiB to 710 MiB. RC2 separates playback, remote-script invocations and modal-screen lifetimes so an improvement in one path cannot conceal growth in another.

## Original test environment and reproduced contributors

A fresh RC1 process playing and stopping the same H.264/AAC transport stream 30 times, without RunScript or guide/library navigation, rose from 312 MiB after warmup to 828 MiB after the work and a 60-second idle tail. Its live glibc allocations stayed near 95–96 MiB, while freed memory retained in allocation arenas grew from about 30 MiB to 638 MiB. Python interpreter count stayed at four. This establishes allocator retention as the main contributor in that desktop experiment; RSS alone would not establish a Python-object leak.

Inspecting the actual official Pi SYSTEM found a crucial test-environment difference. LibreELEC's kodi-config writes `MALLOC_MMAP_THRESHOLD_=8192` for ARM into the environment file read by kodi.service. The original desktop harness launched the bare binary without that setting. With the configured ARM threshold, the same RC1 thirty-play arm ended308.348 MiB; adding a two-arena limit ended314.246 MiB. The candidate preserves the official vendor profile. The large bare-binary growth is not an observation of Raspberry Pi behavior. Startup file hashes and the exact SYSTEM hash are recorded in pi-startup-validation.json.

Thirty acknowledged Stop commands delivered through separate Kodi script invocations retained substantially more memory and Python allocation blocks than thirty commands delivered directly to the durable queue. Merely splitting the launcher was insufficient: its thirty Stop invocations still retained about 30 MiB. RC2 therefore delivers remote actions to the existing service interpreter, and sends Controls/Guide/Recordings requests to the existing Home owner. New image keymaps invoke the service directly; old RunScript arguments use a minimal compatibility forwarder. Durable ordering, the Home activation guard and native Back restoration are preserved. UI requests carry generation/time checks and a busy guard so stale or repeated requests cannot stack screens.

Closed playback-control windows and temporary manual-scheduling contexts also held reference cycles. RC2 uses detachable observers and data-only scheduling contexts. Focus and callback guards remain in place. Deterministic lifetime tests disable cyclic collection only to prove prompt release; production does not force collection.

Thirty ordinary Guide/Library open-and-close cycles were nearly flat (less than 1 MiB of private-dirty growth). They do not explain the large playback increase.

A separate thirty-call standalone Controls arm retained about 28 MiB despite the corrected window references. This motivated resident screen delivery. Conversely, thirty empty script invocations changed RSS by only about 0.01 MiB. Python allocated-block counters increased even in that flat-RSS control, so they are diagnostic observations rather than a stand-alone leak or pass/fail criterion.

The native binding counter also found a smaller ownership cost: twenty thousand repeated `getControl` calls allocated twenty thousand extra 40-byte Python holders. Per-window control caching reuses each successful lookup, resets at XML initialization and releases its dictionary with its owner. Native cached calls returned the identical holder with essentially flat block counts. This reduces binding churn without modifying reference counts.

A final native Home test exposed an independent lifetime defect: activating Home could hide Guide while its Python modal loop remained active. Both an immediate fresh Controls request and a later request after an eight-second timeout failed. The preserved stacks still showed `show_guide` waiting inside `doModal`. The replacement must close owned child windows and complete their unwind before publishing Home readiness; visual Home visibility alone is insufficient acceptance evidence.

## Measurement-helper allocations

The first completed fixed-policy run failed: RSS and private-dirty late slopes were 0.110841 MiB/min against the predeclared 0.100 limit. All 120 measured cycles passed, with stable descriptors, threads, child processes and interpreter counts. That failure remains preserved; it has not been reclassified as a pass.

Replacing the test observer's per-request threads with four persistent workers did not remove the drift. An idle control then exposed growth without navigation or playback. The observer created two unique response filename components per inspection request. [`pathlib` interns parsed path components](https://github.com/python/cpython/blob/v3.12.3/Lib/pathlib.py), and those strings are immortal in the tested CPython 3.12.3 runtime. The response names therefore accumulated inside the measured process.

Independent fresh-process controls processed the same 20,000 JSON requests with the original dispatcher and response payloads. Changing only the two response filename joins to plain `os.path` strings removed about 40,000 retained allocation blocks and 5.3–5.5 MiB of private memory on CPython 3.12.3, including a subinterpreter control. CPython 3.11.18 showed no comparable filename growth. These are instrumentation experiments, not physical Pi measurements. Request parsing, symlink/size guards, atomic mode-0600 responses, concurrency, sampling rate and product actions remain unchanged.

The corrected helper has four regression tests. The full 425-test host suite passes without skips. The corrected observer completed the original fixed gate: 87.10 minutes, 120 whole measured cycles, zero functional failures or restarts. Quiescent RSS medians were 302.090 to 309.246 MiB. Late-window slopes were RSS 0.059774, PSS 0.059333 and private dirty 0.059341 MiB/min, each within the unchanged 0.100 limit. The original failed data remains failed. A corrected attempt stopped during a test-host reboot and remains incomplete; the qualified data comes from a separate fresh process and profile, with no resumed or combined samples. This qualifies only the declared desktop workload, not physical Pi/TV/provider behavior or seven-day operation. Neither the optional persistent-screen candidate nor the pooled-observer experiment is part of the delivered app.

## Validation

The retained vendor allocator profile and sustained-workload results are recorded in the accompanying memory validation artifacts. Short attribution tests and a long acceptance run serve different purposes. A five-minute functional smoke is insufficient evidence of memory stability.

The measurements use isolated synthetic desktop profiles, a loopback provider and the exact same media in each matched playback arm. Desktop Kodi versions/builds and Pi image identity are reported separately. No result here certifies physical Raspberry Pi memory, GPU/decoder behavior, HDMI-CEC, Wi-Fi, real-provider buffering or a seven-day soak.

The runtime must not use periodic restarts, forced garbage collection or explicit heap trimming to pass the gate. App/skin OTA packages retain the platform startup environment and existing/custom userdata keymaps. The fresh image includes the tested direct remote mappings; old script shortcuts remain compatible with the measured residual invocation cost.

The vendor setting changes when allocations use mmap; it is not a process memory limit. The experimental arena setting was not retained. See the [GNU C Library allocation tunables](https://sourceware.org/glibc/manual/latest/html_node/Memory-Allocation-Tunables.html).
