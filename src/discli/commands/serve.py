"""discli serve — persistent bidirectional Discord bot process.

Events go out on stdout as JSONL.
Commands come in on stdin as JSONL.
"""

import asyncio
import json
import sys
import time
import uuid

import click
import discord

from discli.errors import friendly_message
from discli.utils import serialize_mentions
from discord.ext import tasks
try:
    from discord import app_commands
    if not hasattr(app_commands, "CommandTree"):
        # py-cord has a different app_commands namespace without CommandTree; treat it as unavailable.
        app_commands = None  # type: ignore[assignment]
except ImportError:
    app_commands = None

def make_stream_flush_loop(stream_id, streams, flush, emit, *, interval=None):
    """Build the periodic flush loop for one stream.

    Lives at module level, and takes its collaborators as arguments, purely so
    it can be tested. The behaviour it encodes is failure handling -- what
    happens when a flush raises -- which is exactly the thing that cannot be
    verified by reading.

    This replaced a bare ``while True: await asyncio.sleep(...)`` task that
    caught only CancelledError. Any other exception killed flushing for that
    stream for the life of the process, silently: the task's exception was
    never retrieved, so a caller just saw a message stop updating. tasks.Loop
    retries transient network errors with exponential backoff and routes
    everything else to the error handler below, where it becomes a JSONL event
    the driving agent can see.
    """
    interval = STREAM_EDIT_INTERVAL if interval is None else interval

    async def _flush() -> None:
        stream = streams.get(stream_id)
        if not stream or stream.get("done"):
            loop.stop()
            return
        await flush(stream_id)

    loop = tasks.Loop(
        _flush,
        seconds=interval,
        hours=0,
        minutes=0,
        time=discord.utils.MISSING,
        count=None,
        reconnect=True,
        name=f"discli-stream-flush-{stream_id}",
    )

    @loop.before_loop
    async def _wait_first_interval() -> None:
        # tasks.Loop runs its body before the first sleep. Sleep here first, so a stream that
        # ends inside the first interval never issues a spurious edit.
        await asyncio.sleep(interval)

    @loop.error
    async def _on_flush_error(exc: BaseException) -> None:
        emit({
            "type": "error",
            "error": f"stream flush failed: {exc!r}",
            "stream_id": stream_id,
        })

    return loop


def serialize_channels(guilds):
    """Build the ``channel_list`` payload for a set of guilds.

    Only channels this bot can view are ever returned; from 2026-11-16 Discord
    withholds the rest at the API level. ``visible_only`` says so in-band
    because the JSONL protocol has no stderr equivalent for a note.
    """
    channels = []
    for guild in guilds:
        if not guild:
            continue
        for ch in guild.channels:
            if isinstance(ch, (discord.TextChannel, discord.VoiceChannel, discord.ForumChannel)):
                channels.append({
                    "id": str(ch.id),
                    "name": ch.name,
                    "type": "forum"
                    if isinstance(ch, discord.ForumChannel)
                    else "text"
                    if isinstance(ch, discord.TextChannel)
                    else "voice",
                    "server": guild.name,
                    "server_id": str(guild.id),
                })
    return {"ok": True, "channels": channels, "visible_only": True}


DISCORD_MSG_LIMIT = 2000
STREAM_EDIT_INTERVAL = 1.5
CODE_BLOCK_FILE_THRESHOLD = 800


# Maps each stdin action to its CLI command for the profile check.
# New actions must be added here, or restricted profiles refuse them.
SERVE_ACTION_COMMANDS = {
    "send": "message send", "reply": "message reply", "edit": "message edit",
    "delete": "message delete", "message_list": "message list", "message_get": "message get",
    "message_search": "message search", "message_pin": "message pin",
    "message_unpin": "message unpin", "message_bulk_delete": "message bulk-delete",
    "interaction_followup": "interact", "interaction_respond": "interact",
    "interaction_edit": "interact", "modal_send": "interact modal",
    "typing_start": "typing", "typing_stop": "typing", "presence": "bot identity set",
    "reaction_add": "reaction add", "reaction_remove": "reaction remove",
    "reaction_users": "reaction users",
    "thread_create": "thread create", "thread_send": "thread send", "thread_list": "thread list",
    "thread_archive": "thread archive", "thread_rename": "thread rename",
    "thread_add_member": "thread add-member", "thread_remove_member": "thread remove-member",
    "poll_send": "poll create", "poll_results": "poll results", "poll_end": "poll end",
    "channel_list": "channel list", "channel_create": "channel create",
    "channel_info": "channel info", "channel_edit": "channel edit",
    "channel_set_permissions": "channel set-permissions", "forum_post": "channel forum-post",
    "dm_send": "dm send", "member_list": "member list", "member_info": "member info",
    "member_timeout": "member timeout", "role_list": "role list", "role_assign": "role assign",
    "role_remove": "role remove", "role_edit": "role edit", "webhook_list": "webhook list",
    "webhook_create": "webhook create", "webhook_delete": "webhook delete",
    "event_list": "event list", "event_create": "event create",
    "server_list": "server list", "server_info": "server info",
    "voice_connect": "voice join", "voice_disconnect": "voice leave", "voice_move": "voice move",
    "voice_speak": "voice speak", "voice_play": "voice play", "voice_stop": "voice stop",
    "voice_pause": "voice pause", "voice_resume": "voice resume",
    "voice_listen_start": "voice listen", "voice_listen_stop": "voice listen",
    "voice_status": "voice status", "voice_where": "voice where", "voice_members": "voice members",
    "voice_set_config": "voice",
    "workflow_start": "interact workflow start", "workflow_cancel": "interact workflow",
    "dashboard_create": "interact dashboard create", "dashboard_update": "interact dashboard create",
    "dashboard_delete": "interact dashboard delete",
    # Streamed replies create and then edit a message.
    "stream_start": "message send", "stream_chunk": "message edit", "stream_end": "message edit",
}


@click.command("serve")
@click.option("--server", default=None, help="Filter events by server name or ID.")
@click.option("--channel", default=None, help="Filter events by channel name or ID.")
@click.option("--events", default=None, help="Comma-separated event types: messages,reactions,members,edits,deletes,voice")
@click.option("--include-self/--no-include-self", default=True, help="Include bot's own messages in events (default: include).")
@click.option("--slash-commands", "slash_commands_file", default=None, type=click.Path(exists=True),
              help="JSON file defining slash commands to register.")
@click.option("--status", default="online", type=click.Choice(["online", "idle", "dnd", "invisible"]),
              help="Bot status on connect.")
