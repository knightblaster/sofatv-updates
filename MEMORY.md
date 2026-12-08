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

## Validation

The retained vendor allocator profile and sustained-workload results are recorded in the accompanying memory validation artifacts. Short attribution tests and a long acceptance run serve different purposes. A five-minute functional smoke is insufficient evidence of memory stability.

The measurements use isolated synthetic desktop profiles, a loopback provider and the exact same media in each matched playback arm. Desktop Kodi versions/builds and Pi image identity are reported separately. No result here certifies physical Raspberry Pi memory, GPU/decoder behavior, HDMI-CEC, Wi-Fi, real-provider buffering or a seven-day soak.

The runtime must not use periodic restarts, forced garbage collection or explicit heap trimming to pass the gate. App/skin OTA packages retain the platform startup environment and existing/custom userdata keymaps. The fresh image includes the tested direct remote mappings; old script shortcuts remain compatible with the measured residual invocation cost.

The vendor setting changes when allocations use mmap; it is not a process memory limit. The experimental arena setting was not retained. See the [GNU C Library allocation tunables](https://sourceware.org/glibc/manual/latest/html_node/Memory-Allocation-Tunables.html).
