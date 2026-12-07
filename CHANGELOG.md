# Changes

## 1.2.0 — lookback window

- Added `max_age_hours` (default 24, range 1–168). Unread posts older than the window are skipped and marked read, so asking for news after a long break returns current posts instead of working through a weeks-old backlog one batch at a time.
- A staged batch older than 30 minutes (or staged by an earlier version) is rebuilt instead of being replayed.
- A batch that would exceed the 19,000-character AI input cap is now cut at the cap instead of failing on every request. Only the included posts advance the checkpoint; the rest stay unread and `more_may_remain` is set.

## 1.1.1 — build fix

- Fixed image build failure (`addgroup: group 'news' in use`). The Alpine base image already defines a `news` group/user, so the app now runs as a dedicated `tgnews` account.

## 1.1.0 — configurable sources

- Removed hardcoded Telegram channel usernames from application source code.
- Added `channels` list to Home Assistant Configuration tab; default empty.
- Added configurable per-channel batch size, per-post character cap, briefing word guideline, and deduplication preference.
- Initial checkpoints are based on configured channels. Newly added channels start from latest while existing checkpoints remain intact.
- Updated Home Assistant voice script aliases to be topic-independent.
- Corrected documentation for repository-specific internal app hostnames.
- Added unit tests for validation, checkpointing, and source-list changes.