@click.option("--activity", default=None, help="Activity type: playing, watching, listening, competing.")
@click.option("--activity-text", default=None, help="Activity text.")
@click.pass_context
def serve_cmd(ctx, server, channel, events, include_self, slash_commands_file,
              status, activity, activity_text):
    """Start a persistent bot process with bidirectional JSONL communication."""
    from discli.client import enforce_profile
    enforce_profile(ctx)
    from discli.client import (
        build_gateway_intents,
        gateway_features_for_events,
        resolve_token,
    )
    from discli.security import (
        DESTRUCTIVE_COMMANDS,
        invocation_allowed,
        privileged_grants,
        profile_is_full,
    )

    profile = ctx.obj.get("profile")
    if not invocation_allowed("serve", profile):
        raise click.ClickException("Command 'serve' is denied by your permission profile.")

    def _refusal(action: str) -> str | None:
        """Why a stdin action may not run, or None.

        serve used to dispatch every action without checking the profile or the
        destructive-command rules, so `chat` could delete messages through it
        even though it denied `message delete` and `channel create`.
        """
        path = SERVE_ACTION_COMMANDS.get(action)
        if path is None:
            # Unknown mapping: allowed only when nothing is restricted.
            return None if profile_is_full(ctx) else f"Action '{action}' is not allowed by this permission profile."
        if not invocation_allowed(path, profile):
            return f"Action '{action}' ({path}) is denied by the permission profile."
        if path in DESTRUCTIVE_COMMANDS and not ctx.obj.get("yes"):
            return f"Action '{action}' ({path}) is destructive; start the bot with `discli --yes serve` to allow it."
        return None

    token = resolve_token(ctx.obj.get("token"), {})
    event_filter = set(events.split(",")) if events else None

    slash_defs = []
    if slash_commands_file:
        with open(slash_commands_file) as f:
            slash_defs = json.load(f)

    # Load libopus for voice receive. Without it packets arrive but decoding fails silently.
    try:
        if not discord.opus.is_loaded():
            discord.opus._load_default()
        print(f"[voice] opus loaded={discord.opus.is_loaded()}", flush=True)
    except Exception as exc:
        print(f"[voice] opus load failed: {exc!r} — voice receive will not work",
              flush=True)

    gateway_features = gateway_features_for_events(event_filter)
    gateway_features.add("voice")  # Serve accepts voice actions dynamically.
    intents = build_gateway_intents(gateway_features)
    client = discord.Client(intents=intents)
    tree = app_commands.CommandTree(client) if app_commands is not None else None

    typing_tasks: dict[str, asyncio.Task] = {}  # channel_id -> task
    streams: dict[str, dict] = {}  # stream_id -> stream state
    interactions: dict[str, discord.Interaction] = {}  # token -> interaction

    # Voice engine (lazy init)
    voice_engine = None

    def _get_voice_engine():
        nonlocal voice_engine
        if voice_engine is None:
            from discli.voice_engine import VoiceEngine
            from discli.config import load_config
            config = load_config()
            voice_engine = VoiceEngine(config=config.get("voice", {}))
            voice_engine.set_event_handler(emit)
        return voice_engine

    # Interactive engine (lazy init)
    interact_engine = None

    def _get_interact_engine():
        nonlocal interact_engine
        if interact_engine is None:
            from discli.interact_engine import InteractEngine
            interact_engine = InteractEngine()
            interact_engine.set_event_handler(emit)
        return interact_engine


    def emit(data: dict) -> None:
        """Write JSONL to stdout."""
        try:
            sys.stdout.write(json.dumps(data, default=str) + "\n")
            sys.stdout.flush()
        except BrokenPipeError:
            raise SystemExit(0)

    def should_emit(guild, ch) -> bool:
        if server:
            try:
                if str(guild.id) != server and guild.name.lower() != server.lower():
                    return False
            except Exception:
                return False
        if channel:
            ch_name = channel.lstrip("#")
            try:
                if str(ch.id) != ch_name and ch.name != ch_name:
                    return False
            except Exception:
                return False
        return True

    async def resolve_channel_by_id(channel_id: str):
        channel = client.get_channel(int(channel_id))
        if channel is None:
            channel = await client.fetch_channel(int(channel_id))
        return channel

    async def resolve_guild_by_id(guild_id: str):
        guild = client.get_guild(int(guild_id))
        if guild is None:
            guild = await client.fetch_guild(int(guild_id))
        return guild

    async def resolve_member_by_id(guild, member_id: str):
        member = guild.get_member(int(member_id))
        if member is None:
            member = await guild.fetch_member(int(member_id))
        return member

    async def resolve_role_by_id(guild, role_id: str):
        role = guild.get_role(int(role_id))
        if role is not None:
            return role
        roles = await guild.fetch_roles()
        return next((item for item in roles if item.id == int(role_id)), None)

    def _build_embed(embed_data: dict) -> discord.Embed:
        """Build a discord.Embed from a JSON-friendly dict."""
        kwargs = {}
        if "title" in embed_data:
            kwargs["title"] = embed_data["title"]
        if "description" in embed_data:
            kwargs["description"] = embed_data["description"]
        if "color" in embed_data:
            try:
                kwargs["color"] = discord.Color(int(str(embed_data["color"]).lstrip("#"), 16))
            except (ValueError, TypeError):
                pass
        if "url" in embed_data:
            kwargs["url"] = embed_data["url"]
        embed = discord.Embed(**kwargs)
        if "footer" in embed_data:
            footer = embed_data["footer"]
            if isinstance(footer, str):
                embed.set_footer(text=footer)
            else:
                embed.set_footer(text=footer.get("text", ""), icon_url=footer.get("icon_url"))
        if "image" in embed_data:
            embed.set_image(url=embed_data["image"])
        if "thumbnail" in embed_data:
            embed.set_thumbnail(url=embed_data["thumbnail"])
        if "author" in embed_data:
            author = embed_data["author"]
            if isinstance(author, str):
                embed.set_author(name=author)
            else:
                embed.set_author(name=author.get("name", ""), url=author.get("url"), icon_url=author.get("icon_url"))
        for field in embed_data.get("fields", []):
            embed.add_field(
                name=field.get("name", ""),
                value=field.get("value", ""),
                inline=field.get("inline", False),
            )
        return embed

    def _build_view(components: list) -> discord.ui.View:
        """Build a discord.ui.View from a JSON-friendly component list."""
        view = discord.ui.View(timeout=None)
        style_map = {
            "primary": discord.ButtonStyle.primary,
            "secondary": discord.ButtonStyle.secondary,
            "success": discord.ButtonStyle.success,
            "danger": discord.ButtonStyle.danger,
            "link": discord.ButtonStyle.link,
        }
        for row in components:
            items = row if isinstance(row, list) else [row]
            for item in items:
                if not isinstance(item, dict) or "type" not in item:
                    continue
                if item["type"] == "button":
                    btn_kwargs = {
                        "label": item.get("label", ""),
                        "style": style_map.get(item.get("style", "primary"), discord.ButtonStyle.primary),
                    }
                    if item.get("style") == "link":
                        btn_kwargs["url"] = item["url"]
                    else:
                        btn_kwargs["custom_id"] = item.get("custom_id", str(uuid.uuid4())[:8])
                    if item.get("emoji"):
                        btn_kwargs["emoji"] = item["emoji"]
                    if item.get("disabled"):
                        btn_kwargs["disabled"] = True
                    view.add_item(discord.ui.Button(**btn_kwargs))
                elif item["type"] == "select":
                    options = [
                        discord.SelectOption(
                            label=opt["label"],
                            value=opt.get("value", opt["label"]),
                            description=opt.get("description"),
                            emoji=opt.get("emoji"),
                            default=opt.get("default", False),
                        )
                        for opt in item.get("options", [])
                    ]
                    select = discord.ui.Select(
                        custom_id=item.get("custom_id", str(uuid.uuid4())[:8]),
                        placeholder=item.get("placeholder"),
                        min_values=item.get("min_values", 1),
                        max_values=item.get("max_values", 1),
                        options=options,
                    )
                    view.add_item(select)
                elif item["type"] == "user_select":
                    view.add_item(discord.ui.UserSelect(
                        custom_id=item.get("custom_id", str(uuid.uuid4())[:8]),
                        placeholder=item.get("placeholder"),
                        min_values=item.get("min_values", 1),
                        max_values=item.get("max_values", 1),
                    ))
                elif item["type"] == "role_select":
                    view.add_item(discord.ui.RoleSelect(
                        custom_id=item.get("custom_id", str(uuid.uuid4())[:8]),
                        placeholder=item.get("placeholder"),
                        min_values=item.get("min_values", 1),
                        max_values=item.get("max_values", 1),
                    ))
                elif item["type"] == "channel_select":
                    view.add_item(discord.ui.ChannelSelect(
                        custom_id=item.get("custom_id", str(uuid.uuid4())[:8]),
                        placeholder=item.get("placeholder"),
                        min_values=item.get("min_values", 1),
                        max_values=item.get("max_values", 1),
                    ))
        return view


    @client.event
    async def on_ready():
        # Emit ready once connected; slash command sync is slow, so it runs separately.
        emit({
            "event": "ready",
            "bot_id": str(client.user.id),
            "bot_name": str(client.user),
        })
        await _set_presence(status, activity, activity_text)
        asyncio.create_task(_stdin_reader())
        # Sync slash commands (Discord API call, can take seconds)
        if slash_defs:
            try:
                await _register_slash_commands()
            except Exception as e:
                emit({"event": "error", "message": f"Slash command registration failed: {friendly_message(e)}"})

    @client.event
    async def on_message(message):
        if event_filter and "messages" not in event_filter:
            return
        if not include_self and message.author == client.user:
            return
        if message.author.bot and message.author != client.user:
            return
        if message.guild and not should_emit(message.guild, message.channel):
            return
        mentions_bot = client.user in message.mentions if client.user else False
        is_dm = not message.guild
        emit({
            "event": "message",
            "server": message.guild.name if message.guild else None,
            "server_id": str(message.guild.id) if message.guild else None,
            "channel": message.channel.name if hasattr(message.channel, "name") else "DM",
            "channel_id": str(message.channel.id),
            "author": str(message.author),
            "author_id": str(message.author.id),
            "is_bot": message.author.bot,
            "content": message.content,
            "timestamp": message.created_at.isoformat(),
            "message_id": str(message.id),
            "mentions_bot": mentions_bot,
            "mentions": serialize_mentions(message),
            "is_dm": is_dm,
            "attachments": [{"filename": a.filename, "url": a.url, "size": a.size} for a in message.attachments],
            "reply_to": str(message.reference.message_id) if message.reference else None,
        })

    @client.event
    async def on_message_edit(before, after):
        if event_filter and "edits" not in event_filter:
            return
        if after.author.bot:
            return
        if after.guild and not should_emit(after.guild, after.channel):
            return
        emit({
            "event": "message_edit",
            "server": after.guild.name if after.guild else None,
            "server_id": str(after.guild.id) if after.guild else None,
            "channel": after.channel.name if hasattr(after.channel, "name") else "DM",
            "channel_id": str(after.channel.id),
            "author": str(after.author),
            "author_id": str(after.author.id),
            "message_id": str(after.id),
            "old_content": before.content if before.content else None,
            "new_content": after.content,
            "timestamp": (after.edited_at or after.created_at).isoformat(),
        })

    @client.event
    async def on_message_delete(message):
        if event_filter and "deletes" not in event_filter:
            return
        if message.guild and not should_emit(message.guild, message.channel):
            return
        emit({
            "event": "message_delete",
            "server": message.guild.name if message.guild else None,
            "server_id": str(message.guild.id) if message.guild else None,
            "channel": message.channel.name if hasattr(message.channel, "name") else "DM",
            "channel_id": str(message.channel.id),
            "author": str(message.author) if message.author else None,
            "author_id": str(message.author.id) if message.author else None,
            "message_id": str(message.id),
            "content": message.content if message.content else None,
        })

    @client.event
    async def on_reaction_add(reaction, user):
        if event_filter and "reactions" not in event_filter:
            return
        if reaction.message.guild and not should_emit(reaction.message.guild, reaction.message.channel):
            return
        emit({
            "event": "reaction_add",
            "server": reaction.message.guild.name if reaction.message.guild else None,
            "channel": reaction.message.channel.name,
            "channel_id": str(reaction.message.channel.id),
            "message_id": str(reaction.message.id),
            "emoji": str(reaction.emoji),
            "user": str(user),
            "user_id": str(user.id),
        })

    @client.event
    async def on_reaction_remove(reaction, user):
        if event_filter and "reactions" not in event_filter:
            return
        if reaction.message.guild and not should_emit(reaction.message.guild, reaction.message.channel):
            return
        emit({
            "event": "reaction_remove",
            "server": reaction.message.guild.name if reaction.message.guild else None,
            "channel": reaction.message.channel.name,
            "channel_id": str(reaction.message.channel.id),
            "message_id": str(reaction.message.id),
            "emoji": str(reaction.emoji),
            "user": str(user),
            "user_id": str(user.id),
        })

    @client.event
    async def on_member_join(member):
        if event_filter and "members" not in event_filter:
            return
        emit({
            "event": "member_join",
            "server": member.guild.name,
            "server_id": str(member.guild.id),
            "member": str(member),
            "member_id": str(member.id),
        })

    @client.event
    async def on_member_remove(member):
        if event_filter and "members" not in event_filter:
            return
        emit({
            "event": "member_remove",
            "server": member.guild.name,
            "server_id": str(member.guild.id),
            "member": str(member),
            "member_id": str(member.id),
        })

    @client.event
    async def on_voice_state_update(member, before, after):
        if event_filter and "voice" not in event_filter:
            return
        if before.channel is None and after.channel is None:
            return
        event_data = {
            "event": "voice_state",
            "server": member.guild.name,
            "server_id": str(member.guild.id),
            "member": str(member),
            "member_id": str(member.id),
        }
        if before.channel is None and after.channel is not None:
            event_data["action"] = "joined"
            event_data["channel"] = after.channel.name
            event_data["channel_id"] = str(after.channel.id)
        elif before.channel is not None and after.channel is None:
            event_data["action"] = "left"
            event_data["channel"] = before.channel.name
            event_data["channel_id"] = str(before.channel.id)
        elif before.channel != after.channel:
            event_data["action"] = "moved"
            event_data["from_channel"] = before.channel.name
            event_data["from_channel_id"] = str(before.channel.id)
            event_data["channel"] = after.channel.name
            event_data["channel_id"] = str(after.channel.id)
        else:
            event_data["action"] = "updated"
            event_data["channel"] = after.channel.name if after.channel else None
            event_data["channel_id"] = str(after.channel.id) if after.channel else None
            event_data["self_mute"] = after.self_mute
            event_data["self_deaf"] = after.self_deaf
            event_data["mute"] = after.mute
            event_data["deaf"] = after.deaf
        emit(event_data)

    @client.event
    async def on_disconnect():
        emit({"event": "disconnected"})

    @client.event
    async def on_resumed():
        emit({"event": "resumed"})

    @client.event
    async def on_interaction(interaction: discord.Interaction):
        # Skip slash commands — handled by CommandTree
        if interaction.type == discord.InteractionType.application_command:
            return
        if interaction.type == discord.InteractionType.component:
            data = interaction.data
            custom_id = data.get("custom_id", "") if data else ""
            if custom_id.startswith(("wf:", "dash:")):
                engine = _get_interact_engine()
                route = engine.route_custom_id(custom_id)
                if route == "workflow":
                    await engine.handle_workflow_interaction(interaction, custom_id)
                    return
                elif route == "dashboard":
                    await engine.handle_dashboard_interaction(interaction, custom_id)
                    return
            itk = str(uuid.uuid4())
            interactions[itk] = interaction
            # Don't defer: the agent picks interaction_respond, interaction_edit, interaction_followup,
            # or modal_send. Auto-defer after 2.5s to beat Discord's timeout.
            async def _auto_defer():
                await asyncio.sleep(2.5)
                if itk in interactions and not interaction.response.is_done():
                    try:
                        await interaction.response.defer()
                    except discord.HTTPException:
                        pass
            asyncio.create_task(_auto_defer())
            emit({
                "event": "component_interaction",
                "custom_id": data.get("custom_id"),
                "component_type": data.get("component_type"),
                "values": data.get("values", []),
                "channel_id": str(interaction.channel_id),
                "message_id": str(interaction.message.id) if interaction.message else None,
                "user": str(interaction.user),
                "user_id": str(interaction.user.id),
                "guild_id": str(interaction.guild_id) if interaction.guild_id else None,
                "interaction_token": itk,
            })
        elif interaction.type == discord.InteractionType.modal_submit:
            data = interaction.data
            itk = str(uuid.uuid4())
            interactions[itk] = interaction
            await interaction.response.defer()
            fields = {}
            for comp in data.get("components", []):
                for inner in comp.get("components", []):
                    fields[inner["custom_id"]] = inner.get("value", "")
            emit({
                "event": "modal_submit",
                "custom_id": data.get("custom_id"),
                "fields": fields,
                "channel_id": str(interaction.channel_id),
                "user": str(interaction.user),
                "user_id": str(interaction.user.id),
                "guild_id": str(interaction.guild_id) if interaction.guild_id else None,
                "interaction_token": itk,
            })


    async def _register_slash_commands():
        if tree is None or app_commands is None:
            # Dynamic registration is not ported from pycord. Slash commands are secondary to voice here.
            if slash_defs:
                emit({
                    "event": "error",
                    "message": "slash command registration is not supported on py-cord yet — "
                               "skipping. Install discord.py + discord-ext-voice-recv if needed.",
                })
            return

        import inspect

        _type_map = {"string": str, "integer": int, "number": float, "boolean": bool}

        def _make_slash_callback(param_defs):
            """Create a callback whose __signature__ exposes params to discord.py."""
            async def _callback(interaction: discord.Interaction, **kwargs):
                cmd_name = interaction.command.name
                itk = str(uuid.uuid4())
                interactions[itk] = interaction
                await interaction.response.defer(thinking=True)
                # interaction.permissions comes from the payload; guild_permissions would need the member cache.
                perms = interaction.permissions
                is_admin = perms.administrator
                member_permissions = perms.value
                emit({
                    "event": "slash_command",
                    "command": cmd_name,
                    "args": {k: str(v) for k, v in kwargs.items() if v is not None},
                    "channel_id": str(interaction.channel_id),
                    "user": str(interaction.user),
                    "user_id": str(interaction.user.id),
                    "guild_id": str(interaction.guild_id) if interaction.guild_id else None,
                    "interaction_token": itk,
                    "is_admin": is_admin,
                    "member_permissions": member_permissions,
                })

            # Build a proper signature so discord.py registers slash options
            sig_params = [
                inspect.Parameter("interaction", inspect.Parameter.POSITIONAL_OR_KEYWORD,
                                  annotation=discord.Interaction),
            ]
            for p in param_defs:
                annotation = _type_map.get(p.get("type", "string"), str)
                required = p.get("required", True)
                default = inspect.Parameter.empty if required else None
                sig_params.append(
                    inspect.Parameter(p["name"], inspect.Parameter.POSITIONAL_OR_KEYWORD,
                                      annotation=annotation, default=default),
                )
            _callback.__signature__ = inspect.Signature(sig_params)
            return _callback

        for cmd_def in slash_defs:
            name = cmd_def["name"]
            desc = cmd_def.get("description", name)
            params = cmd_def.get("params", [])

            callback = _make_slash_callback(params)
            if params:
                descriptions = {p["name"]: p.get("description", p["name"]) for p in params}
                callback = app_commands.describe(**descriptions)(callback)
            tree.command(name=name, description=desc)(callback)

        # Copy global commands to each guild for instant availability, then sync
        synced_guilds = 0
        for guild in client.guilds:
            try:
                tree.copy_global_to(guild=guild)
                await tree.sync(guild=guild)
                synced_guilds += 1
            except Exception as e:
                emit({"event": "error", "message": f"Failed to sync commands to {guild.name}: {friendly_message(e)}"})
        emit({"event": "slash_commands_synced", "count": len(slash_defs), "guilds": synced_guilds})


    async def _set_presence(status_str: str, activity_type: str | None, activity_text: str | None):
        status_map = {
            "online": discord.Status.online,
            "idle": discord.Status.idle,
            "dnd": discord.Status.dnd,
            "invisible": discord.Status.invisible,
        }
        activity_obj = None
        if activity_type and activity_text:
            type_map = {
                "playing": discord.ActivityType.playing,
                "watching": discord.ActivityType.watching,
                "listening": discord.ActivityType.listening,
                "competing": discord.ActivityType.competing,
            }
            at = type_map.get(activity_type)
            if at:
                activity_obj = discord.Activity(type=at, name=activity_text)

        await client.change_presence(
            status=status_map.get(status_str, discord.Status.online),
            activity=activity_obj,
        )


    async def _typing_loop(channel_id: str):
        ch = await resolve_channel_by_id(channel_id)
        if not ch:
            return
        try:
            async with ch.typing():
                while True:
                    await asyncio.sleep(8)
        except asyncio.CancelledError:
            pass

    def _start_typing(channel_id: str):
        if channel_id in typing_tasks and not typing_tasks[channel_id].done():
            return
        typing_tasks[channel_id] = asyncio.create_task(_typing_loop(channel_id))

    def _stop_typing(channel_id: str):
        task = typing_tasks.pop(channel_id, None)
        if task and not task.done():
            task.cancel()


    def _make_stream_flush_loop(stream_id: str) -> tasks.Loop:
        return make_stream_flush_loop(stream_id, streams, _stream_flush, emit)

    async def _stream_flush(stream_id: str):
        stream = streams.get(stream_id)
        if not stream:
            return
        content = stream["buffer"]
        if content == stream.get("last_flushed"):
            return
        msg = stream.get("message")
        if not msg:
            return
        display = content[:DISCORD_MSG_LIMIT] if len(content) > DISCORD_MSG_LIMIT else content
        try:
            await msg.edit(content=display or "...")
            stream["last_flushed"] = content
        except discord.HTTPException:
            pass

    async def _handle_stream_start(cmd: dict) -> dict:
        channel_id = cmd.get("channel_id")
        reply_to = cmd.get("reply_to")
        interaction_token = cmd.get("interaction_token")
        stream_id = str(uuid.uuid4())[:8]

        ch = await resolve_channel_by_id(channel_id)

        msg = None
        if interaction_token and interaction_token in interactions:
            interaction = interactions[interaction_token]
            try:
                await interaction.followup.send("...")
                msg = (await interaction.original_response()) if not interaction.response.is_done() else None
                # For followups, we need to fetch differently
                async for m in ch.history(limit=1):
                    if m.author == client.user:
                        msg = m
                        break
            except discord.HTTPException:
                if ch:
                    msg = await ch.send("...")
        elif ch:
            if reply_to:
                try:
                    original = await ch.fetch_message(int(reply_to))
                    msg = await original.reply("...")
                except discord.HTTPException:
                    msg = await ch.send("...")
            else:
                msg = await ch.send("...")

        if not msg:
            return {"error": "Failed to start stream"}

        _stop_typing(channel_id)

        streams[stream_id] = {
            "message": msg,
            "channel_id": channel_id,
            "buffer": "",
            "last_flushed": None,
            "done": False,
        }

        flush_loop = _make_stream_flush_loop(stream_id)
        streams[stream_id]["flush_loop"] = flush_loop
        flush_loop.start()

        return {"stream_id": stream_id, "message_id": str(msg.id)}

    async def _handle_stream_chunk(cmd: dict) -> dict:
        stream_id = cmd.get("stream_id")
        content = cmd.get("content", "")
        stream = streams.get(stream_id)
        if not stream:
            return {"error": f"Unknown stream: {stream_id}"}
        stream["buffer"] += content
        return {"ok": True}

    async def _handle_stream_end(cmd: dict) -> dict:
        stream_id = cmd.get("stream_id")
        stream = streams.get(stream_id)
        if not stream:
            return {"error": f"Unknown stream: {stream_id}"}
        stream["done"] = True

        # Stop the flush loop before the final edit. done=True only stops the next tick, and an
        # in-flight flush could rewrite the message with stale content.
        flush_loop = stream.pop("flush_loop", None)
        if flush_loop is not None:
            flush_loop.cancel()

        msg = stream["message"]
        content = stream["buffer"]

        if len(content) <= DISCORD_MSG_LIMIT:
            try:
                await msg.edit(content=content or "(empty response)")
            except discord.HTTPException:
                pass
        else:
            try:
                await msg.edit(content=content[:DISCORD_MSG_LIMIT])
            except discord.HTTPException:
                pass
            ch = await resolve_channel_by_id(stream["channel_id"])
            if ch:
                remaining = content[DISCORD_MSG_LIMIT:]
                while remaining:
                    chunk = remaining[:DISCORD_MSG_LIMIT]
                    remaining = remaining[DISCORD_MSG_LIMIT:]
                    try:
                        await ch.send(chunk)
                    except discord.HTTPException:
                        break

        message_id = str(msg.id)
        streams.pop(stream_id, None)
        return {"ok": True, "message_id": message_id}


    async def _stdin_reader():
        """Read JSONL commands from stdin and dispatch.

        Uses a thread for reading because asyncio.connect_read_pipe
        fails on Windows (ProactorEventLoop) when stdin is a pipe
        from a parent process (WinError 6: handle is invalid).
        """
        import threading
        from queue import Queue, Empty

        q: Queue[str | None] = Queue()

        def _read_thread():
            try:
                for raw in sys.stdin:
                    q.put(raw.strip())
            except (OSError, ValueError):
                pass
            q.put(None)

        t = threading.Thread(target=_read_thread, daemon=True)
        t.start()

        loop = asyncio.get_event_loop()
        while True:
            try:
                line = await loop.run_in_executor(None, q.get)
                if line is None:
                    await client.close()
                    return
                if not line:
                    continue
                try:
                    cmd = json.loads(line)
                except json.JSONDecodeError:
                    emit({"event": "error", "message": f"Invalid JSON: {line[:100]}"})
                    continue

                req_id = cmd.get("req_id")
                result = await _dispatch(cmd)
                if req_id is not None:
                    result["req_id"] = req_id
                result["event"] = "response"
                emit(result)

            except asyncio.CancelledError:
                return
            except Exception as e:
                emit({"event": "error", "message": str(e)})

    async def _action_typing_start(cmd: dict) -> dict:
        _start_typing(cmd["channel_id"])
        return {"ok": True}

    async def _action_typing_stop(cmd: dict) -> dict:
        _stop_typing(cmd["channel_id"])
        return {"ok": True}

    async def _action_presence_set(cmd: dict) -> dict:
        await _set_presence(
            cmd.get("status", "online"),
            cmd.get("activity_type"),
            cmd.get("activity_text"),
        )
        return {"ok": True}


    async def _action_send(cmd: dict) -> dict:
        ch = await resolve_channel_by_id(cmd["channel_id"])
        if not ch:
            return {"error": f"Channel not found: {cmd['channel_id']}"}
        content = cmd.get("content", "")
        files = []
        for f in cmd.get("files", []):
            files.append(discord.File(f))
        kwargs = {"content": content}
        if "embed" in cmd:
            kwargs["embed"] = _build_embed(cmd["embed"])
        if "components" in cmd:
            kwargs["view"] = _build_view(cmd["components"])
        if files:
            kwargs["files"] = files
        msg = await ch.send(**kwargs)
        return {"ok": True, "message_id": str(msg.id), "jump_url": msg.jump_url}

    async def _action_reply(cmd: dict) -> dict:
        ch = await resolve_channel_by_id(cmd["channel_id"])
        if not ch:
            return {"error": f"Channel not found: {cmd['channel_id']}"}
        original = await ch.fetch_message(int(cmd["message_id"]))
        content = cmd.get("content", "")
        files = []
        for f in cmd.get("files", []):
            files.append(discord.File(f))
        kwargs = {"content": content}
        if "embed" in cmd:
            kwargs["embed"] = _build_embed(cmd["embed"])
        if "components" in cmd:
            kwargs["view"] = _build_view(cmd["components"])
        if files:
            kwargs["files"] = files
        msg = await original.reply(**kwargs)
        return {"ok": True, "message_id": str(msg.id), "jump_url": msg.jump_url}

    async def _action_edit(cmd: dict) -> dict:
        ch = await resolve_channel_by_id(cmd["channel_id"])
        if not ch:
            return {"error": f"Channel not found: {cmd['channel_id']}"}
        msg = await ch.fetch_message(int(cmd["message_id"]))
        await msg.edit(content=cmd.get("content", ""))
        return {"ok": True}

    async def _action_delete(cmd: dict) -> dict:
        ch = await resolve_channel_by_id(cmd["channel_id"])
        if not ch:
            return {"error": f"Channel not found: {cmd['channel_id']}"}
        msg = await ch.fetch_message(int(cmd["message_id"]))
        await msg.delete()
        return {"ok": True}

    async def _action_reaction_add(cmd: dict) -> dict:
        ch = await resolve_channel_by_id(cmd["channel_id"])
        if not ch:
            return {"error": f"Channel not found: {cmd['channel_id']}"}
        msg = await ch.fetch_message(int(cmd["message_id"]))
        await msg.add_reaction(cmd["emoji"])
        return {"ok": True}

    async def _action_reaction_remove(cmd: dict) -> dict:
        ch = await resolve_channel_by_id(cmd["channel_id"])
        if not ch:
            return {"error": f"Channel not found: {cmd['channel_id']}"}
        msg = await ch.fetch_message(int(cmd["message_id"]))
        await msg.remove_reaction(cmd["emoji"], client.user)
        return {"ok": True}

    async def _action_interaction_followup(cmd: dict) -> dict:
        """Send a followup message to an interaction (visible to everyone)."""
        itk = cmd.get("interaction_token")
        interaction = interactions.get(itk)
        if not interaction:
            return {"error": f"Unknown interaction: {itk}"}
        if not interaction.response.is_done():
            await interaction.response.defer()
        kwargs = {}
        content = cmd.get("content", "")
        if content:
            kwargs["content"] = content
        if "embed" in cmd:
            kwargs["embed"] = _build_embed(cmd["embed"])
        if "components" in cmd:
            kwargs["view"] = _build_view(cmd["components"])
        if cmd.get("ephemeral"):
            kwargs["ephemeral"] = True
        try:
            msg = await interaction.followup.send(**kwargs)
            result = {"ok": True}
            if hasattr(msg, "id"):
                result["message_id"] = str(msg.id)
            return result
        except discord.HTTPException as e:
            return {"error": f"Followup failed: {friendly_message(e)}"}
        finally:
            if not cmd.get("keep_token"):
                interactions.pop(itk, None)

    async def _action_interaction_respond(cmd: dict) -> dict:
        """Send an immediate response to an interaction (before defer)."""
        itk = cmd.get("interaction_token")
        interaction = interactions.get(itk)
        if not interaction:
            return {"error": f"Unknown interaction: {itk}"}
        if interaction.response.is_done():
            return {"error": "Interaction already responded to — use interaction_followup instead"}
        kwargs = {}
        content = cmd.get("content", "")
        if content:
            kwargs["content"] = content
        if "embed" in cmd:
            kwargs["embed"] = _build_embed(cmd["embed"])
        if "components" in cmd:
            kwargs["view"] = _build_view(cmd["components"])
        if cmd.get("ephemeral"):
            kwargs["ephemeral"] = True
        try:
            await interaction.response.send_message(**kwargs)
            return {"ok": True}
        except discord.HTTPException as e:
            return {"error": f"Respond failed: {friendly_message(e)}"}
        finally:
            if not cmd.get("keep_token"):
                interactions.pop(itk, None)

    async def _action_interaction_edit(cmd: dict) -> dict:
        """Edit the original message of an interaction (e.g., update buttons)."""
        itk = cmd.get("interaction_token")
        interaction = interactions.get(itk)
        if not interaction:
            return {"error": f"Unknown interaction: {itk}"}
        if not interaction.response.is_done():
            await interaction.response.defer()
        kwargs = {}
        if "content" in cmd:
            kwargs["content"] = cmd["content"]
        if "embed" in cmd:
            kwargs["embed"] = _build_embed(cmd["embed"])
        if "components" in cmd:
            kwargs["view"] = _build_view(cmd["components"])
        try:
            await interaction.edit_original_response(**kwargs)
            return {"ok": True}
        except discord.HTTPException as e:
            return {"error": f"Edit failed: {friendly_message(e)}"}
        finally:
            if not cmd.get("keep_token"):
                interactions.pop(itk, None)

    async def _action_thread_create(cmd: dict) -> dict:
        channel_id = cmd.get("channel_id")
        name = cmd.get("name")
        if not name:
            return {"error": "Missing 'name' for thread"}
        message_id = cmd.get("message_id")
        auto_archive = cmd.get("auto_archive_duration", 1440)
        content = cmd.get("content")

        ch = await resolve_channel_by_id(channel_id)
        if not ch:
            return {"error": f"Channel not found: {channel_id}"}

        if message_id:
            msg = await ch.fetch_message(int(message_id))
            thread = await msg.create_thread(name=name, auto_archive_duration=auto_archive)
        else:
            thread = await ch.create_thread(
                name=name,
                auto_archive_duration=auto_archive,
                type=discord.ChannelType.public_thread,
            )

        if content:
            await thread.send(content)

        return {
            "ok": True,
            "thread_id": str(thread.id),
            "thread_name": thread.name,
        }

    async def _action_thread_send(cmd: dict) -> dict:
        thread_id = cmd.get("thread_id")
        if not thread_id:
            return {"error": "Missing 'thread_id'"}
        content = cmd.get("content", "")
        thread = await resolve_channel_by_id(thread_id)
        if not thread:
            return {"error": f"Thread not found: {thread_id}"}
        files = []
        for f in cmd.get("files", []):
            files.append(discord.File(f))
        kwargs = {"content": content}
        if files:
            kwargs["files"] = files
        msg = await thread.send(**kwargs)
        return {"ok": True, "message_id": str(msg.id)}

    async def _action_poll_send(cmd: dict) -> dict:
        import datetime

        channel_id = cmd.get("channel_id")
        question = cmd.get("question")
        answers = cmd.get("answers", [])
        duration_hours = cmd.get("duration_hours", 24)
        multiple = cmd.get("multiple", False)
        content = cmd.get("content")

        if not question:
            return {"error": "Missing 'question' for poll"}
        if len(answers) < 2:
            return {"error": "Poll needs at least 2 answers"}

        ch = await resolve_channel_by_id(channel_id)
        if not ch:
            return {"error": f"Channel not found: {channel_id}"}

        poll = discord.Poll(
            question=question,
            duration=datetime.timedelta(hours=duration_hours),
            multiple=multiple,
        )
        for answer in answers:
            if isinstance(answer, dict):
                poll.add_answer(text=answer["text"], emoji=answer.get("emoji"))
            else:
                poll.add_answer(text=str(answer))

        kwargs = {"poll": poll}
        if content:
            kwargs["content"] = content
        msg = await ch.send(**kwargs)
        return {"ok": True, "message_id": str(msg.id)}


    async def _action_message_list(cmd: dict) -> dict:
        ch = await resolve_channel_by_id(cmd.get("channel_id"))
        if not ch:
            return {"error": f"Channel not found: {cmd.get('channel_id')}"}
        limit = cmd.get("limit", 20)
        messages = []
        async for msg in ch.history(limit=limit):
            messages.append({
                "id": str(msg.id),
                "author": str(msg.author),
                "author_id": str(msg.author.id),
                "content": msg.content,
                "timestamp": msg.created_at.isoformat(),
                "attachments": [
                    {"filename": a.filename, "url": a.url}
                    for a in msg.attachments
                ],
            })
        return {"ok": True, "messages": messages}

    async def _action_message_get(cmd: dict) -> dict:
        ch = await resolve_channel_by_id(cmd.get("channel_id"))
        if not ch:
            return {"error": f"Channel not found: {cmd.get('channel_id')}"}
        msg = await ch.fetch_message(int(cmd["message_id"]))
        return {
            "ok": True,
            "id": str(msg.id),
            "author": str(msg.author),
            "author_id": str(msg.author.id),
            "content": msg.content,
            "timestamp": msg.created_at.isoformat(),
            "attachments": [
                {"filename": a.filename, "url": a.url}
                for a in msg.attachments
            ],
            "embeds": [
                {"title": e.title, "description": e.description}
                for e in msg.embeds
            ],
            "reply_to": str(msg.reference.message_id)
            if msg.reference
            else None,
            "jump_url": msg.jump_url,
        }

    async def _action_message_search(cmd: dict) -> dict:
        ch = await resolve_channel_by_id(cmd.get("channel_id"))
        if not ch:
            return {"error": f"Channel not found: {cmd.get('channel_id')}"}
        query = cmd.get("query", "").lower()
        limit = cmd.get("limit", 100)
        author_filter = cmd.get("author")
        results = []
        async for msg in ch.history(limit=limit):
            if query and query not in msg.content.lower():
                continue
            if author_filter and str(msg.author).lower() != author_filter.lower():
                continue
            results.append({
                "id": str(msg.id),
                "author": str(msg.author),
                "content": msg.content,
                "timestamp": msg.created_at.isoformat(),
            })
        return {"ok": True, "messages": results}

    async def _action_message_pin(cmd: dict) -> dict:
        ch = await resolve_channel_by_id(cmd.get("channel_id"))
        if not ch:
            return {"error": f"Channel not found: {cmd.get('channel_id')}"}
        msg = await ch.fetch_message(int(cmd["message_id"]))
        await msg.pin()
        return {"ok": True}

    async def _action_message_unpin(cmd: dict) -> dict:
        ch = await resolve_channel_by_id(cmd.get("channel_id"))
        if not ch:
            return {"error": f"Channel not found: {cmd.get('channel_id')}"}
        msg = await ch.fetch_message(int(cmd["message_id"]))
        await msg.unpin()
        return {"ok": True}


    async def _action_channel_list(cmd: dict) -> dict:
        guild_id = cmd.get("guild_id")
        guilds = (
            [await resolve_guild_by_id(guild_id)] if guild_id else client.guilds
        )
        return serialize_channels(guilds)

    async def _action_channel_create(cmd: dict) -> dict:
        guild_id = cmd.get("guild_id")
        if not guild_id:
            return {"error": "Missing 'guild_id'"}
        guild = await resolve_guild_by_id(guild_id)
        if not guild:
            return {"error": f"Server not found: {guild_id}"}
        name = cmd.get("name")
        if not name:
            return {"error": "Missing 'name'"}
        ch_type = cmd.get("type", "text")
        if ch_type == "voice":
            ch = await guild.create_voice_channel(name)
        elif ch_type == "category":
            ch = await guild.create_category(name)
        else:
            ch = await guild.create_text_channel(name)
        return {"ok": True, "channel_id": str(ch.id), "name": ch.name}

    async def _action_channel_info(cmd: dict) -> dict:
        ch = await resolve_channel_by_id(cmd.get("channel_id"))
        if not ch:
            return {"error": f"Channel not found: {cmd.get('channel_id')}"}
        return {
            "ok": True,
            "id": str(ch.id),
            "name": ch.name,
            "type": str(ch.type),
            "server": ch.guild.name if ch.guild else None,
            "server_id": str(ch.guild.id) if ch.guild else None,
            "topic": getattr(ch, "topic", None),
            "created_at": ch.created_at.isoformat(),
        }

    def _action_server_list(cmd: dict) -> dict:
        servers = []
        for guild in client.guilds:
            servers.append({
                "id": str(guild.id),
                "name": guild.name,
                "member_count": guild.member_count,
            })
        return {"ok": True, "servers": servers}

    async def _action_server_info(cmd: dict) -> dict:
        guild_id = cmd.get("guild_id")
        if not guild_id:
            return {"error": "Missing 'guild_id'"}
        guild = await resolve_guild_by_id(guild_id)
        if not guild:
            return {"error": f"Server not found: {guild_id}"}
        return {
            "ok": True,
            "id": str(guild.id),
            "name": guild.name,
            "owner": str(guild.owner) if guild.owner else None,
            "member_count": guild.member_count,
            "channel_count": len(guild.channels),
            "role_count": len(guild.roles),
            "created_at": guild.created_at.isoformat(),
        }


    async def _action_dm_send(cmd: dict) -> dict:
        user_id = cmd.get("user_id")
        if not user_id:
            return {"error": "Missing 'user_id'"}
        user = client.get_user(int(user_id))
        if not user:
            try:
                user = await client.fetch_user(int(user_id))
            except discord.NotFound:
                return {"error": f"User not found: {user_id}"}
        dm = await user.create_dm()
        content = cmd.get("content", "")
        msg = await dm.send(content=content)
        return {
            "ok": True,
            "message_id": str(msg.id),
            "recipient": str(user),
        }


    async def _action_member_list(cmd: dict) -> dict:
        guild_id = cmd.get("guild_id")
        if not guild_id:
            return {"error": "Missing 'guild_id'"}
        guild = await resolve_guild_by_id(guild_id)
        if not guild:
            return {"error": f"Server not found: {guild_id}"}
        limit = cmd.get("limit", 50)
        members = []
        async for m in guild.fetch_members(limit=limit):
            members.append({
                "id": str(m.id),
                "name": str(m),
                "global_name": m.global_name,
                "display_name": m.display_name,
                "nick": m.nick,
                "bot": m.bot,
            })
        return {"ok": True, "members": members}

    async def _action_member_info(cmd: dict) -> dict:
        guild_id = cmd.get("guild_id")
        member_id = cmd.get("member_id")
        if not guild_id or not member_id:
            return {"error": "Missing 'guild_id' or 'member_id'"}
        guild = await resolve_guild_by_id(guild_id)
        if not guild:
            return {"error": f"Server not found: {guild_id}"}
        member = await resolve_member_by_id(guild, member_id)
        if not member:
            return {"error": f"Member not found: {member_id}"}
        return {
            "ok": True,
            "id": str(member.id),
            "name": str(member),
            "global_name": member.global_name,
            "display_name": member.display_name,
            "nick": member.nick,
            "bot": member.bot,
            "roles": [
                {"id": str(r.id), "name": r.name}
                for r in member.roles
                if r.name != "@everyone"
            ],
            "joined_at": member.joined_at.isoformat()
            if member.joined_at
            else None,
        }

    async def _action_role_list(cmd: dict) -> dict:
        guild_id = cmd.get("guild_id")
        if not guild_id:
            return {"error": "Missing 'guild_id'"}
        guild = await resolve_guild_by_id(guild_id)
        if not guild:
            return {"error": f"Server not found: {guild_id}"}
        roles = []
        fetched_roles = await guild.fetch_roles()
        member_counts = None
        # Member counts are opt-in: fetching every member is slow, rate-limited, and needs the
        # Server Members intent.
        if cmd.get("with_member_counts"):
            try:
                member_counts = {role.id: 0 for role in fetched_roles}
                async for member in guild.fetch_members(limit=None):
                    for member_role in member.roles:
                        if member_role.id in member_counts:
                            member_counts[member_role.id] += 1
            except discord.Forbidden:
                # None means "unavailable", not 0, when counts were not fetched.
                member_counts = None
        for r in fetched_roles:
            if r.name == "@everyone":
                continue
            roles.append({
                "id": str(r.id),
                "name": r.name,
                "color": str(r.color),
                "members": member_counts.get(r.id) if member_counts is not None else None,
            })
        return {"ok": True, "roles": roles}

    async def _action_role_assign(cmd: dict) -> dict:
        guild_id = cmd.get("guild_id")
        member_id = cmd.get("member_id")
        role_id = cmd.get("role_id")
        if not all([guild_id, member_id, role_id]):
            return {"error": "Missing 'guild_id', 'member_id', or 'role_id'"}
        guild = await resolve_guild_by_id(guild_id)
        if not guild:
            return {"error": f"Server not found: {guild_id}"}
        member = await resolve_member_by_id(guild, member_id)
        if not member:
            return {"error": f"Member not found: {member_id}"}
        role = await resolve_role_by_id(guild, role_id)
        if not role:
            return {"error": f"Role not found: {role_id}"}
        # Under a restricted profile, handing out a privileged role is a privilege escalation.
        risky = privileged_grants(role.permissions)
        if risky and not profile_is_full(ctx):
            return {"error": f"Role '{role.name}' grants {', '.join(risky)}; a restricted profile cannot assign it."}
        await member.add_roles(role)
        return {"ok": True, "member": str(member), "role": role.name}

    async def _action_role_remove(cmd: dict) -> dict:
        guild_id = cmd.get("guild_id")
        member_id = cmd.get("member_id")
        role_id = cmd.get("role_id")
        if not all([guild_id, member_id, role_id]):
            return {"error": "Missing 'guild_id', 'member_id', or 'role_id'"}
        guild = await resolve_guild_by_id(guild_id)
        if not guild:
            return {"error": f"Server not found: {guild_id}"}
        member = await resolve_member_by_id(guild, member_id)
        if not member:
            return {"error": f"Member not found: {member_id}"}
        role = await resolve_role_by_id(guild, role_id)
        if not role:
            return {"error": f"Role not found: {role_id}"}
        await member.remove_roles(role)
        return {"ok": True, "member": str(member), "role": role.name}


    async def _action_thread_list(cmd: dict) -> dict:
        ch = await resolve_channel_by_id(cmd.get("channel_id"))
        if not ch:
            return {"error": f"Channel not found: {cmd.get('channel_id')}"}
        threads = []
        for t in ch.threads:
            threads.append({
                "id": str(t.id),
                "name": t.name,
                "message_count": t.message_count,
                "member_count": t.member_count,
                "archived": t.archived,
            })
        return {"ok": True, "threads": threads}


    async def _action_message_bulk_delete(cmd: dict) -> dict:
        ch = await resolve_channel_by_id(cmd.get("channel_id"))
        if not ch:
            return {"error": f"Channel not found: {cmd.get('channel_id')}"}
        message_ids = cmd.get("message_ids", [])
        if not message_ids:
            return {"error": "Missing 'message_ids'"}
        messages = []
        for mid in message_ids:
            msg = await ch.fetch_message(int(mid))
            messages.append(msg)
        await ch.delete_messages(messages)
        return {"ok": True, "deleted": len(messages)}

    async def _action_modal_send(cmd: dict) -> dict:
        """Send a modal form to an interaction."""
        itk = cmd.get("interaction_token")
        interaction = interactions.get(itk)
        if not interaction:
            return {"error": f"Unknown interaction: {itk}"}
        modal = discord.ui.Modal(
            title=cmd.get("title", "Form"),
            custom_id=cmd.get("custom_id", str(uuid.uuid4())[:8]),
        )
        for field in cmd.get("fields", []):
            style = discord.TextStyle.short if field.get("style", "short") == "short" else discord.TextStyle.long
            modal.add_item(discord.ui.TextInput(
                label=field.get("label", ""),
                custom_id=field.get("custom_id", field.get("label", "")),
                style=style,
                placeholder=field.get("placeholder"),
                default=field.get("default"),
                required=field.get("required", True),
                max_length=field.get("max_length"),
            ))
        await interaction.response.send_modal(modal)
        interactions.pop(itk, None)
        return {"ok": True}

    async def _action_channel_edit(cmd: dict) -> dict:
        ch = await resolve_channel_by_id(cmd.get("channel_id"))
        if not ch:
            return {"error": f"Channel not found: {cmd.get('channel_id')}"}
        kwargs = {}
        if "name" in cmd:
            kwargs["name"] = cmd["name"]
        if "topic" in cmd:
            kwargs["topic"] = cmd["topic"]
        if "slowmode" in cmd:
            kwargs["slowmode_delay"] = cmd["slowmode"]
        if "nsfw" in cmd:
            kwargs["nsfw"] = cmd["nsfw"]
        if not kwargs:
            return {"error": "No changes specified"}
        await ch.edit(**kwargs)
        return {"ok": True, "channel_id": str(ch.id), "updated": list(kwargs.keys())}

    async def _action_channel_set_permissions(cmd: dict) -> dict:
        ch = await resolve_channel_by_id(cmd.get("channel_id"))
        if not ch:
            return {"error": f"Channel not found: {cmd.get('channel_id')}"}
        target_type = cmd.get("target_type", "role")
        target_id = cmd.get("target_id")
        if not target_id:
            return {"error": "Missing 'target_id'"}
        guild = ch.guild
        if target_type == "role":
            obj = await resolve_role_by_id(guild, target_id)
        else:
            obj = await resolve_member_by_id(guild, target_id)
        if not obj:
            return {"error": f"Target not found: {target_id}"}
        overwrite = ch.overwrites_for(obj)
        valid_perms = {p for p, _ in discord.Permissions()}
        for perm in cmd.get("allow", []):
            if perm in valid_perms:
                setattr(overwrite, perm, True)
        for perm in cmd.get("deny", []):
            if perm in valid_perms:
                setattr(overwrite, perm, False)
        await ch.set_permissions(obj, overwrite=overwrite)
        return {"ok": True}

    async def _action_forum_post(cmd: dict) -> dict:
        ch = await resolve_channel_by_id(cmd.get("channel_id"))
        if not ch:
            return {"error": f"Channel not found: {cmd.get('channel_id')}"}
        if not isinstance(ch, discord.ForumChannel):
            return {"error": f"Not a forum channel: {cmd.get('channel_id')}"}
        title = cmd.get("title")
        content = cmd.get("content", "")
        if not title:
            return {"error": "Missing 'title' for forum post"}
        kwargs = {"content": content}
        if "embed" in cmd:
            kwargs["embed"] = _build_embed(cmd["embed"])
        thread, msg = await ch.create_thread(name=title, **kwargs)
        return {"ok": True, "thread_id": str(thread.id), "thread_name": thread.name, "message_id": str(msg.id)}

    async def _action_thread_archive(cmd: dict) -> dict:
        thread_id = cmd.get("thread_id")
        thread = await resolve_channel_by_id(thread_id)
        if not thread:
            return {"error": f"Thread not found: {thread_id}"}
        await thread.edit(archived=cmd.get("archived", True))
        return {"ok": True, "thread_id": str(thread.id)}

    async def _action_thread_rename(cmd: dict) -> dict:
        thread_id = cmd.get("thread_id")
        name = cmd.get("name")
        thread = await resolve_channel_by_id(thread_id)
        if not thread:
            return {"error": f"Thread not found: {thread_id}"}
        await thread.edit(name=name)
        return {"ok": True, "thread_id": str(thread.id), "name": name}

    async def _action_thread_add_member(cmd: dict) -> dict:
        thread_id = cmd.get("thread_id")
        member_id = cmd.get("member_id")
        thread = await resolve_channel_by_id(thread_id)
        if not thread:
            return {"error": f"Thread not found: {thread_id}"}
        member = await resolve_member_by_id(thread.guild, member_id)
        if not member:
            return {"error": f"Member not found: {member_id}"}
        await thread.add_user(member)
        return {"ok": True}

    async def _action_thread_remove_member(cmd: dict) -> dict:
        thread_id = cmd.get("thread_id")
        member_id = cmd.get("member_id")
        thread = await resolve_channel_by_id(thread_id)
        if not thread:
            return {"error": f"Thread not found: {thread_id}"}
        member = await resolve_member_by_id(thread.guild, member_id)
        if not member:
            return {"error": f"Member not found: {member_id}"}
        await thread.remove_user(member)
        return {"ok": True}

    async def _action_member_timeout(cmd: dict) -> dict:
        from datetime import timedelta
        guild_id = cmd.get("guild_id")
        member_id = cmd.get("member_id")
        duration = cmd.get("duration", 0)
        reason = cmd.get("reason")
        if not guild_id or not member_id:
            return {"error": "Missing 'guild_id' or 'member_id'"}
        guild = await resolve_guild_by_id(guild_id)
        if not guild:
            return {"error": f"Server not found: {guild_id}"}
        member = await resolve_member_by_id(guild, member_id)
        if not member:
            return {"error": f"Member not found: {member_id}"}
        if duration < 0 or duration > 2419200:
            return {"error": "Duration must be 0-2419200 seconds (28 days max)"}
        if duration == 0:
            await member.timeout(None, reason=reason)
        else:
            await member.timeout(timedelta(seconds=duration), reason=reason)
        return {"ok": True, "member": str(member), "duration": duration}

    async def _action_role_edit(cmd: dict) -> dict:
        guild_id = cmd.get("guild_id")
        role_id = cmd.get("role_id")
        if not guild_id or not role_id:
            return {"error": "Missing 'guild_id' or 'role_id'"}
        guild = await resolve_guild_by_id(guild_id)
        if not guild:
            return {"error": f"Server not found: {guild_id}"}
        role = await resolve_role_by_id(guild, role_id)
        if not role:
            return {"error": f"Role not found: {role_id}"}
        kwargs = {}
        if "name" in cmd:
            kwargs["name"] = cmd["name"]
        if "color" in cmd:
            try:
                kwargs["color"] = discord.Color(int(str(cmd["color"]).lstrip("#"), 16))
            except (ValueError, TypeError):
                return {"error": f"Invalid color: {cmd['color']} (use hex like ff0000)"}
        if "hoist" in cmd:
            kwargs["hoist"] = cmd["hoist"]
        if "mentionable" in cmd:
            kwargs["mentionable"] = cmd["mentionable"]
        await role.edit(**kwargs)
        return {"ok": True, "role_id": str(role.id), "updated": list(kwargs.keys())}

    async def _action_reaction_users(cmd: dict) -> dict:
        ch = await resolve_channel_by_id(cmd.get("channel_id"))
        if not ch:
            return {"error": f"Channel not found: {cmd.get('channel_id')}"}
        msg = await ch.fetch_message(int(cmd["message_id"]))
        emoji = cmd.get("emoji")
        limit = cmd.get("limit", 100)
        target = None
        for r in msg.reactions:
            if str(r.emoji) == emoji:
                target = r
                break
        if not target:
            return {"ok": True, "users": []}
        users = [u async for u in target.users(limit=limit)]
        return {"ok": True, "users": [
            {"id": str(u.id), "name": str(u), "bot": u.bot} for u in users
        ]}

    async def _action_poll_results(cmd: dict) -> dict:
        ch = await resolve_channel_by_id(cmd.get("channel_id"))
        if not ch:
            return {"error": f"Channel not found: {cmd.get('channel_id')}"}
        msg = await ch.fetch_message(int(cmd["message_id"]))
        if not msg.poll:
            return {"error": "Message has no poll"}
        poll = msg.poll
        answers = []
        for answer in poll.answers:
            answers.append({
                "id": answer.id,
                "text": str(answer.text) if answer.text else None,
                "vote_count": answer.vote_count,
            })
        return {
            "ok": True,
            "question": str(poll.question),
            "total_votes": poll.total_votes,
            "is_finalised": poll.is_finalised(),
            "answers": answers,
        }

    async def _action_poll_end(cmd: dict) -> dict:
        ch = await resolve_channel_by_id(cmd.get("channel_id"))
        if not ch:
            return {"error": f"Channel not found: {cmd.get('channel_id')}"}
        msg = await ch.fetch_message(int(cmd["message_id"]))
        if not msg.poll:
            return {"error": "Message has no poll"}
        await msg.end_poll()
        return {"ok": True}

    async def _action_webhook_list(cmd: dict) -> dict:
        ch = await resolve_channel_by_id(cmd.get("channel_id"))
        if not ch:
            return {"error": f"Channel not found: {cmd.get('channel_id')}"}
        webhooks = await ch.webhooks()
        return {"ok": True, "webhooks": [
            {"id": str(w.id), "name": w.name, "url": w.url} for w in webhooks
        ]}

    async def _action_webhook_create(cmd: dict) -> dict:
        ch = await resolve_channel_by_id(cmd.get("channel_id"))
        if not ch:
            return {"error": f"Channel not found: {cmd.get('channel_id')}"}
        name = cmd.get("name", "discli webhook")
        webhook = await ch.create_webhook(name=name)
        return {"ok": True, "webhook_id": str(webhook.id), "name": webhook.name, "url": webhook.url}

    async def _action_webhook_delete(cmd: dict) -> dict:
        ch = await resolve_channel_by_id(cmd.get("channel_id"))
        if not ch:
            return {"error": f"Channel not found: {cmd.get('channel_id')}"}
        webhooks = await ch.webhooks()
        target = None
        for w in webhooks:
            if str(w.id) == cmd.get("webhook_id"):
                target = w
                break
        if not target:
            return {"error": f"Webhook not found: {cmd.get('webhook_id')}"}
        await target.delete()
        return {"ok": True}

    async def _action_event_list(cmd: dict) -> dict:
        guild_id = cmd.get("guild_id")
        if not guild_id:
            return {"error": "Missing 'guild_id'"}
        guild = await resolve_guild_by_id(guild_id)
        if not guild:
            return {"error": f"Server not found: {guild_id}"}
        events = await guild.fetch_scheduled_events()
        return {"ok": True, "events": [
            {
                "id": str(e.id),
                "name": e.name,
                "description": e.description,
                "start_time": e.start_time.isoformat() if e.start_time else None,
                "end_time": e.end_time.isoformat() if e.end_time else None,
                "status": str(e.status),
                "user_count": e.user_count,
            }
            for e in events
        ]}

    async def _action_event_create(cmd: dict) -> dict:
        from datetime import datetime, timezone

        def _aware(value):
            """Parse an ISO timestamp; a bare one is UTC (discord.py refuses
            naive datetimes -- same rule as `discli event create`)."""
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed

        guild_id = cmd.get("guild_id")
        if not guild_id:
            return {"error": "Missing 'guild_id'"}
        guild = await resolve_guild_by_id(guild_id)
        if not guild:
            return {"error": f"Server not found: {guild_id}"}
        name = cmd.get("name")
        start_time = cmd.get("start_time")
        if not name or not start_time:
            return {"error": "Missing 'name' or 'start_time'"}
        try:
            # privacy_level is required (50035 without it); guild_only is the only level discord.py offers.
            kwargs = {
                "name": name,
                "start_time": _aware(start_time),
                "privacy_level": discord.PrivacyLevel.guild_only,
            }
        except ValueError:
            return {"error": f"Invalid start_time format: {start_time}"}
        if "description" in cmd:
            kwargs["description"] = cmd["description"]
        if "end_time" in cmd:
            try:
                kwargs["end_time"] = _aware(cmd["end_time"])
            except ValueError:
                return {"error": f"Invalid end_time format: {cmd['end_time']}"}
        if "location" in cmd:
            kwargs["location"] = cmd["location"]
            kwargs["entity_type"] = discord.EntityType.external
        elif "channel_id" in cmd:
            ch = await resolve_channel_by_id(cmd["channel_id"])
            kwargs["channel"] = ch
            kwargs["entity_type"] = discord.EntityType.voice
        else:
            return {"error": "Specify 'location' or 'channel_id'"}
        event = await guild.create_scheduled_event(**kwargs)
        return {"ok": True, "event_id": str(event.id), "name": event.name}


    def _resolve_voice_guild_id(cmd: dict) -> str | int | None:
        """Return a guild_id for voice actions.

        Accepts either a ``guild_id`` directly, or a ``channel_id`` which is
        resolved to the guild owning that voice channel. The agent-facing docs
        use ``channel_id`` everywhere, so this lets callers omit guild_id.
        """
        gid = cmd.get("guild_id")
        if gid:
            return gid
        channel_id = cmd.get("channel_id")
        if channel_id is None:
            return None
        try:
            ch = client.get_channel(int(channel_id))
        except (TypeError, ValueError):
            return None
        if ch is None or not hasattr(ch, "guild"):
            return None
        return ch.guild.id

    async def _action_voice_connect(cmd: dict) -> dict:
        engine = _get_voice_engine()
        channel_id = cmd.get("channel_id")
        ch = client.get_channel(int(channel_id))
        if not ch or not isinstance(ch, discord.VoiceChannel):
            return {"error": f"Voice channel {channel_id} not found"}
        await engine.connect(ch)
        return {"ok": True, "channel_id": channel_id, "guild_id": str(ch.guild.id)}

    async def _action_voice_disconnect(cmd: dict) -> dict:
        engine = _get_voice_engine()
        guild_id = _resolve_voice_guild_id(cmd)
        if guild_id is None:
            return {"error": "Provide 'channel_id' or 'guild_id'"}
        await engine.disconnect(guild_id)
        return {"ok": True}

    async def _action_voice_move(cmd: dict) -> dict:
        engine = _get_voice_engine()
        channel_id = cmd.get("channel_id")
        ch = client.get_channel(int(channel_id))
        if not ch or not isinstance(ch, discord.VoiceChannel):
            return {"error": f"Voice channel {channel_id} not found"}
        await engine.move(ch)
        return {"ok": True, "channel_id": channel_id}

    async def _action_voice_speak(cmd: dict) -> dict:
        engine = _get_voice_engine()
        guild_id = _resolve_voice_guild_id(cmd)
        if guild_id is None:
            return {"error": "Provide 'channel_id' or 'guild_id'"}
        # Per-call override: `tts` in the command swaps the provider for this and later speak calls.
        tts = cmd.get("tts")
        if tts and engine.config.get("tts_provider") != tts:
            engine.update_config({"tts_provider": tts})
            engine._tts = None
        await engine.speak(
            guild_id,
            cmd.get("text", ""),
            voice=cmd.get("voice", "default"),
            speed=cmd.get("speed", 1.0),
        )
        return {"ok": True}

    async def _action_voice_play(cmd: dict) -> dict:
        engine = _get_voice_engine()
        guild_id = _resolve_voice_guild_id(cmd)
        if guild_id is None:
            return {"error": "Provide 'channel_id' or 'guild_id'"}
        await engine.play(guild_id, cmd.get("source") or cmd.get("audio_url", ""))
        return {"ok": True}

    async def _action_voice_stop(cmd: dict) -> dict:
        engine = _get_voice_engine()
        guild_id = _resolve_voice_guild_id(cmd)
        if guild_id is None:
            return {"error": "Provide 'channel_id' or 'guild_id'"}
        engine.stop(guild_id)
        return {"ok": True}

    async def _action_voice_pause(cmd: dict) -> dict:
        engine = _get_voice_engine()
        guild_id = _resolve_voice_guild_id(cmd)
        if guild_id is None:
            return {"error": "Provide 'channel_id' or 'guild_id'"}
        engine.pause(guild_id)
        return {"ok": True}

    async def _action_voice_resume(cmd: dict) -> dict:
        engine = _get_voice_engine()
        guild_id = _resolve_voice_guild_id(cmd)
        if guild_id is None:
            return {"error": "Provide 'channel_id' or 'guild_id'"}
        engine.resume(guild_id)
        return {"ok": True}

    async def _action_voice_listen_start(cmd: dict) -> dict:
        engine = _get_voice_engine()
        guild_id = _resolve_voice_guild_id(cmd)
        if guild_id is None:
            return {"error": "Provide 'channel_id' or 'guild_id'"}
        stt = cmd.get("stt")
        if stt and engine.config.get("stt_provider") != stt:
            engine.update_config({"stt_provider": stt})
            engine._stt = None
        await engine.listen_start(guild_id)
        return {"ok": True}

    async def _action_voice_listen_stop(cmd: dict) -> dict:
        engine = _get_voice_engine()
        guild_id = _resolve_voice_guild_id(cmd)
        if guild_id is None:
            return {"error": "Provide 'channel_id' or 'guild_id'"}
        await engine.listen_stop(guild_id)
        return {"ok": True}

    async def _action_voice_status(cmd: dict) -> dict:
        engine = _get_voice_engine()
        return {"ok": True, "connections": engine.status()}

    async def _action_voice_where(cmd: dict) -> dict:
        """Find which voice channel a user is in. Does not require a voice connection."""
        user_id = cmd.get("user_id")
        guild_id = cmd.get("guild_id")
        if not user_id:
            return {"error": "Missing 'user_id'"}
        try:
            uid = int(user_id)
        except (TypeError, ValueError):
            return {"error": f"Invalid user_id: {user_id}"}

        guilds = [await resolve_guild_by_id(guild_id)] if guild_id else list(client.guilds)
        matches = []
        for guild in guilds:
            if guild is None:
                continue
            # discord.py 2.x removed Guild.voice_states; the cache is guild._voice_states (see `discli voice where`).
            vs = guild._voice_states.get(uid)
            if vs is None:
                continue
            member = guild.get_member(uid)
            ch = vs.channel
            matches.append({
                "user_id": str(uid),
                "user_name": str(member) if member else None,
                "guild_id": str(guild.id),
                "guild_name": guild.name,
                "channel_id": str(ch.id) if ch else None,
                "channel_name": ch.name if ch else None,
                "self_mute": vs.self_mute,
                "self_deaf": vs.self_deaf,
                "mute": vs.mute,
                "deaf": vs.deaf,
            })
        return {"ok": True, "matches": matches}

    async def _action_voice_members(cmd: dict) -> dict:
        """List members currently in a voice channel. Does not require a voice connection."""
        channel_id = cmd.get("channel_id")
        if not channel_id:
            return {"error": "Missing 'channel_id'"}
        ch = client.get_channel(int(channel_id))
        if not ch or not isinstance(ch, discord.VoiceChannel):
            return {"error": f"Voice channel {channel_id} not found"}
        members = []
        for member in ch.members:
            vs = member.voice
            members.append({
                "user_id": str(member.id),
                "user_name": str(member),
                "display_name": member.display_name,
                "self_mute": vs.self_mute if vs else False,
                "self_deaf": vs.self_deaf if vs else False,
                "mute": vs.mute if vs else False,
                "deaf": vs.deaf if vs else False,
            })
        return {
            "ok": True,
            "channel_id": str(ch.id),
            "channel_name": ch.name,
            "guild_id": str(ch.guild.id),
            "count": len(members),
            "members": members,
        }

    async def _action_voice_set_config(cmd: dict) -> dict:
        engine = _get_voice_engine()
        # Accept the legacy {"config": {...}} and flat keys (tts, stt, speed, ...), as the docs and examples send.
        updates = dict(cmd.get("config") or {})
        flat_keys = {
            "tts": "tts_provider",
            "stt": "stt_provider",
            "tts_voice": "tts_voice",
            "vad_enabled": "vad_enabled",
            "playback_volume": "playback_volume",
            "speed": "tts_speed",
        }
        for src, dst in flat_keys.items():
            if src in cmd and cmd[src] is not None:
                updates[dst] = cmd[src]
        engine.update_config(updates)
        return {"ok": True, "config": engine.config}


    async def _action_workflow_start(cmd: dict) -> dict:
        engine = _get_interact_engine()
        from discli.interact_engine import WorkflowDefinition, WorkflowStep

        channel_id = cmd.get("channel_id")
        user_id = cmd.get("user_id")
        raw = cmd.get("workflow", {})

        ch = await resolve_channel_by_id(channel_id)
        if not ch:
            return {"error": f"Channel {channel_id} not found"}

        steps = [
            WorkflowStep(
                step_id=s["step_id"],
                step_type=s["step_type"],
                content=s.get("content", ""),
                components=s.get("components", []),
                fields=s.get("fields", []),
                next=s.get("next"),
                timeout=s.get("timeout", 300),
            )
            for s in raw.get("steps", [])
        ]
        wf_def = WorkflowDefinition(
            workflow_id=raw.get("workflow_id", str(uuid.uuid4())),
            steps=steps,
        )
        key = await engine.workflow_start(ch, user_id, wf_def)
        return {"ok": True, "workflow_key": key}

    async def _action_workflow_cancel(cmd: dict) -> dict:
        engine = _get_interact_engine()
        cancelled = engine.workflow_cancel(cmd.get("user_id"), cmd.get("workflow_id"))
        return {"ok": True, "cancelled": cancelled}

    async def _action_dashboard_create(cmd: dict) -> dict:
        engine = _get_interact_engine()
        from discli.interact_engine import DashboardDefinition, DashboardPage

        channel_id = cmd.get("channel_id")
        ch = await resolve_channel_by_id(channel_id)
        if not ch:
            return {"error": f"Channel {channel_id} not found"}

        raw = cmd.get("dashboard", {})
        pages = [
            DashboardPage(embed=p.get("embed", {}), components=p.get("components", []))
            for p in raw.get("pages", [])
        ]
        dash_def = DashboardDefinition(
            dashboard_id=raw.get("dashboard_id", str(uuid.uuid4())),
            pages=pages,
            refresh_interval=raw.get("refresh_interval", 0),
        )
        dash_id = await engine.dashboard_create(ch, dash_def)
        return {"ok": True, "dashboard_id": dash_id}

    async def _action_dashboard_update(cmd: dict) -> dict:
        engine = _get_interact_engine()
        ch = await resolve_channel_by_id(cmd.get("channel_id"))
        if not ch:
            return {"error": f"Channel {cmd.get('channel_id')} not found"}
        await engine.dashboard_update(cmd.get("dashboard_id"), cmd.get("updates", {}), ch)
        return {"ok": True}

    async def _action_dashboard_delete(cmd: dict) -> dict:
        engine = _get_interact_engine()
        ch = await resolve_channel_by_id(cmd.get("channel_id"))
        if not ch:
            return {"error": f"Channel {cmd.get('channel_id')} not found"}
        await engine.dashboard_delete(cmd.get("dashboard_id"), ch)
        return {"ok": True}


    _actions: dict[str, callable] = {
        "send": _action_send,
        "reply": _action_reply,
        "edit": _action_edit,
        "delete": _action_delete,
        "message_list": _action_message_list,
        "message_get": _action_message_get,
        "message_search": _action_message_search,
        "message_pin": _action_message_pin,
        "message_unpin": _action_message_unpin,
        "message_bulk_delete": _action_message_bulk_delete,
        "stream_start": _handle_stream_start,
        "stream_chunk": _handle_stream_chunk,
        "stream_end": _handle_stream_end,
        "interaction_followup": _action_interaction_followup,
        "interaction_respond": _action_interaction_respond,
        "interaction_edit": _action_interaction_edit,
        "modal_send": _action_modal_send,
        "typing_start": _action_typing_start,
        "typing_stop": _action_typing_stop,
        "presence": _action_presence_set,
        "reaction_add": _action_reaction_add,
        "reaction_remove": _action_reaction_remove,
        "reaction_users": _action_reaction_users,
        "thread_create": _action_thread_create,
        "thread_send": _action_thread_send,
        "thread_list": _action_thread_list,
        "thread_archive": _action_thread_archive,
        "thread_rename": _action_thread_rename,
        "thread_add_member": _action_thread_add_member,
        "thread_remove_member": _action_thread_remove_member,
        "poll_send": _action_poll_send,
        "poll_results": _action_poll_results,
        "poll_end": _action_poll_end,
        "channel_list": _action_channel_list,
        "channel_create": _action_channel_create,
        "channel_info": _action_channel_info,
        "channel_edit": _action_channel_edit,
        "channel_set_permissions": _action_channel_set_permissions,
        "forum_post": _action_forum_post,
        "dm_send": _action_dm_send,
        "member_list": _action_member_list,
        "member_info": _action_member_info,
        "member_timeout": _action_member_timeout,
        "role_list": _action_role_list,
        "role_assign": _action_role_assign,
        "role_remove": _action_role_remove,
        "role_edit": _action_role_edit,
        "webhook_list": _action_webhook_list,
        "webhook_create": _action_webhook_create,
        "webhook_delete": _action_webhook_delete,
        "event_list": _action_event_list,
        "event_create": _action_event_create,
        "server_list": _action_server_list,
        "server_info": _action_server_info,
        "voice_connect": _action_voice_connect,
        "voice_disconnect": _action_voice_disconnect,
        "voice_move": _action_voice_move,
        "voice_speak": _action_voice_speak,
        "voice_play": _action_voice_play,
        "voice_stop": _action_voice_stop,
        "voice_pause": _action_voice_pause,
        "voice_resume": _action_voice_resume,
        "voice_listen_start": _action_voice_listen_start,
        "voice_listen_stop": _action_voice_listen_stop,
        "voice_status": _action_voice_status,
        "voice_where": _action_voice_where,
        "voice_members": _action_voice_members,
        "voice_set_config": _action_voice_set_config,
        "workflow_start": _action_workflow_start,
        "workflow_cancel": _action_workflow_cancel,
        "dashboard_create": _action_dashboard_create,
        "dashboard_update": _action_dashboard_update,
        "dashboard_delete": _action_dashboard_delete,
    }

    async def _dispatch(cmd: dict) -> dict:
        action = cmd.get("action")
        if not action:
            return {"error": "Missing 'action' field"}

        handler = _actions.get(action)
        if not handler:
            return {"error": f"Unknown action: {action}"}

        refusal = _refusal(action)
        if refusal:
            return {"error": refusal}

        try:
            result = handler(cmd)
            if hasattr(result, "__await__"):
                return await result
            return result
        except Exception as e:
            return {"error": str(e)}


    async def run_client():
        try:
            await client.start(token, reconnect=True)
        finally:
            if not client.is_closed():
                await client.close()

    try:
        asyncio.run(run_client())
    except KeyboardInterrupt:
        emit({"event": "shutdown"})
    except discord.PrivilegedIntentsRequired:
        emit({
            "event": "error",
            "message": (
                "Fatal: Discord rejected a privileged intent required by the selected events. "
                "Message events require Message Content; member events require Server Members."
            ),
        })
    except Exception as e:
        emit({"event": "error", "message": f"Fatal: {friendly_message(e)}"})
