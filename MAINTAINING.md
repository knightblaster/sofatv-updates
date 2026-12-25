# Maintaining SofaTV 2.0

## Release boundaries

Ship new work as a candidate until the hardware matrix is complete. Keep stable `v0.3.0` as GitHub's latest release while 2.0 is unqualified. The candidate tag is `v2.0.0-rc.1`; its numeric Kodi/app/system version is `1.99.1`, so stable `2.0.0` sorts higher. A subsequent candidate can use `1.99.2`.

The public repository is `knightblaster/sofatv-updates`. Publish only explicit public asset basenames. Never upload the private pCloud image, account files, device profiles, update signing key, or arbitrary output-directory contents. Scan every payload, ZIP member and decompressed image against the actual private token and key before publication. Keep the signing key offline from the boxes; images contain the public key only.

App updates replace only `script.sofatv` and `skin.sofatv`; their stable image helper independently checks signature, target, hash, paths, version and health. The separate image-installed system updater verifies and writes the inactive system slot. It never downloads or packages persistent user storage. Do not replace it through an ordinary app archive. A future protocol/layout change needs its own reviewed migration path.

## Build

Use Python 3.9+, e2fsprogs and dosfstools. The source seed needs the pinned LibreELEC ARM FFmpeg and InputStream Adaptive add-ons. Restore them with tools/fetch_ffmpeg.py and tools/fetch_inputstream.py. The latter verifies the exact 21.5.22.1 ARM64 tree before seed assembly; native replay uses its growing timeline and does not create another disk buffer. Binary files are omitted from Git and included in the release Source ZIP. Matching licenses are under licenses/inputstream.adaptive and copied into the image. The base is `LibreELEC-RPi5.aarch64-12.2.1.img.gz`, SHA256 `b250112d494e5c0305ad72faf4f6d35588aa68f5ea1536f520766aebb4184485`.

Run long commands with `nice -n 10 ionice -c 3` and at most four workers. `tools/build_image.py` accepts regular workspace files only. It produces a 16 MiB selector, two 512 MiB system slots and a 2 GiB persistent storage partition. The upstream kernel, SYSTEM and boot firmware file contents are retained; UUID/cmdline configuration changes are intentional. Independently verify the full boot-byte differences, partition ranges, filesystem contents and gzip stream.

`tools/build_update.py` signs the app archive. `tools/build_system_update.py` signs the compressed system slot and both prepared slot checksums. Use the key that matches `tools/trusted-update.pem`; the tools reject another key. Build private images separately using the verified local pCloud configuration and a filename containing `private`. Those files must remain mode 600 in a mode 700 directory.

## Device startup and recovery

The stable helpers live in `/storage/.config/sofatv`. App activation runs before Kodi, with its app health check after startup. The independent system-health unit belongs to `kodi.target`, orders after `kodi.service`, and uses a soft `Wants` dependency. Putting it under `multi-user.target` while ordering it after Kodi creates a graphical-boot ordering cycle. Making it require successful Kodi startup would prevent recovery precisely when Kodi fails.

The Pi firmware chooses partition 2 or 3 through partition 1's `autoboot.txt`. Signed installation prepares and reads back the inactive slot before a one-time tryboot. The system-health helper checks a current-boot UI heartbeat for two continuous minutes before committing. It recovers commit bookkeeping after interruption. An unexpected health-helper error during the matching pending trial requests a normal reboot. A pre-Linux failure can require a power cycle; FAT/power-loss behavior needs physical qualification. EEPROM updates are excluded.

The Kodi settings seed must include the settings handlers' `<resolutions/>` and `<viewstates/>` nodes. Omitting required handlers can make Kodi reload defaults. Real images keep audio enabled. Isolated QA profiles additionally start with mute, zero volume and no interface sounds.

## Data and responsiveness

Keep network and expensive media work off GUI callbacks. Lists use cache-only queries and bounded pages; thumbnails are optional, generated one at a time while idle, and cached within fixed limits. Profile restrictions must be checked again at the service playback boundary, not only when rendering lists.

Schema changes must be safe across Kodi's independent service/UI Python interpreters. Use a process-safe schema lock and one transaction for virtual tables, triggers and initial backfill. A readiness marker must represent a complete migration. Do not use an unprotected existence-check/CREATE pair or `executescript` that commits half the migration.

The household coordinator grants expiring upstream leases. Retain a lease until the native Stop callback actually closes its source. Shared recording/replay uses one upstream lease. New claims fail closed if the coordinator is unreachable. The coordinator's configured connection limit is authoritative. Settings sync resolves whole settings snapshots by the latest user edit; progress merges independently by item. Each TV has its own PIN. Phone sessions expire; actively paired TV sessions renew. Unpairing revokes box access.

Keep LibreELEC's ARM allocator startup defaults. Never force garbage collection, trim the heap or periodically restart the app to manufacture a memory pass. Preserve failed/incomplete measurements and bind every report to its actual source, runtime and policy. See MEMORY.md and QA.md.
