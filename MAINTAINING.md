# Maintaining SofaTV releases

The public repository contains app source, the modified shell, build tools and the public update verification key. Provider configuration, pCloud tokens, recordings, generated image seeds, desktop test profiles and private signing material must never be committed. Keep personalized provisioning material outside the public source/image/release folders; the signed public package must be identical for every box and contain no account secrets.

## Publish a future app release

1. Make and review the source changes. Preserve backwards compatibility of account/timer data so the previous app can still run after rollback. Update the source app/shell versions together for a new image.
2. Run the backend tests: `nice -n 10 ionice -c 3 python3 -m unittest discover -s tests -v`. Test the native TV flow and recording changes, then test on the real Pi/provider before a broad rollout.
3. Keep the existing Ed25519 private key **outside the checkout and public release assets**. A replacement key will not be trusted by already-flashed devices. The public anchor is `tools/trusted-update.pem`; the builder refuses a mismatching key.
4. Build, for example:

```sh
python3 tools/build_update.py --version 0.3.1 \
  --repo knightblaster/sofatv-updates \
  --key /private/backup/sofatv-update-private.pem \
  --out /path/to/release-assets
```

5. Prepare release notes and a source archive of that exact app revision. Create a GitHub draft release tagged `v0.3.1` with `SofaTV-app-0.3.1-rpi5-aarch64.zip`, `sofatv-update.json`, `sofatv-update.sig`, source and checksums. Review the assets, then publish as a normal release and make it Latest. The feed uses GitHub's `/releases/latest/download/`; drafts and prereleases are not the production feed. Titles/notes can still clearly identify a preview.
6. Download the published manifest, signature and ZIP anonymously, verify them with the image's public key, and test staging from the previous app version before asking users to install. Existing boxes on the same or newer version should report up to date.

The manifest binds version, Pi 5 target, bootstrap compatibility, package size, SHA256 and a release URL in the configured repository. Packages can replace only `script.sofatv` and `skin.sofatv`. The stable helper/key, userdata, OS and FFmpeg tools cannot be replaced by this app-update path. Use a one-time new image for incompatible helper changes. Do not publish a different archive under an already installed version: boxes require a strictly newer version.

## How a published change reaches the Pi

Publishing a correctly signed, newer normal GitHub release as **Latest** is the deployment trigger. A 0.3.0 box polls at startup and roughly every 15 minutes (±60 seconds); no separate push signal or inbound connection is sent. Offline/busy boxes wait until they can check. Its persisted notice is shown once per downloaded version. Manual installation remains the default; optional automatic installation uses the same current playback/recording safety gates.

The first 0.3.0 app update can be installed on an existing 0.2.0 image without reflashing: bootstrap version 1 and the trusted key/activation formats are unchanged. A 0.2.0 box still checks about every six hours until that update is installed, or the user can use **Updates → Check and download updates**. A 0.1.0 box needs the one-time helper-enabled image flash.

Do not describe every requested change as automatically deployable through app OTA. UI, scheduling, upload and other app/shell changes fit this path; a kernel, firmware, system dependency or boot-helper change needs separate packaging and validation. Maintain backwards-compatible userdata so rollback can still open the account, timers and cloud queue.

## Wi-Fi and pCloud maintenance

Wi-Fi uses LibreELEC’s built-in ConnMan/network settings. Do not add another wireless daemon or put a passphrase in app data, source, image seed or logs. Keep the no-network first-setup entry reachable by remote. Physical radio scanning/reconnection, regulatory-domain settings and sustained throughput require a Pi test.

pCloud capture is **local USB first, upload later**. Verify both US/EU API host selection, credential-free errors, streamed upload memory use, interruptions, restart recovery and retry backoff. Never remove local files automatically or treat an HTTP 200 alone as a successful upload: confirm pCloud’s API result and file metadata. Keep deterministic remote folders/names so retries do not accumulate duplicate filenames. A paused/interrupted part can be uploaded again from its start; do not promise byte-range resume.

Keep all pCloud authorization per device, local and permission-restricted. Public setup uses **Recordings → pCloud uploads → Link/relink with computer** and the computer link tool’s `--credentials /private/pcloud-link.json` argument; keep that credential file outside the repository and release assets. A separately prepared personal image may be prelinked, but must never be uploaded as the generic public image. Use dedicated temporary test files for an authorized real-account smoke test, and record the outcome without token values. Do not transfer a desktop account database or raw credential store into the release. Native upload/pairing tests and API mocks do not prove sustained Wi-Fi recording/upload performance.

## Pi image

See README.md for image assembly. `tools/fetch_ffmpeg.py` restores the pinned official LibreELEC dependency in a Git checkout. Keep official FFmpeg Tools architecture/version unchanged unless separately tested on the image. Its binaries are included in the source ZIP/release image and ignored by Git to keep source history small.

The initial release is a hardware-untested preview. Host tests do not validate ARM shared-library loading, systemd drop-in behaviour on a Pi, HDMI-CEC or provider performance. Keep these limits visible in release notes until tested. The app updater does not provision or deploy Android/CoreELEC versions.

## Key custody

Maintain two private backups of the signing key. Do not put it in GitHub Actions, release attachments, a source ZIP or a box. The public verification key is safe to publish. For the first image, key generation was a local maintenance operation; subsequent builds must reuse that same key. A key compromise requires an out-of-band replacement image because this app updater intentionally cannot change its own root of trust.
