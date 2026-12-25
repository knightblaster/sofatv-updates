# SofaTV 2.0 feature scope

| Area | Implemented software | Qualification or boundary |
| --- | --- | --- |
| TV interface | Native Home, customizable rows/shortcuts, cached browsers, stable focus, nested Back/Home, large text/high contrast | Actual TV viewing distance and both remotes require physical checks |
| Responsiveness | Background network work, paged lists, indexed discovery, bounded artwork, direct remote notifications | 100 ms feedback / 500 ms cached-screen goals require Pi measurements; desktop QA includes transport overhead |
| Replay | Growing HLS EVENT with stable origin, live pause/seek, pinned media, one producer | USB required; at pressure capture stops and replay is retained until explicit Go Live |
| Household state | Explicit two-box pairing; profile preferences, favourites, history, watchlists, collections and schedules | Both boxes must be reachable on the LAN; latest revision wins settings conflicts; credentials/PINs never sync |
| Household DVR | Recording host visible, shared reservations, duplicate capture prevention, provider leases and renewal | Coordinator's configured limit controls total; coordinator outages fail closed for new captures |
| Sports | Team/league text matching, event-ID dedupe/retiming and identified end-time extension, padding/manual Extend | Actual reliable EPG/event identity needed; no external live-score feed or guaranteed overtime detection |
| Discovery | Indexed guide/local/cloud/provider search, watchlist and typed results | Cached metadata; missing provider catalogues require explicit refresh |
| Channels | Hide, rename, reorder, number, group visibility and custom collections | Edits scoped to profile/account and sync with paired box |
| Recordings/cloud | Paged inventory over 2,000, verified segment playback, offline summaries, optional thumbnails/cache, resumed downloads | USB capture then upload; cloud is not a live recording destination and does not replace the USB buffer |
| Phone | Pairing, persistent authenticated sessions, guide/search/scheduling/settings/health | Same home network; no credential-read API, Internet control service or push connection |
| Profiles | Separate viewing state; channel/category/rating/unrated restrictions and PIN-controlled changes | Requires usable ratings for age-based filtering; block unrated for conservative enforcement; each box sets its own PIN |
| Provider archives/VOD | Xtream movie/series/episode caches, catch-up and Restart TV adapter | Only advertised archive windows; provider clock/timezone and connection allowance must be usable |
| App OTA | Ed25519 trust, signed SHA256 payload, channel polling, staged activation/health rollback and idle install policy | No inbound push; checks about every 15 minutes or manually |
| System OTA | Dedicated selector + two independent system slots, signed inactive-slot writes/readback, one-time tryboot, health commit and previous-system trial | New image required; physical boot/power-loss/rollback tests open; EEPROM excluded |
| Reliability | Host functional/fault tests, native rendered UI and fixed-budget memory evidence | Seven-day real-Pi soak and 4K/audio/CEC/Wi-Fi/USB/power-loss matrix remain mandatory before stable promotion |

Multiview, voice control and commercial skipping are outside this release scope.
