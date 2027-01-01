import json
from typing import Any

import click
import discord


def format_output(data: Any, use_json: bool = False) -> str:
    if use_json:
        return json.dumps(data, indent=2, default=str)
    return str(data)


# From 2026-11-16 Discord drops channels a bot cannot view from the listing and the Gateway, and it
# reports no count. discli can only say that the listing is scoped.
CHANNEL_VISIBILITY_NOTE = (
    "channel listings only include channels this bot can view. From 2026-11-16 "
    "Discord omits channels without the View Channel permission from the API, so "
    "a short list may mean missing permissions rather than an empty server."
)


def warn_channel_visibility() -> None:
    """Disclose that a channel listing is scoped to the bot's visibility.

    Written to stderr so ``--json`` stdout stays a clean, unchanged payload --
    callers piping stdout into a JSON parser are unaffected.
    """
    click.echo(f"note: {CHANNEL_VISIBILITY_NOTE}", err=True)


def output(ctx: click.Context, data: Any, plain_text: str | None = None) -> None:
    """Print output respecting --json flag."""
    use_json = ctx.obj.get("use_json", False)
    if use_json:
        click.echo(format_output(data, use_json=True))
    else:
        click.echo(plain_text if plain_text is not None else format_output(data))


async def fetch_guilds(client) -> list[discord.Guild]:
    """Return cached guilds when available, otherwise fetch them over HTTP."""
    cached = list(getattr(client, "guilds", ()))
    if cached:
        return cached
    return [guild async for guild in client.fetch_guilds(limit=None)]


def _unique_match(matches: list[Any], kind: str, identifier: str):
    if not matches:
        raise click.ClickException(f"{kind} not found: {identifier}")
    if len(matches) > 1:
        ids = ", ".join(str(item.id) for item in matches)
        raise click.ClickException(
            f"Multiple {kind.lower()}s match '{identifier}' (IDs: {ids}). Use an ID."
        )
    return matches[0]


async def _ensure_full_guild(client, guild):
    """Guarantee a guild carries its roles, re-fetching it by ID if not.

    ``GET /users/@me/guilds`` -- what fetch_guilds() calls, and the only way to
    find a guild by name -- returns *partial* guild objects: no roles, no
    owner_id. Anything that then reads ``Member.guild_permissions`` or
    ``guild.get_role()`` off one silently computes zero rather than failing,
    so the caller gets a confident wrong answer.

    Costs one extra request, and only on the name path: guilds resolved by ID
    or served from the Gateway cache already have their roles.
    """
    if getattr(guild, "roles", None):
        return guild
    fetch_guild = getattr(client, "fetch_guild", None)
    if fetch_guild is None:
        return guild
    return await fetch_guild(guild.id)


async def resolve_guild(client, identifier: str) -> discord.Guild:
    """Resolve a guild by ID or name, preferring Gateway cache state."""
    try:
        guild_id = int(identifier)
    except ValueError:
        pass
    else:
        get_guild = getattr(client, "get_guild", None)
        cached = get_guild(guild_id) if get_guild else None
        if cached is not None:
            return cached
        return await client.fetch_guild(guild_id)

    cached_matches = [
        guild
        for guild in getattr(client, "guilds", ())
        if guild.name.casefold() == identifier.casefold()
    ]
    if cached_matches:
        return await _ensure_full_guild(
            client, _unique_match(cached_matches, "Server", identifier)
        )

    matches = [
        guild
        async for guild in client.fetch_guilds(limit=None)
        if guild.name.casefold() == identifier.casefold()
    ]
    return await _ensure_full_guild(client, _unique_match(matches, "Server", identifier))


async def resolve_channel(client, identifier: str):
    """Resolve a guild channel by ID/name or a thread by ID, cache first."""
    normalized = identifier.removeprefix("#")
    try:
        channel_id = int(normalized)
    except ValueError:
        pass
    else:
        get_channel = getattr(client, "get_channel", None)
        cached = get_channel(channel_id) if get_channel else None
        if cached is not None:
            return cached
        return await client.fetch_channel(channel_id)

    cached_matches = []
    for guild in getattr(client, "guilds", ()):
        cached_matches.extend(
            channel
            for channel in getattr(guild, "channels", ())
            if channel.name.casefold() == normalized.casefold()
        )
    if cached_matches:
        return _unique_match(cached_matches, "Channel", identifier)

    matches = []
    for guild in await fetch_guilds(client):
        channels = await guild.fetch_channels()
        matches.extend(ch for ch in channels if ch.name.casefold() == normalized.casefold())
    return _unique_match(matches, "Channel", identifier)


