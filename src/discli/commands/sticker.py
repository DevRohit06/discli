import os

import click
import discord

from discli.client import run_rest
from discli.security import audit_log, confirm_destructive
from discli.utils import output, resolve_guild

# Discord rejects sticker files larger than 512 KB.
MAX_STICKER_BYTES = 512 * 1024


@click.group("sticker")
def sticker_group():
    """List, upload, and delete custom server stickers."""


def _serialize(sticker) -> dict:
    return {
        "id": str(sticker.id),
        "name": sticker.name,
        "description": sticker.description or None,
        "emoji": sticker.emoji,
        "format": sticker.format.name,
        "available": sticker.available,
        "url": sticker.url,
    }


async def _resolve_sticker(guild, identifier: str):
    """Resolve a guild sticker by ID or name."""
    stickers = await guild.fetch_stickers()
    matches = [s for s in stickers if str(s.id) == identifier]
    if not matches:
        matches = [s for s in stickers if s.name.casefold() == identifier.casefold()]
    if not matches:
        raise click.ClickException(f"Sticker not found in {guild.name}: {identifier}")
    if len(matches) > 1:
        ids = ", ".join(str(s.id) for s in matches)
        raise click.ClickException(
            f"Multiple stickers match '{identifier}' (IDs: {ids}). Use an ID."
        )
    return matches[0]


@sticker_group.command("list")
@click.argument("server")
@click.pass_context
def sticker_list(ctx, server):
    """List custom stickers in a server."""

    def action(client):
        async def _action(client):
            guild = await resolve_guild(client, server)
            stickers = [_serialize(s) for s in await guild.fetch_stickers()]
            plain_lines = [
                f"{s['name']} (ID: {s['id']}, {s['format']}, emoji: {s['emoji']})"
                for s in stickers
            ]
            output(ctx, stickers, plain_text="\n".join(plain_lines) if plain_lines else "No custom stickers.")
        return _action(client)

    run_rest(ctx, action)


@sticker_group.command("upload")
@click.argument("server")
@click.argument("name")
@click.argument("image", type=click.Path(exists=True, dir_okay=False))
@click.option("--emoji", default="⭐", show_default=True, help="Emoji tag that suggests the sticker.")
@click.option("--description", default=None, help="Sticker description (2-100 characters).")
@click.option("--reason", default=None, help="Audit log reason.")
@click.pass_context
def sticker_upload(ctx, server, name, image, emoji, description, reason):
    """Upload a sticker from a PNG, APNG, or Lottie JSON file.

    Needs the Create Expressions permission. Files must be 512 KB or smaller;
    names are 2-30 characters.
    """
    if not 2 <= len(name) <= 30:
        raise click.ClickException("Sticker names must be 2-30 characters.")
    if description is not None and not 2 <= len(description) <= 100:
        raise click.ClickException("Sticker descriptions must be 2-100 characters.")
    size = os.path.getsize(image)
    if size > MAX_STICKER_BYTES:
        raise click.ClickException(
            f"Stickers must be 512 KB or smaller; {image} is {size / 1024:.0f} KB."
        )

    def action(client):
        async def _action(client):
            guild = await resolve_guild(client, server)
            kwargs = {"name": name, "emoji": emoji, "file": discord.File(image), "reason": reason}
            if description is not None:
                kwargs["description"] = description
            sticker = await guild.create_sticker(**kwargs)
            data = _serialize(sticker)
            audit_log("sticker upload", {"server": server, "name": name, "id": data["id"]})
            output(ctx, data, plain_text=f"Uploaded sticker {data['name']} (ID: {data['id']})")
        return _action(client)

    run_rest(ctx, action)


@sticker_group.command("delete")
@click.argument("server")
@click.argument("sticker")
@click.option("--reason", default=None, help="Audit log reason.")
@click.pass_context
def sticker_delete(ctx, server, sticker, reason):
    """Delete a custom sticker by ID or name."""
    confirm_destructive("sticker delete", f"{sticker} from {server}")

    def action(client):
        async def _action(client):
            guild = await resolve_guild(client, server)
            target = await _resolve_sticker(guild, sticker)
            name = target.name
            await target.delete(reason=reason)
            audit_log("sticker delete", {"server": server, "sticker": name, "id": str(target.id)})
            output(ctx, {"sticker": name, "deleted": True}, plain_text=f"Deleted sticker {name}")
        return _action(client)

    run_rest(ctx, action)
