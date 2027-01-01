import click
import discord

from discli.client import run_rest
from discli.utils import (
    fetch_guilds,
    output,
    resolve_channel,
    resolve_guild,
    resolve_member,
    resolve_role,
    warn_channel_visibility,
)


@click.group("channel")
def channel_group():
    """List, create, clone, delete, and inspect channels."""


@channel_group.command("list")
@click.option("--server", default=None, help="Server name or ID.")
@click.pass_context
def channel_list(ctx, server):
    """List channels in a server."""

    def action(client):
        async def _action(client):
            if server:
                guilds = [await resolve_guild(client, server)]
            else:
                guilds = await fetch_guilds(client)
            channels = []
            for g in guilds:
                for ch in await g.fetch_channels():
                    if isinstance(ch, (discord.TextChannel, discord.VoiceChannel, discord.ForumChannel)):
                        channels.append({
                            "id": str(ch.id),
                            "name": ch.name,
                            "type": str(ch.type),
                            "server": g.name,
                        })
            plain_lines = [f"#{c['name']} ({c['type']}) — {c['server']} (ID: {c['id']})" for c in channels]
            output(ctx, channels, plain_text="\n".join(plain_lines) if plain_lines else "No channels found.")
            warn_channel_visibility()
        return _action(client)

    run_rest(ctx, action)


@channel_group.command("create")
@click.argument("server")
@click.argument("name")
@click.option("--type", "channel_type", type=click.Choice(["text", "voice", "category", "forum"]), default="text")
@click.option("--topic", default=None, help="Channel topic (for text/forum).")
@click.pass_context
def channel_create(ctx, server, name, channel_type, topic):
    """Create a channel in a server."""

    def action(client):
        async def _action(client):
            guild = await resolve_guild(client, server)
            if channel_type == "text":
                ch = await guild.create_text_channel(name, topic=topic)
            elif channel_type == "voice":
                ch = await guild.create_voice_channel(name)
            elif channel_type == "forum":
                ch = await guild.create_forum(name, topic=topic)
            else:
                ch = await guild.create_category(name)
            data = {"id": str(ch.id), "name": ch.name, "type": str(ch.type)}
            output(ctx, data, plain_text=f"Created #{ch.name} (ID: {ch.id})")
        return _action(client)

    run_rest(ctx, action)


@channel_group.command("delete")
@click.argument("channel")
@click.pass_context
def channel_delete(ctx, channel):
    """Delete a channel."""
    from discli.security import confirm_destructive, audit_log
    confirm_destructive("channel delete", channel)

    def action(client):
        async def _action(client):
            ch = await resolve_channel(client, channel)
            name = ch.name
            await ch.delete()
            audit_log("channel delete", {"channel": name})
            output(ctx, {"id": str(ch.id), "deleted": True}, plain_text=f"Deleted #{name}")
        return _action(client)

    run_rest(ctx, action)


@channel_group.command("info")
@click.argument("channel")
@click.pass_context
def channel_info(ctx, channel):
    """Show channel details."""

    def action(client):
        async def _action(client):
            ch = await resolve_channel(client, channel)
            guild = await client.fetch_guild(ch.guild.id)
            data = {
                "id": str(ch.id),
                "name": ch.name,
                "type": str(ch.type),
                "server": guild.name,
                "topic": getattr(ch, "topic", None),
                "created_at": ch.created_at.isoformat(),
            }
            plain_lines = [f"{k}: {v}" for k, v in data.items() if v is not None]
            output(ctx, data, plain_text="\n".join(plain_lines))
        return _action(client)

    run_rest(ctx, action)


@channel_group.command("edit")
@click.argument("channel")
@click.option("--name", default=None, help="New channel name.")
@click.option("--topic", default=None, help="New channel topic.")
@click.option("--slowmode", default=None, type=int, help="Slowmode delay in seconds (0 to disable).")
@click.option("--nsfw/--no-nsfw", default=None, help="Set NSFW flag.")
@click.pass_context
def channel_edit(ctx, channel, name, topic, slowmode, nsfw):
    """Edit a channel's settings."""

    def action(client):
        async def _action(client):
            ch = await resolve_channel(client, channel)
            kwargs = {}
            if name is not None:
                kwargs["name"] = name
            if topic is not None:
                kwargs["topic"] = topic
            if slowmode is not None:
                kwargs["slowmode_delay"] = slowmode
            if nsfw is not None:
                kwargs["nsfw"] = nsfw
            if not kwargs:
                raise click.ClickException("No changes specified.")
            await ch.edit(**kwargs)
            data = {"id": str(ch.id), "name": ch.name, "updated": list(kwargs.keys())}
            output(ctx, data, plain_text=f"Updated #{ch.name}: {', '.join(kwargs.keys())}")
        return _action(client)

    run_rest(ctx, action)


