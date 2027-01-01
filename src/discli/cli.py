import os
import sys

import click

from discli import __version__
from discli.config import load_config
from discli.errors import debug_enabled, describe_unexpected
from discli.commands.automod import automod_group
from discli.commands.channel import channel_group
from discli.commands.config_cmd import config_group
from discli.commands.dm import dm_group
from discli.commands.emoji import emoji_group
from discli.commands.invite import invite_group
from discli.commands.listen import listen_cmd
from discli.commands.member import member_group
from discli.commands.message import message_group
from discli.commands.reaction import reaction_group
from discli.commands.role import role_group
from discli.commands.schedule import schedule_group
from discli.commands.server import server_group
from discli.commands.poll import poll_group
from discli.commands.thread import thread_group
from discli.commands.typing_cmd import typing_cmd
from discli.commands.serve import serve_cmd
from discli.commands.webhook import webhook_group
from discli.commands.event import event_group
from discli.commands.voice import voice_group
from discli.commands.interact import interact_group
from discli.commands.doctor import doctor_cmd
from discli.commands.setup import setup_cmd
from discli.commands.sticker import sticker_group
from discli.commands.soundboard import soundboard_group
from discli.commands.bot import bot_group


def _force_utf8_output() -> None:
    """Make stdout/stderr able to carry Discord content.

    Windows consoles default to a legacy code page -- cp1252 here -- and so
    does a redirected pipe. Emoji are ordinary in Discord channel names, so
    `discli channel list` on such a console dies with UnicodeEncodeError, and
    `--json` piped to a file writes the wrong bytes. UTF-8 is correct for both
    a file and a parser; errors="replace" means a console that still cannot
    render a glyph shows "?" rather than taking the command down with it.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
            # Line-buffer so listen, serve, and schedule output reaches pipes as it happens.
            if stream is sys.stdout:
                reconfigure(line_buffering=True)
        except (ValueError, OSError, AttributeError):
            # Some wrapped streams (pytest, CI) cannot be reconfigured; leave them alone.
            pass


GLOBAL_OPTION_NAMES = {"--yes", "-y", "--json", "--token", "--profile"}


class DiscliGroup(click.Group):
    """Root group that keeps unexpected failures out of the user's terminal.

    Every command runs through this ``invoke``. Click's own control-flow errors
    (usage errors, ``--help``, aborts) pass through unchanged. Anything else
    becomes a one-line message, unless ``DISCLI_DEBUG=1`` is set.
    """

    def invoke(self, ctx):
        try:
            return super().invoke(ctx)
        except click.NoSuchOption as exc:
            # Global options go before the command name; say where they belong.
            if exc.option_name in GLOBAL_OPTION_NAMES:
                flag = "-y" if exc.option_name == "-y" else exc.option_name
                raise click.ClickException(
                    f"{flag} must come before the command name, for example: "
                    f"discli {flag} <command> ..."
                ) from exc
            raise
        except (click.ClickException, click.exceptions.Exit, click.Abort):
            raise
        except KeyboardInterrupt:
            click.echo("Cancelled.", err=True)
            raise SystemExit(130)
        except BrokenPipeError:
            # Output was piped into a command that exited early (for example `| head`).
            try:
                devnull = os.open(os.devnull, os.O_WRONLY)
                os.dup2(devnull, sys.stdout.fileno())
            except (OSError, ValueError):
                pass
            raise SystemExit(0)
        except Exception as exc:
            if debug_enabled():
                raise
            raise click.ClickException(describe_unexpected(exc)) from exc


@click.group(cls=DiscliGroup, context_settings={"help_option_names": ["-h", "--help"]})
@click.version_option(
    __version__,
    "-V",
    "--version",
    package_name="discord-cli-agent",
    prog_name="discli",
    message="%(prog)s version %(version)s",
)
@click.option("--token", envvar="DISCORD_BOT_TOKEN", default=None, help="Discord bot token.")
@click.option("--json", "use_json", is_flag=True, default=False, help="Output as JSON.")
@click.option("--yes", "-y", is_flag=True, default=False, help="Skip confirmation prompts for destructive actions.")
@click.option("--profile", envvar="DISCLI_PROFILE", default=None,
              type=click.Choice(["full", "chat", "readonly", "moderation"]),
              help="Override permission profile for this invocation.")
@click.pass_context
def main(ctx, token, use_json, yes, profile):
    """discli — Discord CLI for AI agents."""
    _force_utf8_output()
    ctx.ensure_object(dict)
    if token is None:
        config = load_config()
        token = config.get("token")
        if not token:
            token = os.environ.get("DISCORD_TOKEN")
    ctx.obj["token"] = token
    ctx.obj["use_json"] = use_json
    ctx.obj["yes"] = yes
    ctx.obj["profile"] = profile


main.add_command(automod_group)
main.add_command(channel_group)
main.add_command(config_group)
main.add_command(dm_group)
main.add_command(emoji_group)
main.add_command(sticker_group)
main.add_command(soundboard_group)
main.add_command(bot_group)
main.add_command(invite_group)
main.add_command(listen_cmd)
main.add_command(member_group)
main.add_command(message_group)
main.add_command(reaction_group)
main.add_command(role_group)
main.add_command(schedule_group)
main.add_command(server_group)
main.add_command(poll_group)
main.add_command(thread_group)
main.add_command(typing_cmd)
main.add_command(serve_cmd)
main.add_command(webhook_group)
main.add_command(event_group)
main.add_command(voice_group)
main.add_command(interact_group)
main.add_command(doctor_cmd)
main.add_command(setup_cmd)


@click.group("permission")
def permission_group():
    """Manage permission profiles for command access control."""


@permission_group.command("show")
@click.pass_context
def permission_show(ctx):
    """Show the active permission profile."""
    from discli.client import enforce_profile
    enforce_profile(click.get_current_context())

    import json as json_mod
    from discli.security import get_active_profile, get_active_profile_name

    active = get_active_profile_name()
    profile = get_active_profile()
    use_json = ctx.obj.get("use_json", False)
    result = {"active_profile": active, **profile}

    if use_json:
        click.echo(json_mod.dumps(result, indent=2))
    else:
        click.echo(f"Active profile: {active}")
        click.echo(f"Description: {profile.get('description', 'N/A')}")
        click.echo(f"Allowed: {', '.join(profile.get('allowed', []))}")
        click.echo(f"Denied: {', '.join(profile.get('denied', []))}")


@permission_group.command("set")
@click.argument("profile", type=click.Choice(["full", "chat", "readonly", "moderation"]))
def permission_set(profile):
    """Set the active permission profile.

    Recovery: `permission set` is denied by any profile other than full, so a
    restricted profile cannot raise itself. To restore full access from a
    restricted profile, a human edits ~/.discli/permissions.json and sets
    "active_profile" to "full" (or removes the file).
    """
    from discli.client import enforce_profile
    enforce_profile(click.get_current_context())
    from discli.security import set_active_profile, DEFAULT_PROFILES
    set_active_profile(profile)
    desc = DEFAULT_PROFILES.get(profile, {}).get("description", "")
    click.echo(f"Permission profile set to: {profile} ({desc})")


@permission_group.command("profiles")
@click.pass_context
def permission_profiles(ctx):
    """List available permission profiles."""
    from discli.client import enforce_profile
    enforce_profile(click.get_current_context())

    import json as json_mod
    from discli.security import DEFAULT_PROFILES

    use_json = ctx.obj.get("use_json", False)
    if use_json:
        click.echo(json_mod.dumps(DEFAULT_PROFILES, indent=2))
    else:
        for name, profile in DEFAULT_PROFILES.items():
            click.echo(f"  {name}: {profile['description']}")


main.add_command(permission_group)


@click.group("audit")
def audit_group():
    """View the audit log."""


@audit_group.command("show")
@click.option("--limit", default=20, help="Number of entries to show.")
@click.pass_context
def audit_show(ctx, limit):
    """Show recent audit log entries."""
    from discli.client import enforce_profile
    enforce_profile(click.get_current_context())

    import json as json_mod

    from discli.security import AUDIT_LOG_PATH

    if not AUDIT_LOG_PATH.exists():
        click.echo("No audit log entries.")
        return

    entries = []
    for line in AUDIT_LOG_PATH.read_text().strip().split("\n")[-limit:]:
        try:
            entry = json_mod.loads(line)
        except json_mod.JSONDecodeError:
            # Skip damaged lines instead of failing.
            continue
        if isinstance(entry, dict):
            entries.append(entry)

    use_json = ctx.obj.get("use_json", False)
    if use_json:
        click.echo(json_mod.dumps(entries, indent=2))
    else:
        for e in entries:
            ts = str(e.get("timestamp", ""))[:19].replace("T", " ")
            user = f" (by {e['user']})" if e.get("user") else ""
            click.echo(f"[{ts}] {e.get('command', '?')} {e.get('result', '')}{user}")


@audit_group.command("search")
@click.argument("query", required=False)
@click.option("--command", "command_filter", default=None, help="Only entries whose command contains this text (e.g. 'member').")
@click.option("--user", default=None, help="Only entries performed by this user.")
@click.option("--limit", default=50, type=int, help="Max matching entries to show.")
@click.pass_context
def audit_search(ctx, query, command_filter, user, limit):
    """Search the local audit log by text or filters.

    This searches `discli audit`'s record of what this CLI did. For Discord's
    own log of who did what in a server, use `discli server audit-log`.
    """
    from discli.client import enforce_profile
    enforce_profile(click.get_current_context())

    import json as json_mod
    from discli.security import AUDIT_LOG_PATH

    if not query and not command_filter and not user:
        raise click.ClickException("Give a query or at least one filter; see --help.")
    if limit < 1:
        raise click.ClickException("--limit must be >= 1.")

    if not AUDIT_LOG_PATH.exists():
        click.echo("No audit log entries.")
        return

    matches = []
    needles = []
    if query:
        needles.append(query.casefold())
    for line in AUDIT_LOG_PATH.read_text().splitlines():
        if not line.strip():
            continue
        try:
            entry = json_mod.loads(line)
        except json_mod.JSONDecodeError:
            # Damaged lines cannot match, but must not stop the search.
            continue
        if command_filter and command_filter.casefold() not in str(entry.get("command", "")).casefold():
            continue
        if user and user.casefold() not in str(entry.get("user", "")).casefold():
            continue
        if needles:
            haystack = json_mod.dumps(entry, default=str).casefold()
            if not all(needle in haystack for needle in needles):
                continue
        matches.append(entry)

    matches = matches[-limit:]

    use_json = ctx.obj.get("use_json", False)
    if use_json:
        click.echo(json_mod.dumps(matches, indent=2))
        return
    if not matches:
        click.echo("No matching audit log entries.")
        return
    for e in matches:
        ts = e.get("timestamp", "")[:19].replace("T", " ")
        args_text = json_mod.dumps(e.get("args", {}), default=str)
        acting = f" (by {e['user']})" if e.get("user") else ""
        click.echo(f"[{ts}] {e.get('command', '?')} {args_text}{acting}")


@audit_group.command("clear")
def audit_clear():
    """Clear the audit log."""
    from discli.client import enforce_profile
    enforce_profile(click.get_current_context())
    from discli.security import AUDIT_LOG_PATH, audit_log, confirm_destructive

    # Destructive: removes the record of earlier commands.
    confirm_destructive("audit clear", "local audit log")
    if AUDIT_LOG_PATH.exists():
        AUDIT_LOG_PATH.unlink()
    # Leave a trace of the clear itself in the fresh log.
    audit_log("audit clear", {"cleared": True}, result="ok")
    click.echo("Audit log cleared.")


main.add_command(audit_group)
