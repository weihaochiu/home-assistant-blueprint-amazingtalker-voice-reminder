# Changelog

All notable changes to this project are documented here.

## v0.5.1 - 2026-12-13

### Fixed

- Emit one diagnostic header for an active heartbeat and keep its completion event when scheduled refresh is disabled at the configured time.
- Use the first entry for each calendar in both morning summaries and reminders.
- Keep unrelated reminders eligible when a targeted calendar refresh or follow-up query fails. Final verification still requires a new state report and a matching lesson.
- With volume restoration enabled, skip both volume writes for a player already at the announcement volume. Overlapping announcements can still interrupt one another.

### Security

- Exclude credentials, private key copies, hard-linked files and symbolic links from source backups. Skip the repository's backup output directory while preserving ordinary nested folders named `backup`.

### Tests

- Render the Blueprint templates for diagnostics, schedules, reminders, verification and playback. Check version markers against `VERSION` across the Blueprint, documentation and example logs.

## v0.5.0 - 2026-08-21

### Added

- Added opt-in, structured diagnostic logging with correlated run IDs, normal/debug detail levels, and safe/detailed privacy modes.
- Added fixed diagnostic event codes for scheduled refresh, morning summaries, calendar queries, targeted refresh, reminder verification, TTS dispatch, per-player playback, and volume restoration.
- Added a retention hint input with an explicit pure-Blueprint limitation: Home Assistant system-log or file rotation and cleanup remain installation-managed.
- Added privacy, schema, defaults, and empty-heartbeat noise regression tests.
- Added a Traditional Chinese diagnostic logging guide and synthetic JSONL example.
- Added the workspace-standard verified pre-push source backup with latest-10 retention.

### Changed

- Standardized existing warning logger names and added run/event correlation without making diagnostic logging mandatory.
- Kept action outcomes conservative: services without observable success responses are recorded as `action_dispatched`, not `success`.
- Kept one diagnostic flow header when scheduled refresh and reminder work share the same execution.

### Security

- Diagnostic payloads serialize only explicitly allowlisted fields. Safe mode omits learner names and event summaries; all modes exclude private Calendar URLs and credentials by design.
- Detailed-mode learner and summary fields are replaced with `[redacted]` when they contain URL or common credential markers.

## v0.4.1 - 2026-08-21

### Changed

- Replaced abstract phrase names with complete spoken sentence examples in the Blueprint UI.
- Changed morning and pre-class phrase selectors from dropdown/chip presentation to the native list-style multi-select UI where supported by Home Assistant.
- Kept existing stable machine IDs so existing v0.4.0 automation selections remain compatible.
- Clarified that Grace and 30 minutes are examples only.

### Fixed

- Improved spacing in the short pre-class reminder: “別忘了，30分鐘後有 Grace 的 AmazingTalker 課程。”

## v0.4.0 - 2026-08-21

### Added

- Initial development version of the AmazingTalker multi-learner voice reminder Blueprint.
- Scheduled calendar refresh, morning summaries, configurable pre-class reminders, cancellation verification, multi-player TTS, volume restoration, tests, and documentation.
- Visible v0.4.0 information in the Blueprint title, description, and first input section.
- Selectable built-in morning announcement phrases.
- Selectable built-in pre-class reminder phrases.
- Pure random phrase selection when multiple phrases are selected.

### Changed

- Redesigned scheduled refresh configuration using the Home Assistant choose selector.
- Weekly refresh now supports multiple weekdays, and monthly refresh supports multiple month days.
- Monthly dates beyond the end of shorter months fall back to that month's final day and collapse to one refresh when multiple selections resolve to the same date.
- Irrelevant weekly and monthly fields are no longer shown for other schedule modes.
- Reused the reminder heartbeat for scheduled refresh while keeping both flows independent.
- Raised the minimum Home Assistant version to 2026.1.0.
- Removed the legacy scheduled-refresh compatibility section and its `update_time`, `update_weekday`, and `update_month_day` inputs.
- Scheduled refresh now accepts only the structured daily, weekly, or monthly choose-selector value; legacy scalar or malformed values fail safe without running a scheduled refresh.
- Confirmed from Home Assistant 2026.1.0 source that stale removed input keys are accepted and ignored, while users must resave a structured schedule to restore scheduled refresh.
- One selected phrase remains fixed; multiple selected phrases may repeat consecutively by design.

### Safety

- Legacy scalar scheduled-refresh values remain fail-safe and do not run scheduled refresh.
- Added a local-midnight, normally once-daily `system_log` migration warning for a recognized legacy scalar schedule.
- Morning summaries and pre-class workflows remain active while a legacy scheduled-refresh value waits for migration.

### Documentation

- Expanded the AmazingTalker Account Settings → Connect to Calendar → Copy URL → Home Assistant Remote Calendar setup guide.
- Added field-by-field Remote Calendar instructions, private URL handling, calendar entity verification, multi-learner examples, and first-time troubleshooting.