@channel_group.command("move")
@click.argument("channel")
@click.argument("category")
@click.option(
    "--sync-permissions",
    is_flag=True,
    default=False,
    help="Sync the channel's permission overwrites with the destination category.",
)
@click.option("--reason", default=None, help="Audit log reason.")
@click.pass_context
def channel_move(ctx, channel, category, sync_permissions, reason):
    """Move a channel into a category, or out of one with CATEGORY `none`.

    Needs Manage Channels on both the channel and the destination category.
    """
    if sync_permissions and category.removeprefix("#").casefold() in ("none", "-", "null"):
        raise click.ClickException("--sync-permissions needs a destination category, not `none`.")

    def action(client):
        async def _action(client):
            ch = await resolve_channel(client, channel)
            if isinstance(ch, (discord.Thread, discord.CategoryChannel)) or not isinstance(
                ch, discord.abc.GuildChannel
            ):
                raise click.ClickException(
                    f"{getattr(ch, 'name', ch)} cannot be moved between categories."
                )
            guild = ch.guild

            normalized = category.removeprefix("#").casefold()
            if normalized in ("none", "-", "null"):
                target = None
            else:
                matches = [
                    c
                    for c in await guild.fetch_channels()
                    if isinstance(c, discord.CategoryChannel)
                    and (str(c.id) == category or c.name.casefold() == normalized)
                ]
                if not matches:
                    server_name = guild.name
                    if not server_name:
                        # An unavailable guild stub has name ""; re-fetch so errors name the server.
                        server_name = (await client.fetch_guild(guild.id)).name
                    raise click.ClickException(f"Category not found in {server_name}: {category}")
                if len(matches) > 1:
                    ids = ", ".join(str(c.id) for c in matches)
                    raise click.ClickException(
                        f"Multiple categories match '{category}' (IDs: {ids}). Use a category ID."
                    )
                target = matches[0]

            previous_category_id = getattr(ch, "category_id", None)
            kwargs = {"category": target}
            if sync_permissions and target is not None:
                # discord.py's sync_permissions reads the guild cache, which REST never fills (a silent no-op).
                # Copy the fetched category's overwrites into the payload instead.
                kwargs["permission_overwrites"] = [
                    o._asdict() for o in getattr(target, "_overwrites", [])
                ]
            if reason:
                kwargs["reason"] = reason
            await ch.edit(**kwargs)

            destination = target.name if target is not None else None
            # Report the resolved category: a REST channel keeps its old parent after an edit.
            data = {
                "id": str(ch.id),
                "name": ch.name,
                "category": destination,
                "category_id": str(target.id) if target is not None else None,
                "previous_category_id": str(previous_category_id) if previous_category_id else None,
                "sync_permissions": sync_permissions,
            }
            if destination:
                plain = f"Moved #{ch.name} to category '{destination}'"
            else:
                plain = f"Removed #{ch.name} from its category"
            if sync_permissions:
                plain += " (permissions synced)"
            output(ctx, data, plain_text=plain)
        return _action(client)

    run_rest(ctx, action)


@channel_group.command("set-user-limit")
@click.argument("channel")
@click.argument("limit", type=int)
@click.option("--reason", default=None, help="Audit log reason.")
@click.pass_context
def channel_set_user_limit(ctx, channel, limit, reason):
    """Set how many users can be in a voice channel (0 = no limit).

    Discord allows 1-99 for voice channels and up to 10000 for stage channels.
    """
    def action(client):
        async def _action(client):
            ch = await resolve_channel(client, channel)
            if isinstance(ch, discord.StageChannel):
                max_limit = 10000
            elif isinstance(ch, discord.VoiceChannel):
                max_limit = 99
            else:
                raise click.ClickException(
                    f"#{getattr(ch, 'name', ch)} is not a voice or stage channel."
                )
            if not 0 <= limit <= max_limit:
                raise click.ClickException(
                    f"User limit must be between 0 and {max_limit} for a {ch.type.name} channel."
                )
            kwargs = {"user_limit": limit}
            if reason:
                kwargs["reason"] = reason
            await ch.edit(**kwargs)
            data = {"id": str(ch.id), "name": ch.name, "user_limit": limit}
            if limit == 0:
                plain = f"Cleared the user limit on #{ch.name}"
            else:
                plain = f"Set the user limit on #{ch.name} to {limit}"
            output(ctx, data, plain_text=plain)
        return _action(client)

    run_rest(ctx, action)


