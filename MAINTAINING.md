# Maintaining SofaTV 1.0 candidates

## Release identity and current gate

The user-facing **SofaTV 1.0 RC1** is numeric app/manifest **0.99.1**, GitHub tag **v1.0.0-rc.1**. Publish it as a **prerelease**, not Latest. Stable clients must continue receiving the existing 0.3.0 release until the candidate qualifies. Feature implementation is not physical qualification: [FEATURE-MATRIX.md](FEATURE-MATRIX.md) records partial/deferred scope; [VALIDATION.md](VALIDATION.md) records host evidence and remaining Pi/provider gates.

The manifest/bootstrap remains compatible with the v0.2 helper and accepts only three numeric version components. The prerelease label belongs to the GitHub tag, image name and release notes. Numeric app versions leave room for qualification: RC1 is `0.99.1`, a later RC is `0.99.2`, and qualified stable is `1.0.0`. The output app package is `SofaTV-app-0.99.1-rpi5-aarch64.zip`; the image remains named `SofaTV-Pi5-1.0.0-rc.1.img.gz` (with `private` in a personalized image name). The source workspace path does not define the app version.

## Build and publish a candidate

1. Preserve backward-compatible userdata migrations and rollback readability. Keep both add-on versions/core version aligned. Review changes to recording rules, cloud queue, library progress and settings restoration with data from 0.3.
2. Run the appropriate backend/integration tests under `nice -n 10 ionice -c 3`, with at most four workers if parallelism is justified. Validate native Kodi screens and real synthetic media flows; keep physical Pi/TV/provider checks separately identified.
3. Keep the existing Ed25519 private key outside the source checkout, image seed, box and public assets. The build tool verifies that it matches `tools/trusted-update.pem`. Do not generate a replacement for an ordinary release.
4. Build the candidate app package using a separate tag:

```sh
python3 tools/build_update.py --version 0.99.1 \
  --tag v1.0.0-rc.1 \
  --repo knightblaster/sofatv-updates \
  --key /private/backup/sofatv-update-private.pem \
  --out /path/to/release-assets
```

5. Prepare an explicit public asset list: generic Pi image, app ZIP, signed JSON/signature, source, instructions, checksum/build/validation files. Inspect ZIP/image content and asset hashes. Never glob a release folder that also contains personalized/private files.
6. Upload a GitHub draft for review, then publish with `prerelease=true` and without making it Latest. Verify anonymously that both the candidate's signed direct asset URLs and the new Beta discovery code work. Confirm Stable still resolves to 0.3.0.
7. Record exact test counts, native/media results, image hashes/filesystem checks and live-feed results in the final release validation. Do not copy historical test counts as current results.

Use these exact public asset names as an allowlist. Create the image and source/archive validation files only after final source changes. Keep public assets separate from personalized output:

```text
SofaTV-Pi5-1.0.0-rc.1.img.gz
SofaTV-Pi5-1.0.0-rc.1.img.gz.sha256
SofaTV-app-0.99.1-rpi5-aarch64.zip
sofatv-update.json
sofatv-update.sig
SofaTV-1.0.0-rc.1-source.zip
SofaTV-start-here.html
README.md
MAINTAINING.md
FEATURE-MATRIX.md
VALIDATION.md
THIRD-PARTY-NOTICES.md
LICENSE
sofatv-home-preview.png
sofatv-guide-preview.png
sofatv-programme-preview.png
sofatv-recordings-preview.png
sofatv-controls-preview.png
build-manifest.json
image-validation.json
ota-compatibility-validation.json
release-validation.json
native-validation.json
timeshift-native-validation.json
pcloud-validation.json
whole-home-validation.json
SHA256SUMS
release-notes.md
```

The setup page references the generic image, guide preview, feature matrix and validation document; those references must resolve in the delivered layout or use direct release asset URLs. A downloaded HTML attachment does not automatically download its siblings. The source ZIP includes the tools and dependency/license notices; exclude `image-seed`, caches and local build/test profiles. A clean Git source checkout uses `tools/fetch_ffmpeg.py` to restore the pinned ARM dependency before building. The aggregate checksum file must describe only public files. Do not upload `Your-SofaTV-1.0-setup.html`, any personalized image/checksum/manifest, private notes, credential files, work directories or signing keys.

Candidate fixes cannot reuse app version 0.99.1 after any box has installed it. For a later candidate, increment the numeric version (for example `--version 0.99.2 --tag v1.0.0-rc.2`) and repeat qualification. Do not hide fixes by overwriting an existing ZIP/version.

After qualification, build stable using `--version 1.0.0 --tag v1.0.0`. It is strictly newer than 0.99.1/0.99.2, so candidate boxes can upgrade normally. Publish stable as a normal Latest release only after the gates pass. Numeric versions change the add-on/core metadata and therefore the package bytes; sign and verify the new stable package. An unchanged numeric version must still never be reused for changed code.

