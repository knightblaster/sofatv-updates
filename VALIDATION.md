# SofaTV 2.0 RC1 validation

Tag **v2.0.0-rc.1** · numeric app/system version **1.99.1**.

The current software gates passed. Use a spare microSD card for the first trial. Checks on both TVs, the Pi, your provider and a seven-day run remain open.

## Current source and software checks

Current Source fingerprint `689ec8d767f8177c326c459e7ace05fca49908676e92af49fe783901e3494ecf` across 530 fingerprinted files. The current results cover these files. Historical sections identify earlier runs.

- **Host tests:** 852 host tests passed, zero skips, in 138.923 seconds, with matching before/after Source fingerprints.
- **Native interface:** Fresh Source-bound native desktop checks passed, with muted playback, menu sounds disabled and verified owned shutdown.
- **Visual review:** Independent review passed for the final rendered desktop frames. Some secondary labels truncate and the paused counters can differ by a second. Check readability from your sofa on both TVs.
- **Continuous replay:** Fresh native continuous-replay, pause/resume, seek, Go Live and production Stop checks passed with the declared source/runtime bindings.
- **Memory endurance:** The fresh desktop workload completed 196.85 minutes, including the fixed ten-minute warmup and 120 complete measured cycles. Post-Stop RSS medians were 283.320 to 312.398 MiB. Late-window slopes were RSS 0.083474, PSS 0.083474 and private dirty 0.083110 MiB/min, within the unchanged 0.100 limit. There were no functional failures or process restarts. These measurements use a simulated provider on a desktop. The Pi still needs a seven-day test.

Only fresh, source-bound results count. Earlier failed, partial and diagnostic runs remain preserved; their samples and cycle counts are not combined with the current run. The release process separately verifies the actual flash images, installed source, signatures, trust key, private-image permissions and public credential exclusion. CI and public download checks must pass on the exact published commit and payloads before delivery.

## Earlier run limits

Revision 07 completed 34 cycles, including 28 measured cycles. During cycle 35 the interface and service reported database I/O errors while saving the stopped state. The first revision 08 run passed memory analysis with 120 measured cycles out of 127. In cycles 16, 20 and 89 the saved playlist observations spanned 14.912 to 14.987 seconds, short of the 14.999-second minimum. The repeat test adds a final observation before each resume. Neither earlier run counts toward qualification.

The current results above use separate measurements.

## Update and recording recovery

The software suite covers signed app activation, healthy confirmation, failed-health and manual rollback, interrupted activation journals, recording deferral and update-channel rules. System-update cases use regular files and mocked device boundaries for inactive-slot selection, read-back verification, prepared-update retry, health bookkeeping and rollback. FAT16/FAT32 editing is checked on actual regular filesystem images. These checks do not establish physical Pi boot or power-loss safety.

A separate component-bound regular-file probe injected an error after an inactive write began, corrupt read-back bytes and simulated process loss. The committed bytes and selector stayed intact; a fresh retry verified the inactive slot, and normal-boot bookkeeping recorded fallback. Signed-metadata and device boundaries were mocked. This is not a real block-device, tryboot or power-loss result.

Recording cases cover persistent timers, padding and connection conflicts, missing-drive rejection, partial/missed recovery, segmented captures, safe deletion and guide-based event retiming. They do not replace a multi-hour capture from the actual provider and USB drive.

## pCloud evidence

A separate 64 MiB synthetic transfer check used the unchanged production pCloud client. It interrupted upload and download, retried them in full, verified remote/local checksums, preserved an existing local file and removed its temporary cloud objects. This does not demonstrate byte-resume, a multi-hour DVR upload, real USB behavior or Pi throughput.

Native interface checks use synthetic account data. Cloud copies still require USB capture first. Large real recordings, unstable Wi-Fi, account limits and Pi transfer performance remain physical/end-to-end checks.

## Runtime and hardware boundary

Workstation native QA uses the declared LibreELEC 12.2.1 x86 desktop analogue, Kodi 21.3, Python 3.11.13, GUI 5.17, the pinned InputStream Adaptive reader and declared software graphics. The image uses official LibreELEC ARM64 components. CPU, graphics, decoders and audio hardware differ. Desktop observations do not certify the Pi goals of 100 ms feedback or 500 ms cached-screen navigation.

All workstation playback starts muted at zero volume with menu sounds disabled, using an owned, clocked silent output. Desktop audio settings are left alone. The flashed Pi image retains normal TV audio.

Physical Pi boot, both 4K TVs, HDMI audio/CEC and both remotes, Ethernet/Wi-Fi transitions, provider codecs/archives/connection allowance, multi-hour sports capture, USB removal/full/replacement, household coordination, real A/B tryboot/rollback/power interruption and a seven-day run remain **not run**. Complete `tools/qa/hardware-matrix.json` before stable promotion.

This release candidate is intended for a spare card after its software/image gates pass. It does not promise universal zero buffering, guaranteed sports-overtime detection, recording while powered off, EEPROM updates or recovery from every card failure.
