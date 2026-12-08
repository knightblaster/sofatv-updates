# Maintaining SofaTV 1.5

## Identity and release policy

Candidate tag **v1.5.0-rc.2**, app/manifest **1.4.92**, package `SofaTV-app-1.4.92-rpi5-aarch64.zip`. The sequence 1.4.91 → 1.4.92 → 1.5.0 preserves the strict numeric updater. Never change bytes under an installed numeric version. Candidate releases are prereleases and must not become Latest while physical acceptance is open. Existing stable remains 0.3.0.

## Source and dependencies

The source ZIP includes pinned official ARM FFmpeg tools, their private x265 runtime directory, app/shell source, QA tools and notices. The word `lib.private` is an upstream binary dependency directory, not an account secret. Git ignores those binaries; restore them with `python3 tools/fetch_ffmpeg.py`. The official base and tool hashes are pinned in their builders/notices. Host Ubuntu Kodi/FFmpeg binaries and runtime profiles are never delivery assets.

QA preparation may install `service.sofatv.qa` only into a separately marked test portable_data directory. It must never appear in `source/addons`, an app ZIP or an image seed. `tools/qa/check_delivery.py` checks file boundaries; packaging must additionally scan real secret values and decompressed archives/images. CI has no signing key or account tokens.

## Build and verify

Run heavy work with `nice -n 10 ionice -c 3`, no more than four workers. Final validation follows the exact final source; a changed runtime file invalidates the previous bundle/image comparison.

1. Run the aggregate host suite and all meaningful native journeys/themes. Review screenshots before accepting baselines. Keep failure evidence and distinguish harness faults from application faults with a controlled reproduction.
2. Run authorized synthetic cloud upload/checksum/proxy/download/discovery checks, host scale measurements and bounded native endurance. Record physical and seven-day checks as not_run until performed.
3. Build/sign the app with `python3 tools/build_update.py --version 1.4.92 --tag v1.5.0-rc.2 --repo knightblaster/sofatv-updates --key /private/path/key.pem --out /release/path`.
4. Build the generic image with `tools/build_image.py` from the pinned official base. Personalized output requires `--private-pcloud-config` and a filename containing private. The builder restricts its private output/work directories to mode 700 and final image to 600. Never put private credentials in the reusable seed.
5. Verify gzip, ext4, unchanged official boot partition, deployed source/key/helper/FFmpeg modes, test-addon exclusion and actual-token/private-key exclusion from the public decompressed image and all archive entries. Compare the app ZIP to final source, allowing only the builder's add-on XML serialization.
6. Exercise the actual signed package with the original 0.2 helper: activation, health, exact rollback and user-data/recording preservation. Check additive schema compatibility.
7. Commit/push only public source. Create a draft prerelease with an explicit public-file allowlist, compare every uploaded size/hash, publish with prerelease=true/latest=false, then verify anonymous Beta discovery/signature/hash and stable-feed isolation. Attach live proof and final checksums; compare metadata assets too.

## Public assets

Use explicit filenames from the release's public allowlist. Expected assets include the generic image/checksum, signed app ZIP/manifest/signature, source ZIP, public start-here HTML, README/MAINTAINING/FEATURE-MATRIX/VALIDATION/QA/notices/license, reviewed preview PNGs, build/image/native/cloud/UI/performance/endurance/OTA/release validation JSON, release notes and SHA256SUMS. Only public files belong in aggregate checksums. Do not upload personalized images/checksums/manifests, Your-setup HTML, work directories, profiles, raw logs, credential-bearing diagnostics or signing keys. Public HTML uses absolute release asset URLs so downloaded pages resolve correctly.

## Compatibility and protection

App OTA replaces only script.sofatv and skin.sofatv. The original bootstrap/trust anchor remains outside the package. The app marks health only after the UI is ready. Active/imminent recordings, playback and cloud work defer install; failed release retry is deliberate. Stable/Beta switching invalidates pending selection. Default automatic installation is off. Polling occurs on startup and about every fifteen minutes; there is no push broker.

Core channel/programme tables retain their legacy shape. New metadata/diagnostic state is additive. Settings restore uses a local journal and fails closed for wrong-account/malformed recovery state. The Settings PIN is hashed/rate-limited and guards sensitive recovery actions; it is not a parental profile system. Recording deletion respects active playback/capture, Keep forever and uploads; verified cleanup does not treat a queued/size-only copy as a backup.

No stable promotion without completed QA.md hardware matrix, exact image/source identity, performance results and seven-day evidence. A host test count cannot substitute for those checks.


## Memory regression and startup profile

Do not replace the memory gate with a five-minute smoke, periodic collection, heap trimming or automatic restarts. Use tools/qa/memory.py with the frozen policy and complete measurement artifact. Preserve failed/incomplete runs. The pinned LibreELEC image already configures MALLOC_MMAP_THRESHOLD_=8192 for ARM. Preserve that vendor profile; the tested arena limit was not retained. Inspect actual target startup files whenever changing the base. Fresh-image mappings use direct notifications; app/skin OTA retains older/custom userdata keymaps, with compatible minimal script forwarding.
