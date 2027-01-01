import click
from discord.http import Route

from discli.client import run_rest
from discli.security import audit_log
from discli.utils import output, resolve_guild


@click.group("bot")
def bot_group():
    """Show the bot's own identity and change its avatar and server nickname."""


@bot_group.command("whoami")
@click.pass_context
def bot_whoami(ctx):
    """Show the bot's user, its servers, and its permission bitfield in each."""

    def action(client):
        async def _action(client):
            me = await client.http.request(Route("GET", "/users/@me"))
            guilds_raw = await client.http.request(Route("GET", "/users/@me/guilds"))
            guilds = [
                {
                    "id": g["id"],
                    "name": g["name"],
                    "owner": bool(g.get("owner", False)),
                    "permissions": g.get("permissions"),
                }
                for g in guilds_raw or []
            ]
            data = {
                "id": me["id"],
                "username": me.get("username"),
                "global_name": me.get("global_name"),
                "bot": bool(me.get("bot", False)),
                "avatar": me.get("avatar"),
                "banner": me.get("banner"),
                "guilds": guilds,
            }
            plain_lines = [f"{data['username']} (ID: {data['id']})"]
            plain_lines += [
                f"{g['name']} (ID: {g['id']}, permissions: {g['permissions']})" for g in guilds
            ]
            output(ctx, data, plain_text="\n".join(plain_lines))
        return _action(client)

    run_rest(ctx, action)


@bot_group.group("identity")
def bot_identity():
    """Group for changing the bot's identity (see `bot identity set`)."""


@bot_identity.command("set")
@click.option("--avatar", "avatar_path", default=None, type=click.Path(exists=True, dir_okay=False),
              help="Image file for the bot's global avatar (PNG, JPEG, or GIF).")
@click.option("--server", default=None, help="Server to change the bot's nickname in.")
@click.option("--nick", default=None, help="Nickname for --server (up to 32 characters).")
@click.option("--clear-nick", is_flag=True, default=False, help="Clear the nickname in --server.")
@click.option("--reason", default=None, help="Audit log reason for the nickname change.")
@click.pass_context
def bot_identity_set(ctx, avatar_path, server, nick, clear_nick, reason):
    """Change the bot's avatar and/or its nickname in one server."""
    if (nick is not None or clear_nick) and server is None:
        raise click.ClickException("--nick and --clear-nick need --server.")
    if nick is not None and clear_nick:
        raise click.ClickException("Pass either --nick or --clear-nick, not both.")
    if nick is not None and len(nick) > 32:
        raise click.ClickException("Nicknames cannot exceed 32 characters.")
    if avatar_path is None and server is None:
        raise click.ClickException("Nothing to change: pass --avatar and/or --server with --nick.")
    avatar_bytes = None
    if avatar_path is not None:
        with open(avatar_path, "rb") as fh:
            avatar_bytes = fh.read()

    def action(client):
        async def _action(client):
            result = {}
            if avatar_bytes is not None:
                await client.user.edit(avatar=avatar_bytes)
                result["avatar_updated"] = True
                audit_log("bot identity avatar", {"file": avatar_path})
            if server is not None:
                guild = await resolve_guild(client, server)
                new_nick = None if clear_nick else nick
                if new_nick is None and not clear_nick:
                    raise click.ClickException("Provide --nick or --clear-nick with --server.")
                await client.http.edit_my_member(guild.id, nick=new_nick, reason=reason)
                result["server"] = guild.name
                result["nick"] = new_nick
                audit_log("bot identity nick", {"server": guild.name, "nick": new_nick})
            if "server" in result:
                plain = f"Set nickname in {result['server']} to {result['nick'] or '(cleared)'}"
            else:
                plain = ""
            if avatar_bytes is not None:
                plain = ("Updated avatar. " + plain).strip()
            output(ctx, result, plain_text=plain)
        return _action(client)

    run_rest(ctx, action)
