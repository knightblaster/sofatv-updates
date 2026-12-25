# SofaTV 2.0 QA

The release separates host software checks, real rendered desktop Kodi checks, and physical Pi/TV qualification. A passing host check is not a hardware result.

## Required software gates

1. Run all discovered host tests with real loopback/media integration enabled and zero skips. Compile app and tools. Verify source did not change during the final run.
2. Check cold starts, normal/large/high-contrast/combined layouts, remote focus and cancellations, both first-run network states, playback/resume/seek/Stop, profile and collection flows, and empty/error catalogue states in isolated native Kodi. Save synthetic screenshots and independently inspect readability, clipping, focus and overlays.
3. Run the declared 2.0 endurance workload with the fixed memory policy. It includes Home, personal browsers/profile picker, guide, library, live video, production Stop and verified idle. Preserve raw observations and independent analysis.
4. Verify actual image partitions/filesystems, installed source/helper/unit contents, trust key, boot-file preservation, app/system signatures, both prepared system-slot hashes, private-image permissions and credential exclusion.
5. Run CI on the exact public source commit with the same test count and zero skips. Scan every explicit public payload before upload. Exercise original app-helper activation/health rollback and anonymous app/system feed discovery.

All workstation test players must be silent before input or playback. The prepared profile contains mute=true, volume=0 and no interface sound skin. The bridge verifies stable zero volume/mute before navigation, accounting for Kodi's asynchronous audio-state changes. The real Pi image retains normal audio.

Desktop tests use an isolated synthetic account/USB fixture and software rendering. The declared final workstation runtime is the LibreELEC 12.2.1 x86 desktop analogue with Kodi 21.3 / Python 3.11.13 / GUI 5.17, InputStream Adaptive 21.5.22.1 and declared software graphics, using a clocked silent Pulse output. The Pi image retains LibreELEC's own ARM64 Kodi21.3 / GUI5.17 and its pinned reader21.5.22.1. The desktop's Python/libc/build and decoder/audio devices still differ from the Pi. Earlier20.5 diagnostics used a copied-skin GUI import override and remain explicitly historical. Bind the actual SDK/Platform/FFmpeg bytes and readonly mounts; record the selected muted audio route without publishing desktop device details. Instrumented diagnostic copies do not count as final source-bound passes. No test may close an unrelated native keyboard or foreign dialog to manufacture readiness.

## Failure tests

Exercise interrupted streams and captures, provider connection contention, shared-source capture, timer conflicts and event retiming, duplicate household recordings, lost coordinator leases, persistent profile restrictions, phone authentication/CSRF/revocation, cloud checksum/range failures, optional preview failures, missing/full/replaced USB drives, stale caches, unsafe update archives, tampered system assets, inactive-slot guards, incomplete writes, health timeouts and recovery bookkeeping. Index migrations must survive concurrent service/UI startup and incomplete legacy schemas.

Keep test helpers bounded. Request/response filenames must use string joins rather than parsing unique `pathlib.Path` parts on affected CPython3.12 builds. The observer must not force collection or heap trimming. Respect the workstation priority/worker limits.

## Physical promotion gates

Complete `tools/qa/hardware-matrix.json` on the actual Pi5 and both TVs/remotes. Record real startup, focus/screen/tune timings, 4K codec and audio compatibility, HDMI/CEC, Wi-Fi/Ethernet transitions, USB/recording failures, cloud transfers, household coordination, real tryboot/rollback/power interruption and seven-day behavior. Performance goals are remote feedback within100ms and cached screens within500ms; desktop file/JSON-RPC measurements include transport overhead and do not prove those Pi goals.

Keep stable promotion blocked until these physical checks are recorded. A candidate can be provided for flashing with that boundary stated clearly.