## How updates reach a box

The default Stable channel uses `/releases/latest/download/`. The opt-in Beta channel queries the public releases API (a bounded recent list), rejects drafts and verifies each usable manifest/signature before choosing the highest compatible numeric app version. Asset and package paths must belong to the configured repository. Same-package caching never skips fresh signed metadata verification.

The new app polls on startup and about every 15 minutes (±60 seconds), with bounded outage backoff. There is no push broker or inbound management port. Automatic installation is off by default; when enabled, local-time maintenance hours (including overnight windows) are additional to playback/upload/recording safety checks. A rolled-back candidate requires deliberate manual retry or a newer numeric release. Switching repository/channel invalidates the pending install selection.

Old 0.2/0.3 apps do not have the Beta selector. A prerelease is therefore not an automatic upgrade path for those clients. The helper can verify compatible numeric signed packages, but offering a specific candidate requires a separately validated migration mechanism or a candidate image. Do not replace the stable feed merely to make a hardware-unqualified candidate discoverable.

The app-update path covers only `script.sofatv` and `skin.sofatv`. It cannot change the trusted helper/key, OS/kernel/firmware or FFmpeg Tools. Full-system maintenance and security updates remain a separate responsibility and must be tested; do not market this as full-system OTA.

## Private data and personalized images

No IPTV login, Wi-Fi password, pCloud token, recording or signing private key may enter a public package. Account data is permission-restricted on the box, not encrypted against physical card access. Detailed playback logs may expose URLs and remain disabled by default.

The generic image seed must contain no provider/pCloud configuration. A personalized private image is an explicit separate output, built from a private verified connection file and kept in a restricted directory; its filename must contain `private`. Never attach it, its checksum, raw credential file, desktop account database or a local maintenance note to GitHub. Scan actual source/ZIP/filesystem contents for the real token before publishing, without printing the token.

Use the private localhost linking helper for generic boxes:

```sh
python3 tools/link_pcloud.py --credentials /private/pcloud-link.json
```

The helper sends a token only to a literal private-LAN Pi address with its temporary pairing code. It does not render tokens into its page or follow redirects. Keep credential files and the signing key in private backups outside source/release folders.

## DVR, buffer and cloud qualification

- Test recurring series/keyword/weekly rules across guide refresh, account changes, timezone boundaries, duplicate IDs and conflicts. New-only depends on episode/new metadata; missing data must be visible rather than guessed.
- Verify approximately 15-second recording parts and 64 MiB TS bounds, actual duration metadata, interrupted reconnects and local/cloud discontinuities. Timeshift is a different optional bounded live buffer; it adds startup/live delay and needs real USB/codec testing.
- Exercise shared same-channel incoming capture, provider connection priorities, chase playback, global resume/seek, keep-forever, explicit deletion and verified-only cleanup. There is no household connection coordinator; budgets remain per box.
- pCloud requires local USB capture first. Uploads/checksums/manifests and downloads must preserve local files on error. US SHA1/EU SHA256 verification precedes verified state. Checkpointed parts are not byte-range resumable uploads.
- Verify cached inventory on a second box, expired-link renewal through the loopback HLS proxy, range seeking, account revocation, missing drives, checksum mismatch, quota/full-account errors and manifest publication retries. Use only authorized synthetic media for a live-account smoke test.
- Settings backup/restore excludes logins/video and is account-validated. Run `Maintenance(store).recover()` before constructing playback/cloud consumers. A restricted journal rolls database rows/preferences back after an interrupted restore; malformed or wrong-account journals are kept and block startup. Test failure during the second preference write and after database commit. Diagnostics must omit raw logs, paths, tokens and account/network details. A Settings PIN is not per-channel parental control.

## Image and hardware gates

Use the pinned official LibreELEC 12.2.1 Pi 5 base and official ARM FFmpeg Tools dependency. The builder is rootless, accepts regular files and checks the resulting ext4 filesystem. Preserve boot partition/UUID linkage, enabled add-on metadata and executable bits. The fixed 2 GiB storage intentionally omits the upstream resize marker; never enable a destructive resize of the preinstalled data.

Before stable promotion, boot real cards on Pi 5, test both target televisions and CEC/USB remotes, Wi-Fi scanning/reconnection and Ethernet, supported codecs/resolutions/frame rates/audio, temperature/throttling, realistic full-size catalogues and the real provider. Complete the seven-day soak and long sports recording/upload/recovery runs. Simulated journals cannot certify real power-loss recovery, and a desktop Kodi test is not Pi emulation.

Keep multiview, VOD/catch-up, automatic commercial/overrun detection, remote access, other hardware ports, full favourites/resume synchronization and a household scheduler clearly deferred until separately built and validated.
