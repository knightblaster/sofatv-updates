# SofaTV 2.0 RC1

A native, remote-operated IPTV appliance for Raspberry Pi 5 and an HDMI television. Ethernet and the Pi's built-in Wi-Fi are supported through LibreELEC networking. Link an existing Xtream subscription from the TV or a phone on the home network.

**This is a release candidate.** Physical Pi boot, both TVs/remotes, actual provider compatibility, 4K/audio, Wi-Fi reception, power interruption and seven-day qualification remain open. Host and rendered-screen evidence is described in VALIDATION.md; it does not certify the hardware.

## Flash and set up

Use the release's `SofaTV-Pi5-2.0.0-rc.1.img.gz` as a custom image in Raspberry Pi Imager. Writing it erases the selected card. Use a spare card, preferably 16 GB or larger, and HDMI0 (nearest USB-C). Choose Ethernet or Wi-Fi in Setup. The image defaults to fixed 1080p60 output for responsive navigation. On a 4K TV choose Settings → Picture and playback → Use TV preferred resolution / 4K; use Advanced display settings if the TV does not select its 4K mode. Video decoding and actual output still require checks with the TV and stream.

Your personalized local image can include your verified pCloud account. It is private and is never a public release asset. The public image contains no provider or pCloud credentials.

Direct Live is the faster-tuning default. Enabling USB-backed replay adds startup time while the first closed segment becomes available. Continuous replay uses the pinned InputStream Adaptive reader included in this image. Older app-only upgrades without that reader keep direct Live available and need the new image for continuous replay. Recordings and live replay require a separately selected USB drive. SofaTV does not format it. The internal 2 GiB storage is reserved for settings, guide caches and updates and does not automatically expand to the card. Leave the Pi powered, online and its recording drive connected for future timers. Switching off the television is fine if it does not also remove power from the Pi.

## What's new

- Arrange Home rows and shortcuts; use clear focus, Back and Home across nested screens.
- Personal profiles, watchlists, favourites, viewing progress and channel collections.
- Indexed search across guide programmes, channels, recordings and cached provider/cloud libraries.
- Native provider movies and series, plus archive/restart playback when the provider advertises it.
- Continuous live pause/rewind with one upstream producer and bounded USB storage. At capacity, saved replay stays available until you explicitly return to Live.
- Two explicitly paired TV boxes share safe settings and schedules. A coordinator grants provider leases and prevents duplicate captures. The coordinator's configured connection allowance is authoritative; a lost connection blocks new claims and eventually stops expired captures.
- Team/league guide rules, identified-event retiming, and extension when reliable EPG identity/end-time changes are available. No unsupported promise of automatic sports overtime detection: padding and manual Extend remain available.
- Paged pCloud inventory beyond the former 2,000-item view, verified playback, local/cloud preview cache, download checkpoints and clear recovery states.
- An authenticated LAN phone companion for guide browsing, search, scheduling and channel organization. No Internet-exposed push endpoint or credential-read API.
- Signed app OTA and a separate signed system OTA protocol with independent A/B boot slots.

## Updates and recovery

This candidate image follows the **Beta** GitHub Releases feed in `knightblaster/sofatv-updates`. Checks occur at startup, about every 15 minutes, and on request. App downloads are signature/checksum verified; optional automatic app installation waits for idle time and the selected maintenance window. Existing boxes retain their selected update channel.

System updates are explicitly installed while idle. They contain boot files, kernel, LibreELEC SYSTEM and its playback components. The updater verifies the signed download, prepares the inactive slot and reads it back before requesting the Pi firmware's one-time `tryboot`. After a healthy app/UI heartbeat for two minutes, it commits that slot. A failed health check requests a normal reboot. Before commitment, a normal restart or power cycle selects the previous committed system. A failure before Linux can run may require that power cycle. FAT selector writes and physical power-loss recovery are not certified here. EEPROM updates are excluded. Older images need a one-time reflash for the A/B partition layout; app OTA alone cannot repartition a card.

Settings and USB video remain outside the two system slots. Keep separate backups. A/B slots are not protection against a failed card or all forms of data corruption.

## Development and QA

Source has no browser runtime for the TV interface. Kodi handles native navigation and playback. Network/catalogue/cloud work runs in background workers; visible lists are paged and caches are bounded. The official LibreELEC ARM allocator defaults are retained; there is no forced collection, heap trimming or periodic process restart to disguise memory growth.

All workstation tests start muted with interface sounds disabled. The actual Pi image keeps audio enabled. Use `nice -n 10 ionice -c 3` for long builds/tests and no more than four workers. Run tests serially with `python3 -m unittest discover -s tests -v`; loopback/media tests must execute, not silently skip. QA fixtures must remain isolated from real accounts and release seeds.

See FEATURE-MATRIX.md, QA.md, MEMORY.md and MAINTAINING.md. The image builder only opens regular workspace files; it never flashes a card. The installed system updater is separately guarded to write only a validated inactive system partition on the device.
