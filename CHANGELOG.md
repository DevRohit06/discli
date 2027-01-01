# Changelog

All notable changes to discli are documented here.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
Versions before 0.11.0 are documented in
[GitHub Releases](https://github.com/DevRohit06/discli/releases).

## [0.14.0] - 2027-01-02

Sticker, soundboard, and bot commands, many smaller gaps in the command tree
filled, readable errors, and a round of permission fixes.

### ⚠ Breaking

- **`discli serve` refuses destructive actions unless started as
  `discli --yes serve`.** This applies under every profile, including `full`, to
  `delete`, `message_bulk_delete`, `member_timeout`, `webhook_delete`,
  and `dashboard_delete`.
  Without `--yes` they return an `error` response.
- **`--profile` and `DISCLI_PROFILE` only narrow the stored profile.**
  `discli --profile full ...` no longer lifts a restricted one. To restore full
  access, set `active_profile` to `full` in `~/.discli/permissions.json`.
- **The `chat` profile loses `message delete`, `message bulk-delete`, and
  `interact dashboard delete`.**
- **`audit clear` and `interact dashboard delete` ask for confirmation.** Scripts
  need `discli --yes`.
- **`config show --json` masks the token.** Scripts that read the token from it
  must read `~/.discli/config.json` instead.

### Added

- **`global_name` and `display_name`** in `member list`, `member info`,
  `member search`, and the `serve` actions `member_list` and `member_info`
  (#41, thanks @doggy8088).
- **`mentions`** in `listen` and `serve` message events: the `id` and `name` of
  every mentioned user (#1).
- **`discli doctor` reports a `config.json` that other local users can read**
  (macOS and Linux, #40).

- **`discli sticker list | upload | delete`** — server stickers. Upload checks
  the 512 KB limit and the 2–30 character name before the request is sent.
- **`discli member search <server> <query>`** — search by username or nickname
  through Discord's member search endpoint, which works without the Server
  Members privileged intent.
- **`discli member bulk-ban <server> <user_ids...>`** — ban up to 200 users in
  one request, including users who are not in the server. Message deletion
  defaults to 0 days (`--delete-days 0-7`).
- **`discli member prune <server> --days N [--dry-run]`** — kick members inactive
  for 1–30 days. `--dry-run` reports the count without changing anything.
- **`discli message forward <source> <message_id> <destination>`** — forward a
  message to another channel.
- **`discli channel clone <channel> [--name] [--category]`** — copy a channel's
  settings and permission overwrites into a new channel. The copy goes through
  the HTTP layer directly because `GuildChannel.clone()` needs the Gateway guild
  cache, which one-shot sessions do not have.
- **`member info`** now shows `guild_tag` when a member displays a server tag.
- **`discli soundboard list | upload | delete | play`** — soundboard sounds.
  Upload checks the 512 KB limit and extension locally; `play` needs the bot to
  already be connected to the voice channel.
- **`discli server widget show | settings | edit`** — the public widget data and
  its enabled/invite-channel settings.
- **`discli event subscribers <server> <event_id>`** — users interested in a
  scheduled event.
- **`discli voice set-status <channel> <text>`** — sets a voice channel's status
  line (≤500 characters, `--clear` removes it). Complements the read-only
  `voice status`.
- **`discli bot whoami`** — the bot's user, its servers, and its permission
  bitfields. **`discli bot identity set`** changes the avatar and/or the bot's
  nickname in one server.
- **`discli invite create --role <role>`** — roles granted to users who join
  through the invite (repeatable). Sent as `role_ids`.
- **`discli message forward --only attachments|embed`** — forwards only the chosen
  attachments (`--attachment-id`) or embeds (`--embed-index`) as a snapshot.

- **`discli channel move <channel> <category>`** — move a channel into a
  category, or out of one with `none`. `--sync-permissions` copies the
  destination category's overwrites onto the channel; on a one-shot REST
  session discord.py's own `sync_permissions` path silently does nothing
  (the guild channel cache is empty), so discli copies them explicitly.
- **`discli channel set-user-limit <channel> <limit>`** — user cap for a
  voice (1–99) or stage (up to 10000) channel; `0` clears it. Text channels
  are rejected before the API sees them.
- **`discli role move <server> <role> <position>`** — reorder a role in the
  hierarchy instead of dragging it in Discord's UI.
- **`discli role sync <server> <source> <target>`** — copy one role's
  permissions onto another (permissions only; name, color, hoist, and
  mentionable are untouched).
- **`discli member list --roles`** — attach each member's roles and sort the
  list by role hierarchy. Reads the raw role ids from the member payload
  because `fetch_roles()` does not fill the guild's role cache.
- **`discli message bulk-send <channel> <text> ...`** — send several messages
  in order, with `--delay` (default 0.5s) between them to stay inside
  Discord's 5-per-5-seconds-per-channel limit.
- **`discli audit search [QUERY]`** — search the local `~/.discli/audit.log`
  by text, `--command`, or `--user`. Discord's own server audit log remains
  `discli server audit-log`.
- **`discli webhook edit <channel> <webhook>`** — change a webhook's name
  and/or avatar (`--avatar` takes an image path).
- **`discli event edit <server> <event_id>`** — edit a scheduled event's
  name, description, times, location/channel, or status; only the options
  passed are changed.

### Changed

- **`message get` returns embeds in the same shape as `message list`, `history`,
  and `search`**, adding `fields`, `footer`, and `author` (#19).
- **Locked dependencies refreshed**, including security fixes in `urllib3`, `idna`, and
  `multidict`, and tested against `openai` 3.x and `deepgram-sdk` 7.x.
- **Embed-only messages no longer print a dangling `: `** in plain-text output (#19).

### Fixed

- **`server apply`** sets `default_message_notifications`.
- **ElevenLabs and OpenAI text-to-speech** work with current SDKs. ElevenLabs called a
  method the SDK removed, and OpenAI iterated a synchronous stream as an async one.
- **Scheduled actions that need confirmation fail with a clear message** instead
  of waiting forever for an answer.

- **Errors are plain sentences, not raw codes or tracebacks.** Discord error codes map to
  messages such as "That channel does not exist" or "The bot does not have the permission for
  this action", with the rejected field for validation errors (50035). Unknown codes fall back
  to a message based on the HTTP status, followed by Discord's own text.
- **No traceback in normal use.** A network failure prints "Could not reach Discord". Any
  unexpected error prints one line and a hint. Set `DISCLI_DEBUG=1` to see the full traceback.
- **`--yes`, `--json`, `--token`, and `--profile` placed after the command** now say where the
  option belongs, instead of "No such option".
- **A damaged `~/.discli/config.json` no longer blocks every command.** It is ignored with a
  warning, and `config set` refuses to overwrite it, so the rest of the file is kept.
- **`audit show` skips damaged lines** instead of failing.
- **`serve` JSON error events and `setup` token checks** use the same plain messages.

- **`interact` spec errors** (bad JSON, missing fields, mixed dashboard layouts, zero
  workflow steps) print a clean error instead of a Python traceback.
- **`interact dashboard delete` no longer reports success for unknown IDs.** It finds the
  dashboard's message by its `dash:<id>:` controls in the channel; if none is found it fails.
- **`role move` reports the position Discord actually used**, read back after the move.
- **`server onboarding edit` prints the values it set**, not only the field names.
- **`server widget show`** distinguishes "enabled, not published yet" from "disabled" by
  checking the private widget settings.
- **`channel set-permissions`** accepts the `view_channel` alias of `read_messages`.
- **`-h` works as `--help`** on every command.
- **Output is line-buffered** on stdout, so `listen`, `serve`, and `schedule run` lines
  reach pipes and files as they happen.
- **`webhook create`** warns on stderr that the returned URL is a credential.
- **`automod edit` help** lists what it cannot change (action, alert channel, timeout, enabled state).
- **`permission set` help** explains how to restore full access from a restricted profile.
- **`setup` hint** now shows the working form, `discli --json doctor`.

- **Security: `discli serve` ignored the permission profile.** Every stdin action ran
  without a profile check, so `chat` could delete messages and create channels through
  `serve` even though it denied them directly. Each action now maps to a command and is
  checked; destructive actions need `discli --yes serve`; unmapped actions are refused under
  restricted profiles.
- **Security: `--profile` and `DISCLI_PROFILE` could widen the stored profile**, so
  `discli --profile full ...` got past a restricted profile. A per-invocation profile can
  now only narrow the stored one.
- **Security: `config show --json` printed the full bot token.** It now masks the token
  as the plain view does.
- **Security: `role assign` could hand out administrator roles** under `moderation` and
  `chat`. Roles with administration or moderation permissions are refused outside `full`.
- **Destructive commands without confirmation:** `interact dashboard delete` and
  `audit clear` now ask first. `audit clear` also records itself in the fresh log.
- **Audit log coverage:** every confirmed destructive command is written to the audit
  log, not just the few that logged by hand.
- **`chat` profile:** `message delete`, `message bulk-delete`, and `message bulk-send` are
  no longer granted through the bare `message` prefix; the subcommands are listed.
- **Local commands skipped the profile check:** `audit show`, `audit search`, `config show`,
  `doctor`, `schedule list`, `permission show`, and `permission profiles` now enforce it.
- **Scheduled actions refuse `--yes` at run time too**, so entries saved before the
  add-time check cannot run destructive commands unattended.
- **`message forward --only`** reads the copy from the message snapshot. A forward's
  own `content` is empty on Discord, so the copy check could not see it. An empty copy
  now reports a Message Content intent hint.
- **Forwarded copies in readers.** `listen`, `message search`, and `message get` include
  copied text and attachments; before, forwards looked empty.
- **Scheduled actions reject `--yes`**, so a recurring destructive command cannot run unattended.
- **`chat` profile denies `message forward`**, so content cannot be copied from private
  channels into public ones.
- **`channel clone --category`** takes the target category's permissions, as
  `channel move --sync-permissions` does, instead of keeping the source's overwrites.
- **`invite create --role`** refuses roles with administrator, management, or moderation
  permissions, since a non-expiring invite would grant them to anyone with the link.

- **`channel clone` and `invite create --role`** crashed on channels resolved over
  REST (`'TextChannel' object has no attribute 'guild_id'`). Both now read the raw
  channel payload from `GET /channels/{id}`, which always includes `guild_id`.
- **`message forward --only`** crashed on REST-fetched messages. The command now
  reads the raw message payload, and the reference carries the source guild ID.
- **`message forward --no-fail` removed.** A forward snapshots the original message
  when it is sent, so a deleted original cannot be forwarded and the flag could
  not help. A deleted source now gives a clear error.
- **`voice set-status --clear`** no longer requires a dummy TEXT argument.
- **`message forward --only`** reported success with an empty message in the
  report. Discord keeps a forward's content in `message_snapshots`, not the
  top-level `content`/`attachments`/`embeds`, which the earlier check read.
  The command now reads the copy from the snapshot and fails if the selected
  attachments or embeds are missing from it. **`message get`** shows the copied
  content of a forwarded message.
- **`server widget show`** explains that the widget is disabled (50004) and how to
  enable it. **`soundboard play`** explains that the bot must be in the voice
  channel (50168).

- **`discli event create` no longer fails with Discord error 400 (50035).**
  Discord requires `privacy_level` on scheduled-event creation and discli
  never sent it, so every attempt was rejected before anything was created.
  Events are now created guild-only — the only level Discord accepts for
  scheduled events, and the only member `discord.PrivacyLevel` carries in
  discord.py 2.7.1.

- **`discli event create/edit` accept offset-less timestamps.** discord.py
  raises "start_time must be an aware datetime" before anything is sent,
  while discli's help and docs show examples without an offset. A bare
  timestamp is now treated as UTC (the same default `schedule --tz` uses);
  the JSONL `event_create` action in `discli serve` gets the same
  treatment.

- **`discli emoji rename` reports success instead of crashing.** discord.py's
  `Emoji.edit()` rebuilds its return value through the Gateway guild cache,
  which is empty on a one-shot REST session — the rename succeeded
  server-side and then the reconstruction raised `AttributeError`, so the
  command reported failure for a change that had landed. The command now
  calls the HTTP layer directly and reports the new name.

- **`discli voice where` no longer crashes with `AttributeError`.**
  `guild.voice_states` was removed in discord.py 2.x; the voice-state cache
  lives in `guild._voice_states`, populated under the voice-states intent
  this command already requests. The JSONL `voice_where` action in
  `discli serve` carried the same defect and is fixed too.

### Documentation

- **`docs/reference/cli-commands.mdx`** now documents every command in the CLI, including the
  AutoMod, bot identity, emoji, interact, invite, schedule, setup, soundboard, sticker, and
  voice commands, and the message, member, channel, and server commands added since 0.11.0.
  Sections are generated from the Click definitions, so arguments and options match the code.
- **`skills/discord-moderation`** covers the bulk moderation commands and the privilege limits
  on roles and invites.
- **`skills/discord-bot`** explains that `serve` checks every action against the permission
  profile and requires `discli --yes serve` for destructive actions.


## [0.11.0] - 2026-08-25

A survey of discord.py 2.7.1 found roughly twenty guild-management APIs that
ship in the version discli already pinned but that discli never called. This
release wires up the useful ones, adds scheduling, and fixes several bugs found
only by running the commands against a live server.

### ⚠ Breaking

- **`--profile moderation` no longer grants everything.** It was defined as
  `allowed: ["*"]`, byte-identical to `full`, so selecting it for least
  privilege did nothing while the docs advertised a "moderation-safe subset".
  It is now an allowlist: read access, member and content moderation, AutoMod,
  channel lockdown, plus voice and interactions. It can no longer create or
  delete channels and roles, edit server settings, manage webhooks or emoji,
  schedule commands, clear the audit log, or change the permission profile.
  Use `--profile full` for the old behaviour.

- **`--profile chat` no longer grants `config set` or `server apply`.** The
  profile listed the bare group names `config` and `server`, and patterns match
  by prefix, so it reached every command those groups contain — including
  overwriting the stored bot token and restructuring (or, with `--prune`,
  deleting) a server.

- **Permission profiles are now enforced for commands that do not call
  Discord.** The check previously lived only in the HTTP paths, so
  `permission set`, `audit clear`, `config set`, `schedule *`, `serve`, and
  `listen` ignored the active profile entirely. Scripts relying on a restricted
  profile to run those commands will now be denied.

### Added

- **`discli invite`** — `list`, `create`, `info`, `delete`. `create --activity
  <app-id>` produces an invite that launches a Discord Activity in a voice
  channel.
- **`discli emoji`** — `list`, `upload`, `rename`, `delete`. Images over 256 KB
  are rejected before upload rather than failing at the API.
- **`discli automod`** — `list`, `create`, `edit`, `enable`, `disable`,
  `delete`. Trigger and action options are validated against each other rather
  than silently ignored.
- **`discli schedule`** — `add`, `list`, `remove`, `run-now`, `run`. Runs discli
  commands daily at a wall-clock time (with timezone) or on an interval, built
  on `discord.ext.tasks`. Actions are discli command lines, never shell
  commands, and are validated against the command tree when added.
- **`discli message search-server`** — searches a whole server through Discord's
  native index (by author, mentions, attachment type, pinned state, with
  relevance ranking), rather than scanning one channel client-side.
- **`discli server export` / `diff` / `apply`** — a server's roles, categories,
  channels, and role permission overwrites as a file. `apply` is additive by
  default; `--prune` deletes what the spec omits and confirms first.
- **`discli server audit-log`** — Discord's own log of who did what. Distinct
  from `discli audit`, which records what this CLI did locally.
- **`discli server edit`** — name, description, icon, banner, verification
  level, system channel.
- **`discli server onboarding show` / `edit`**.
- **`discli doctor --server <name>`** — reads the bot's real permission
  bitfield and flags permissions Discord split out of broader ones during 2026
  (`PIN_MESSAGES`, `BYPASS_SLOWMODE`, `CREATE_GUILD_EXPRESSIONS`,
  `CREATE_EVENTS`). A bot invited before a split keeps the old bit and silently
  loses the new capability. `doctor` stays entirely offline without `--server`.
- `discli message pin`, `unpin`, `pins`.
- `discli member nick`, `discli voice move`, `discli webhook send`.
- **Components v2 for dashboards**, opt-in per page via `"layout": "v2"` with
  container, text, section, separator, gallery, and button blocks. Pages
  without it render exactly as before.
- **Channel visibility disclosure.** From 2026-11-16 Discord omits channels a
  bot cannot view from the API entirely. `channel list` and `server info` note
  this on stderr (stdout stays a clean `--json` payload); `serve`'s
  `channel_list` reports `visible_only: true` in-band.

### Fixed

- **`role list --with-member-counts` no longer needs a privileged intent.** It
  paged the entire member list and tallied client-side; it now uses Discord's
  role member count endpoint — one request, no privileged intent.
- **`UnicodeEncodeError` on Windows.** Emoji are ordinary in Discord channel
  names, and Windows consoles and redirected pipes default to a legacy code
  page, so `channel list` crashed outright. Output is now UTF-8.
- **Resolving a server by name returned a partial guild** with no roles and no
  owner, so anything reading permissions off it computed zero. This made
  `doctor --server <name>` report no permissions at all, and made
  `--triggered-by` deny even the server owner.
- **`server export` dropped every channel's category**, which would have made
  `apply` recreate them all at the top level.
- **A failing stream flush in `serve` silently stopped updating a message** for
  the rest of the process. Transient errors now retry with backoff and anything
  else is reported as a JSONL error event.
- **Destructive commands asked for confirmation before checking permissions**,
  prompting for actions the profile forbade.

### Changed

- `tzdata` is now a dependency on Windows, which ships no IANA timezone
  database — `schedule --tz` would otherwise fail there.
- `discli doctor` gained a `PERMISSIONS` section, reported as skipped unless
  `--server` is passed.

[0.11.0]: https://github.com/DevRohit06/discli/releases/tag/v0.11.0