async def resolve_thread(client, identifier: str) -> discord.Thread:
    """Resolve an active thread by ID or name, preferring cached threads."""
    try:
        thread_id = int(identifier)
    except ValueError:
        pass
    else:
        get_channel = getattr(client, "get_channel", None)
        cached = get_channel(thread_id) if get_channel else None
        if cached is not None:
            if isinstance(cached, discord.Thread):
                return cached
            raise click.ClickException(f"Channel is not a thread: {identifier}")
        channel = await client.fetch_channel(thread_id)
        if isinstance(channel, discord.Thread):
            return channel
        raise click.ClickException(f"Channel is not a thread: {identifier}")

    cached_matches = []
    for guild in getattr(client, "guilds", ()):
        cached_matches.extend(
            thread
            for thread in getattr(guild, "threads", ())
            if thread.name.casefold() == identifier.casefold()
        )
    if cached_matches:
        return _unique_match(cached_matches, "Thread", identifier)

    matches = []
    for guild in await fetch_guilds(client):
        threads = await guild.active_threads()
        matches.extend(thread for thread in threads if thread.name.casefold() == identifier.casefold())
    return _unique_match(matches, "Thread", identifier)


async def resolve_member(guild: discord.Guild, identifier: str) -> discord.Member:
    """Resolve a guild member, preferring cached state and direct ID lookup."""
    try:
        member_id = int(identifier)
    except ValueError:
        pass
    else:
        get_member = getattr(guild, "get_member", None)
        cached = get_member(member_id) if get_member else None
        if cached is not None:
            return cached
        return await guild.fetch_member(member_id)

    normalized = identifier.removeprefix("@").casefold()
    cached_matches = [
        member
        for member in getattr(guild, "members", ())
        if member.name.casefold() == normalized or str(member).casefold() == normalized
    ]
    if cached_matches:
        return _unique_match(cached_matches, "Member", identifier)

    try:
        members = [member async for member in guild.fetch_members(limit=None)]
    except discord.Forbidden:
        raise click.ClickException(
            "Member name lookup requires Discord's Server Members privileged intent. "
            "Use the numeric member ID or enable that intent for this application."
        )
    matches = [
        member
        for member in members
        if member.name.casefold() == normalized or str(member).casefold() == normalized
    ]
    return _unique_match(matches, "Member", identifier)


async def resolve_user(client, identifier: str):
    """Resolve a user by ID or shared guild membership, preferring cache state."""
    try:
        user_id = int(identifier)
    except ValueError:
        pass
    else:
        get_user = getattr(client, "get_user", None)
        cached = get_user(user_id) if get_user else None
        if cached is not None:
            return cached
        return await client.fetch_user(user_id)

    normalized = identifier.removeprefix("@").casefold()
    cached_matches: dict[int, discord.Member] = {}
    for guild in getattr(client, "guilds", ()):
        for member in getattr(guild, "members", ()):
            if member.name.casefold() == normalized or str(member).casefold() == normalized:
                cached_matches[member.id] = member
    if cached_matches:
        return _unique_match(list(cached_matches.values()), "User", identifier)

    matches: dict[int, discord.Member] = {}
    members_forbidden = False
    for guild in await fetch_guilds(client):
        try:
            async for member in guild.fetch_members(limit=None):
                if member.name.casefold() == normalized or str(member).casefold() == normalized:
                    matches[member.id] = member
        except discord.Forbidden:
            members_forbidden = True

    if not matches and members_forbidden:
        raise click.ClickException(
            "User name lookup requires Discord's Server Members privileged intent. "
            "Use the numeric user ID or enable that intent for this application."
        )
    return _unique_match(list(matches.values()), "User", identifier)


