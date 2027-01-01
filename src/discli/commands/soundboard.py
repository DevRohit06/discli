import os

import click
import discord

from discli.client import run_rest
from discli.security import audit_log, confirm_destructive
from discli.utils import output, resolve_channel, resolve_guild

# Discord limits sounds to 512 KB and 5.2 s. Duration is not checked locally (it needs a decoder);
# Discord's 400 message is specific enough.
MAX_SOUND_BYTES = 512 * 1024
ALLOWED_SOUND_EXTENSIONS = {".mp3", ".ogg"}


@click.group("soundboard")
def soundboard_group():
    """List, upload, delete, and play soundboard sounds."""


def _serialize(sound) -> dict:
    emoji = None
    if getattr(sound, "emoji", None) is not None:
        emoji = str(sound.emoji)
    return {
        "id": str(sound.id),
        "name": sound.name,
        "volume": sound.volume,
        "emoji": emoji,
        "available": sound.available,
    }


async def _resolve_sound(guild, identifier: str):
    sounds = await guild.fetch_soundboard_sounds()
    matches = [s for s in sounds if str(s.id) == identifier]
    if not matches:
        matches = [s for s in sounds if s.name.casefold() == identifier.casefold()]
    if not matches:
        raise click.ClickException(f"Soundboard sound not found in {guild.name}: {identifier}")
    if len(matches) > 1:
        ids = ", ".join(str(s.id) for s in matches)
        raise click.ClickException(f"Multiple sounds match '{identifier}' (IDs: {ids}). Use an ID.")
    return matches[0]


@soundboard_group.command("list")
@click.argument("server")
@click.pass_context
def soundboard_list(ctx, server):
    """List soundboard sounds in a server."""

    def action(client):
        async def _action(client):
            guild = await resolve_guild(client, server)
            sounds = [_serialize(s) for s in await guild.fetch_soundboard_sounds()]
            plain_lines = [f"{s['name']} (ID: {s['id']}, volume: {s['volume']})" for s in sounds]
            output(ctx, sounds, plain_text="\n".join(plain_lines) if plain_lines else "No soundboard sounds.")
        return _action(client)

    run_rest(ctx, action)


@soundboard_group.command("upload")
@click.argument("server")
@click.argument("name")
@click.argument("sound_file", type=click.Path(exists=True, dir_okay=False))
@click.option("--volume", default=1.0, show_default=True, type=click.FloatRange(0.0, 1.0),
              help="Playback volume, 0 to 1.")
@click.option("--emoji", default=None, help="Unicode emoji shown with the sound.")
@click.option("--reason", default=None, help="Audit log reason.")
@click.pass_context
def soundboard_upload(ctx, server, name, sound_file, volume, emoji, reason):
    """Upload a soundboard sound from an MP3 or OGG file (max 512 KB, 5.2 seconds)."""
    if not 2 <= len(name) <= 32:
        raise click.ClickException("Sound names must be 2-32 characters.")
    ext = os.path.splitext(sound_file)[1].lower()
    if ext not in ALLOWED_SOUND_EXTENSIONS:
        raise click.ClickException("Soundboard sounds must be an .mp3 or .ogg file.")
    size = os.path.getsize(sound_file)
    if size > MAX_SOUND_BYTES:
        raise click.ClickException(f"Sounds must be 512 KB or smaller; {sound_file} is {size / 1024:.0f} KB.")
    with open(sound_file, "rb") as fh:
        payload = fh.read()

    def action(client):
        async def _action(client):
            guild = await resolve_guild(client, server)
            sound = await guild.create_soundboard_sound(
                name=name, sound=payload, volume=volume, emoji=emoji, reason=reason
            )
            data = _serialize(sound)
            audit_log("soundboard upload", {"server": server, "name": name, "id": data["id"]})
            output(ctx, data, plain_text=f"Uploaded sound {data['name']} (ID: {data['id']})")
        return _action(client)

    run_rest(ctx, action)


@soundboard_group.command("delete")
@click.argument("server")
@click.argument("sound")
@click.option("--reason", default=None, help="Audit log reason.")
@click.pass_context
def soundboard_delete(ctx, server, sound, reason):
    """Delete a soundboard sound by ID or name."""
    confirm_destructive("soundboard delete", f"{sound} from {server}")

    def action(client):
        async def _action(client):
            guild = await resolve_guild(client, server)
            target = await _resolve_sound(guild, sound)
            name = target.name
            await target.delete(reason=reason)
            audit_log("soundboard delete", {"server": server, "sound": name, "id": str(target.id)})
            output(ctx, {"sound": name, "deleted": True}, plain_text=f"Deleted sound {name}")
        return _action(client)

    run_rest(ctx, action)


@soundboard_group.command("play")
@click.argument("server")
@click.argument("voice_channel")
@click.argument("sound")
@click.option("--source-server", default=None,
              help="Server the sound comes from, when it is not this one (needs Use External Sounds).")
@click.pass_context
def soundboard_play(ctx, server, voice_channel, sound, source_server):
    """Play a soundboard sound in a voice channel.

    Discord only accepts this from a user connected to that voice channel, so
    the bot must already be in the channel. Discord's error is shown otherwise.
    """

    def action(client):
        async def _action(client):
            guild = await resolve_guild(client, server)
            channel = await resolve_channel(client, voice_channel)
            if not isinstance(channel, discord.VoiceChannel):
                raise click.ClickException(f"Not a voice channel: {voice_channel}")
            # The sound comes from the source server when given, else from this one.
            lookup_guild = guild
            payload = {}
            if source_server is not None:
                lookup_guild = await resolve_guild(client, source_server)
                payload["source_guild_id"] = str(lookup_guild.id)
            target = await _resolve_sound(lookup_guild, sound)
            sound_id = str(target.id)
            payload["sound_id"] = sound_id
            try:
                await client.http.send_soundboard_sound(channel.id, **payload)
            except discord.HTTPException as exc:
                if getattr(exc, "code", None) == 50168:
                    raise click.ClickException(
                        "The bot must be connected to that voice channel before it can play a sound. "
                        "Join it with the voice commands first (see `discli voice join`)."
                    )
                raise
            audit_log("soundboard play", {"server": server, "channel": str(channel.id), "sound": sound_id})
            output(ctx, {"channel_id": str(channel.id), "sound_id": sound_id, "played": True},
                   plain_text=f"Played sound in {channel.name}")
        return _action(client)

    run_rest(ctx, action)
