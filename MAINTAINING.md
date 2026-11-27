# Maintaining SofaTV releases

The public repository contains app source, the modified shell, build tools and the public update verification key. Provider configuration, recordings, generated image seeds, desktop test profiles and private signing material must never be committed.

## Publish a future app release

1. Make and review the source changes. Preserve backwards compatibility of account/timer data so the previous app can still run after rollback. Update the source app/shell versions together for a new image.
2. Run the backend tests: `nice -n 10 ionice -c 3 python3 -m unittest discover -s tests -v`. Test the native TV flow and recording changes, then test on the real Pi/provider before a broad rollout.
3. Keep the existing Ed25519 private key **outside the checkout and public release assets**. A replacement key will not be trusted by already-flashed devices. The public anchor is `tools/trusted-update.pem`; the builder refuses a mismatching key.
4. Build, for example:

```sh
python3 tools/build_update.py --version 0.2.1 \
  --repo knightblaster/sofatv-updates \
  --key /private/backup/sofatv-update-private.pem \
  --out /path/to/release-assets
```

5. Prepare release notes and a source archive of that exact app revision. Create a GitHub draft release tagged `v0.2.1` with `SofaTV-app-0.2.1-rpi5-aarch64.zip`, `sofatv-update.json`, `sofatv-update.sig`, source and checksums. Review the assets, then publish as a normal release and make it Latest. The feed uses GitHub's `/releases/latest/download/`; drafts and prereleases are not the production feed. Titles/notes can still clearly identify a preview.
6. Download the published manifest, signature and ZIP anonymously, verify them with the image's public key, and test staging from the previous app version before asking users to install. Existing boxes on the same or newer version should report up to date.

The manifest binds version, Pi 5 target, bootstrap compatibility, package size, SHA256 and a release URL in the configured repository. Packages can replace only `script.sofatv` and `skin.sofatv`. The stable helper/key, userdata, OS and FFmpeg tools cannot be replaced by this app-update path. Use a one-time new image for incompatible helper changes. Do not publish a different archive under an already installed version: boxes require a strictly newer version.

## Pi image

See README.md for image assembly. `tools/fetch_ffmpeg.py` restores the pinned official LibreELEC dependency in a Git checkout. Keep official FFmpeg Tools architecture/version unchanged unless separately tested on the image. Its binaries are included in the source ZIP/release image and ignored by Git to keep source history small.

The initial release is a hardware-untested preview. Host tests do not validate ARM shared-library loading, systemd drop-in behaviour on a Pi, HDMI-CEC or provider performance. Keep these limits visible in release notes until tested. The app updater does not provision or deploy Android/CoreELEC versions.

## Key custody

Maintain two private backups of the signing key. Do not put it in GitHub Actions, release attachments, a source ZIP or a box. The public verification key is safe to publish. For the first image, key generation was a local maintenance operation; subsequent builds must reuse that same key. A key compromise requires an out-of-band replacement image because this app updater intentionally cannot change its own root of trust.