async def resolve_role(guild: discord.Guild, identifier: str) -> discord.Role:
    """Resolve a guild role by ID or name, preferring cached roles."""
    role_id = None
    try:
        role_id = int(identifier)
    except ValueError:
        cached_matches = [
            role
            for role in getattr(guild, "roles", ())
            if role.name.casefold() == identifier.casefold()
        ]
    else:
        get_role = getattr(guild, "get_role", None)
        cached = get_role(role_id) if get_role else None
        if cached is not None:
            return cached
        cached_matches = []

    if cached_matches:
        return _unique_match(cached_matches, "Role", identifier)

    roles = await guild.fetch_roles()
    if role_id is not None:
        matches = [role for role in roles if role.id == role_id]
    else:
        matches = [role for role in roles if role.name.casefold() == identifier.casefold()]
    return _unique_match(matches, "Role", identifier)


def serialize_mentions(message) -> list[dict]:
    """Users mentioned in a message, so consumers can turn names into IDs."""
    return [{"id": str(u.id), "name": str(u)} for u in message.mentions]


async def fetch_raw_channel(client, channel_id: int) -> dict:
    """Return a channel's raw API payload.

    Resolved channel objects on a one-shot REST session do not reliably carry
    guild_id (and discord.py objects expose it inconsistently), but the raw
    payload from GET /channels/{id} always does.
    """
    return await client.http.get_channel(channel_id)


async def fetch_raw_message(client, channel_id: int, message_id: int) -> dict:
    """Return a message's raw API payload (attachments, embeds, guild-less fields)."""
    return await client.http.get_message(channel_id, message_id)


# Message flag HAS_SNAPSHOT (1 << 14): the message is a forward.
HAS_SNAPSHOT_FLAG = 1 << 14

# Without Message Content, a forward's copy is empty too, so an empty copy does not prove the original was.
MESSAGE_CONTENT_HINT = (
    "Discord returned an empty copy. Forwarded copies follow the Message Content "
    "intent: enable it for this bot in the Developer Portal (Bot > Privileged Gateway "
    "Intents) and in the code, unless the bot sent the original itself."
)


def snapshot_from_raw(raw: dict) -> dict | None:
    """Summarise the forwarded copy of a message from its raw payload.

    Discord leaves a forward's top-level `content`, `attachments`, and `embeds`
    empty. The copy lives in `message_snapshots[0].message`, which is also where
    `forward_only` selections show up. Returns None for ordinary messages.
    """
    snapshots = raw.get("message_snapshots") or []
    if not snapshots:
        return None
    copied = snapshots[0].get("message", {})
    return {
        "content": copied.get("content", ""),
        "attachments": [
            {"id": str(a["id"]), "filename": a.get("filename"), "url": a.get("url")}
            for a in copied.get("attachments", [])
        ],
        "embeds": [{"title": e.get("title"), "description": e.get("description")} for e in copied.get("embeds", [])],
    }


async def fetch_forwarded_copy(client, channel_id: int, message) -> dict | None:
    """Return the forwarded copy of a discord.py message, or None if it is not a forward.

    discord.py parses the copy into ``message_snapshots``, so this normally costs no
    request. The raw payload is only read when that list is missing or empty.
    """
    if not (message.flags.value & HAS_SNAPSHOT_FLAG):
        return None
    snapshots = getattr(message, "message_snapshots", None)
    if snapshots:
        copied = snapshots[0]
        return {
            "content": copied.content,
            "attachments": [{"id": str(a.id), "filename": a.filename, "url": a.url} for a in copied.attachments],
            "embeds": [{"title": e.title, "description": e.description} for e in copied.embeds],
        }
    return snapshot_from_raw(await fetch_raw_message(client, channel_id, message.id))


def searchable_forward_text(snapshot: dict | None) -> str:
    """Text of a forwarded copy, for content searches (empty when there is no forward)."""
    if not snapshot:
        return ""
    parts = [snapshot["content"]]
    parts += [" ".join(filter(None, [e.get("title"), e.get("description")])) for e in snapshot["embeds"]]
    parts += [a.get("filename") or "" for a in snapshot["attachments"]]
    return " ".join(p for p in parts if p)

