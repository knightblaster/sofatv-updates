# SofaTV 1.5 RC1 scope and acceptance

The 1.0 RC1 functions remain available. This table tracks the additional UI/QA work authorized for 1.5. Code in a candidate is not physical qualification; exact current evidence is recorded in VALIDATION.md and release JSON assets.

| Area | Implemented software | Required acceptance |
| --- | --- | --- |
| Home | Four simultaneous rails, cached logos/text fallbacks, actionable empty cards, stable item selection, persistent navigation | Native journeys and all themes; favourite/resume within three selection steps excluding list movement; actual TV-distance review |
| Player | Compact controls, More menu, native replay/recording position, explicit live/pause/replay labels and captured-buffer information | Real pause/seek/Go Live, honest live timeline availability, no extra provider stream; physical codec/audio/CEC testing |
| Library | Global local grouping, metadata-only episode labels, progress/watched/keep, storage/verified/pending badges, contextual actions and separate deletion scope | Group/member Back preservation, no unintended deletes or duplicate actions, real drive removal/full/replacement; cloud inventory cap is 2,000 |
| Guide | Preserved time anchor, event/budget badges, basic-remote hints, selected-event restoration, day/group navigation | Native vertical/time paging and cancellation; provider metadata/mapping and large-list Pi performance |
| Scheduling | D-pad date/time/day/duration pickers, review before commit, series/keyword/weekly/manual flows, conflict choices, repeat guards | Exact one-timer creation, Cancel changes nothing, correct timezone/padding and a multi-hour sports capture |
| Settings/setup/recovery | Branded dialogs, setup checklist, Help / status actions, Settings PIN guard, larger text/contrast and broad-script body font | Unconfigured/offline/missing-data states, Unicode/long text, no focus on hidden controls, both remotes/TVs |
| QA automation | Guarded synthetic provider/profile, native remote journeys, ancestor visibility/focus checks, masked screenshot comparison and CI | Reviewed baselines; meaningful visible/actions assertions; test bridge excluded from app/image; exact tested build recorded |
| Performance/endurance | Batched local inventory, SQL grouping/Continue filtering, metadata-only cloud group headers, host benchmark and bounded soak runner | Pi focus ≤100 ms and cached screens ≤500 ms are proposed release targets, not achieved claims; seven-day physical soak remains required |
| Diagnostics/release | Bounded local schema-filtered events, redacted export, signed Stable/Beta app OTA and rollback | Physical upgrade/rollback/power interruption, protected-work deferral, artifact/secret checks and anonymous signed-feed verification |

## Release status

Use **v1.5.0-rc.1** with numeric app **1.4.91** as a prerelease. Keep stable Latest on 0.3.0. Higher candidates can use 1.4.92; stable 1.5.0 sorts above every such candidate. No unresolved critical/major issue in a supported configuration may be hidden by changing the version label. Physical gates and the seven-day run remain open until actual evidence exists.

## Deliberate limits

Live replay is a bounded frozen window; EOF/pressure may return to live. Sports padding/extension is manual. Series/new-only matching needs provider metadata. Cloud-only playback is not an independent recorder. Cloud group headers use at most 2,000 cached summaries. Favourites/resume/connection budgets are per box. The card's system partition stays 2 GiB; use USB for video. OS/firmware/helper/FFmpeg updates are separate. No VOD/catch-up, multiview, household coordinator or other hardware port is implied by 1.5.

Legacy/imported recordings can have seeking limits. A single long TS part can reset to its beginning after an apparent seek, and older HLS recordings that reset timestamps in every part can reach EOF when resuming or seeking. Keep those recordings and test from the beginning before relying on resume. This candidate preserves their video; new HLS capture uses continuous timestamps and normal approximately 15-second parts, with native evidence recorded separately.

The final five-minute desktop smoke completed 22 cycles with no functional failures or restarts. Passive RSS grew from about 294 MiB to 710 MiB; the cause is unattributed. No retained catalogue DB descriptors or significant memory/I/O pressure were found. This is an open long-run memory finding, not a leak-free or Raspberry Pi qualification claim. TCP sampling observed at most one Kodi-owned and one server ESTABLISHED socket, with closing sockets explaining the raw provider-handler counter peak of three; sub-sample overlap is not ruled out.