@channel_group.command("forum-post")
@click.argument("channel")
@click.argument("title")
@click.argument("content")
@click.option("--file", "files", multiple=True, type=click.Path(exists=True), help="File to attach.")
@click.pass_context
def channel_forum_post(ctx, channel, title, content, files):
    """Create a post in a forum channel."""
    def action(client):
        async def _action(client):
            ch = await resolve_channel(client, channel)
            if not isinstance(ch, discord.ForumChannel):
                raise click.ClickException(f"#{ch.name} is not a forum channel")
            attachments = [discord.File(f) for f in files]
            kwargs = {"content": content}
            if attachments:
                kwargs["files"] = attachments
            thread, msg = await ch.create_thread(name=title, **kwargs)
            data = {
                "thread_id": str(thread.id),
                "thread_name": thread.name,
                "message_id": str(msg.id),
                "channel": ch.name,
            }
            output(ctx, data, plain_text=f"Created forum post '{title}' in #{ch.name}")
        return _action(client)
    run_rest(ctx, action)


@channel_group.command("set-permissions")
@click.argument("channel")
@click.argument("target")
@click.option("--allow", default=None, help="Comma-separated permissions to allow (e.g. send_messages,read_messages).")
@click.option("--deny", default=None, help="Comma-separated permissions to deny.")
@click.option("--target-type", type=click.Choice(["role", "member"]), default="role", help="Target type.")
@click.pass_context
def channel_set_permissions(ctx, channel, target, allow, deny, target_type):
    """Set permission overwrites for a role or member on a channel."""
    def action(client):
        async def _action(client):
            ch = await resolve_channel(client, channel)
            guild = ch.guild
            if target_type == "role":
                obj = await resolve_role(guild, target)
            else:
                obj = await resolve_member(guild, target)
            overwrite = ch.overwrites_for(obj)
            # view_channel is an alias of read_messages; iterating discord.Permissions() skips it.
            valid_perms = {
                p for p in dir(discord.PermissionOverwrite)
                if isinstance(getattr(discord.PermissionOverwrite, p), property)
            }
            if allow:
                for perm in allow.split(","):
                    p = perm.strip()
                    if p not in valid_perms:
                        raise click.ClickException(f"Invalid permission: {p}. Valid: {', '.join(sorted(valid_perms))}")
                    setattr(overwrite, p, True)
            if deny:
                for perm in deny.split(","):
                    p = perm.strip()
                    if p not in valid_perms:
                        raise click.ClickException(f"Invalid permission: {p}. Valid: {', '.join(sorted(valid_perms))}")
                    setattr(overwrite, p, False)
            await ch.set_permissions(obj, overwrite=overwrite)
            data = {"channel": ch.name, "target": str(obj), "allow": allow, "deny": deny}
            output(ctx, data, plain_text=f"Updated permissions for {obj} on #{ch.name}")
        return _action(client)
    run_rest(ctx, action)


@channel_group.command("clone")
@click.argument("channel")
@click.option("--name", default=None, help="Name for the copy (defaults to the original name).")
@click.option("--category", default=None, help="Category for the copy (defaults to the original's category).")
@click.option("--reason", default=None, help="Audit log reason.")
@click.pass_context
def channel_clone(ctx, channel, name, category, reason):
    """Clone a channel with its settings and permission overwrites.

    Copies the topic, NSFW flag, slowmode, bitrate, user limit, and overwrites.
    Needs Manage Channels.
    """
    from discli.security import audit_log
    from discli.utils import fetch_raw_channel

    def action(client):
        async def _action(client):
            source = await resolve_channel(client, channel)
            if isinstance(source, discord.CategoryChannel):
                raise click.ClickException("Cloning a category is not supported; clone its channels instead.")
            target_parent = None
            target_category = None
            if category is not None:
                target_category = await resolve_channel(client, category)
                if not isinstance(target_category, discord.CategoryChannel):
                    raise click.ClickException(f"Not a category: {category}")
                target_parent = str(target_category.id)

            # clone() needs the guild cache a REST session lacks, so build the copy from the raw payload.
            raw = await fetch_raw_channel(client, source.id)
            payload = {
                "name": name or raw.get("name"),
                "parent_id": target_parent or raw.get("parent_id"),
                "permission_overwrites": raw.get("permission_overwrites", []),
            }
            if target_category is not None:
                # Overwrites from the source's category could expose a public channel inside a private one,
                # so the copy takes the target category's permissions (as `channel move --sync-permissions` does).
                category_raw = await fetch_raw_channel(client, target_category.id)
                payload["permission_overwrites"] = category_raw.get("permission_overwrites", [])
            for key in ("topic", "nsfw", "rate_limit_per_user", "bitrate", "user_limit"):
                if raw.get(key) is not None:
                    payload[key] = raw[key]
            data = await client.http.create_channel(
                int(raw["guild_id"]), raw["type"], reason=reason, **payload
            )
            new_id = str(data["id"])
            audit_log("channel clone", {"from": str(source.id), "to": new_id})
            result = {"id": new_id, "name": data.get("name"), "cloned_from": str(source.id)}
            output(ctx, result, plain_text=f"Cloned {raw.get('name')} as {data.get('name')} (ID: {new_id})")
        return _action(client)

    run_rest(ctx, action)
