import click
import discord

from discli.client import run_rest
from discli.security import audit_log, confirm_destructive, rate_limiter
from discli.utils import output, resolve_guild, resolve_member


@click.group("member")
def member_group():
    """List, search, inspect, kick, ban, prune, and unban members."""


def _guild_tag(member) -> str | None:
    """Return the member's primary server tag (Guild Tags), if they show one.

    Read defensively: the attribute is absent on older discord.py releases and
    None for members who have not set a tag.
    """
    primary = getattr(member, "primary_guild", None)
    if primary is None or not getattr(primary, "identity_enabled", True):
        return None
    tag = getattr(primary, "tag", None)
    return tag or None


@member_group.command("list")
@click.argument("server")
@click.option("--limit", default=50, help="Max members to list.")
@click.option(
    "--roles",
    "show_roles",
    is_flag=True,
    default=False,
    help="Include each member's roles and sort the list by role hierarchy.",
)
@click.pass_context
def member_list(ctx, server, limit, show_roles):
    """List members of a server."""

    def action(client):
        async def _action(client):
            guild = await resolve_guild(client, server)
            role_names: dict[int, str] = {}
            role_positions: dict[int, int] = {}
            if show_roles:
                # fetch_roles() does not fill the role cache, so index names here and match raw role IDs.
                # @everyone is skipped, as in `member info`.
                for role in await guild.fetch_roles():
                    if role.name == "@everyone":
                        continue
                    role_names[role.id] = role.name
                    role_positions[role.id] = role.position

            members = []
            fetched_members = [m async for m in guild.fetch_members(limit=limit)]
            for m in fetched_members:
                entry = {
                    "id": str(m.id),
                    "name": str(m),
                    "global_name": m.global_name,
                    "display_name": m.display_name,
                    "nick": m.nick,
                    "bot": m.bot,
                }
                if show_roles:
                    role_ids = [
                        rid for rid in getattr(m, "_roles", ()) if rid in role_names
                    ]
                    ordered = sorted(role_ids, key=lambda rid: role_positions[rid], reverse=True)
                    entry["roles"] = [role_names[rid] for rid in ordered]
                    entry["top_role"] = entry["roles"][0] if entry["roles"] else None
                    # Sort: highest role first, then name. Fetch order is kept unless --roles asks for hierarchy.
                    entry["_sort"] = (
                        -max((role_positions[rid] for rid in ordered), default=-1),
                        entry["name"].casefold(),
                    )
                members.append(entry)

            if show_roles:
                members.sort(key=lambda m: m["_sort"])
                for m in members:
                    del m["_sort"]

            plain_lines = []
            for m in members:
                parts = [m["name"]]
                if show_roles:
                    roles = ", ".join(m["roles"]) if m["roles"] else "no roles"
                    parts.append(f"(roles: {roles})")
                if m["bot"]:
                    parts.append("(bot)")
                if m["nick"]:
                    parts.append(f"aka {m['nick']}")
                plain_lines.append(" ".join(parts))
            output(ctx, members, plain_text="\n".join(plain_lines) if plain_lines else "No members found.")
        return _action(client)

    run_rest(ctx, action)


@member_group.command("info")
@click.argument("server")
@click.argument("member")
@click.pass_context
def member_info(ctx, server, member):
    """Show member details."""

    def action(client):
        async def _action(client):
            guild = await resolve_guild(client, server)
            m = await resolve_member(guild, member)
            data = {
                "id": str(m.id),
                "name": str(m),
                "global_name": m.global_name,
                "display_name": m.display_name,
                "nick": m.nick,
                "bot": m.bot,
                "roles": [r.name for r in m.roles if r.name != "@everyone"],
                "joined_at": m.joined_at.isoformat() if m.joined_at else None,
                "guild_tag": _guild_tag(m),
            }
            plain_lines = [f"{k}: {v}" for k, v in data.items() if v is not None]
            output(ctx, data, plain_text="\n".join(plain_lines))
        return _action(client)

    run_rest(ctx, action)


@member_group.command("kick")
@click.argument("server")
@click.argument("member")
@click.option("--reason", default=None, help="Reason for kick.")
@click.option("--triggered-by", default=None, help="User ID who triggered this action (for permission check).")
@click.pass_context
def member_kick(ctx, server, member, reason, triggered_by):
    """Kick a member from the server."""
    confirm_destructive("member kick", f"{member} from {server}")

    def action(client):
        async def _action(client):
            rate_limiter.wait()
            guild = await resolve_guild(client, server)
            if triggered_by:
                from discli.security import check_user_permission
                await check_user_permission(guild, int(triggered_by), "kick")
            m = await resolve_member(guild, member)
            name = str(m)
            await m.kick(reason=reason)
            audit_log("member kick", {"server": server, "member": name, "reason": reason}, user=triggered_by or "")
            output(ctx, {"member": name, "kicked": True}, plain_text=f"Kicked {name}")
        return _action(client)

    run_rest(ctx, action)


@member_group.command("ban")
@click.argument("server")
@click.argument("member")
@click.option("--reason", default=None, help="Reason for ban.")
@click.option("--triggered-by", default=None, help="User ID who triggered this action (for permission check).")
@click.pass_context
def member_ban(ctx, server, member, reason, triggered_by):
    """Ban a member from the server."""
    confirm_destructive("member ban", f"{member} from {server}")

    def action(client):
        async def _action(client):
            rate_limiter.wait()
            guild = await resolve_guild(client, server)
            if triggered_by:
                from discli.security import check_user_permission
                await check_user_permission(guild, int(triggered_by), "ban")
            m = await resolve_member(guild, member)
            name = str(m)
            await m.ban(reason=reason)
            audit_log("member ban", {"server": server, "member": name, "reason": reason}, user=triggered_by or "")
            output(ctx, {"member": name, "banned": True}, plain_text=f"Banned {name}")
        return _action(client)

    run_rest(ctx, action)


@member_group.command("unban")
@click.argument("server")
@click.argument("member")
@click.option("--triggered-by", default=None, help="User ID who triggered this action (for permission check).")
@click.pass_context
def member_unban(ctx, server, member, triggered_by):
    """Unban a member from the server."""
    confirm_destructive("member unban", f"{member} from {server}")

    def action(client):
        async def _action(client):
            rate_limiter.wait()
            guild = await resolve_guild(client, server)
            if triggered_by:
                from discli.security import check_user_permission
                await check_user_permission(guild, int(triggered_by), "ban")
            bans = [b async for b in guild.bans()]
            target = None
            for ban_entry in bans:
                u = ban_entry.user
                if str(u.id) == member or str(u).lower() == member.lower():
                    target = u
                    break
            if not target:
                raise click.ClickException(f"Banned user not found: {member}")
            await guild.unban(target)
            audit_log("member unban", {"server": server, "member": str(target)}, user=triggered_by or "")
            output(ctx, {"member": str(target), "unbanned": True}, plain_text=f"Unbanned {target}")
        return _action(client)

    run_rest(ctx, action)


@member_group.command("timeout")
@click.argument("server")
@click.argument("member")
@click.argument("duration", type=int)
@click.option("--reason", default=None, help="Reason for timeout.")
@click.option("--triggered-by", default=None, help="User ID who triggered this action.")
@click.pass_context
def member_timeout(ctx, server, member, duration, reason, triggered_by):
    """Timeout a member for N seconds (max 2419200 = 28 days). Use 0 to remove timeout."""
    confirm_destructive("member timeout", f"{member} in {server} for {duration}s")

    def action(client):
        async def _action(client):
            from datetime import timedelta
            rate_limiter.wait()
            guild = await resolve_guild(client, server)
            if triggered_by:
                from discli.security import check_user_permission
                await check_user_permission(guild, int(triggered_by), "moderate_members")
            m = await resolve_member(guild, member)
            if duration < 0:
                raise click.ClickException("Duration must be >= 0")
            if duration > 2419200:
                raise click.ClickException("Duration cannot exceed 2419200 seconds (28 days)")
            name = str(m)
            if duration == 0:
                await m.timeout(None, reason=reason)
                audit_log("member timeout_remove", {"server": server, "member": name}, user=triggered_by or "")
                output(ctx, {"member": name, "timeout_removed": True}, plain_text=f"Removed timeout from {name}")
            else:
                await m.timeout(timedelta(seconds=duration), reason=reason)
                audit_log("member timeout", {"server": server, "member": name, "duration": duration, "reason": reason}, user=triggered_by or "")
                output(ctx, {"member": name, "timeout_seconds": duration}, plain_text=f"Timed out {name} for {duration}s")
        return _action(client)

    run_rest(ctx, action)


@member_group.command("nick")
@click.argument("server")
@click.argument("member")
@click.argument("nickname", required=False)
@click.option("--clear", "clear_nick", is_flag=True, default=False, help="Remove the nickname instead of setting one.")
@click.option("--reason", default=None, help="Audit log reason.")
@click.option("--triggered-by", default=None, help="User ID who triggered this action.")
@click.pass_context
def member_nick(ctx, server, member, nickname, clear_nick, reason, triggered_by):
    """Set or clear a member's server nickname."""
    if clear_nick and nickname is not None:
        raise click.ClickException("Pass either a nickname or --clear, not both.")
    if not clear_nick and nickname is None:
        raise click.ClickException("Provide a nickname, or use --clear to remove it.")
    if nickname is not None and len(nickname) > 32:
        raise click.ClickException("Nicknames cannot exceed 32 characters.")

    def action(client):
        async def _action(client):
            rate_limiter.wait()
            guild = await resolve_guild(client, server)
            if triggered_by:
                from discli.security import check_user_permission
                await check_user_permission(guild, int(triggered_by), "manage_roles")
            m = await resolve_member(guild, member)
            name = str(m)
            previous = m.nick
            new_nick = None if clear_nick else nickname
            await m.edit(nick=new_nick, reason=reason)
            audit_log(
                "member nick",
                {"server": server, "member": name, "from": previous, "to": new_nick},
                user=triggered_by or "",
            )
            data = {"member": name, "previous_nick": previous, "nick": new_nick}
            if new_nick is None:
                plain = f"Cleared nickname for {name}"
            else:
                plain = f"Set nickname for {name} to '{new_nick}'"
            output(ctx, data, plain_text=plain)
        return _action(client)

    run_rest(ctx, action)


# Discord accepts at most 200 user IDs per bulk-ban request.
MAX_BULK_BAN = 200
# Discord's message-deletion window on a ban is 0-7 days.
MAX_BAN_DELETE_DAYS = 7


@member_group.command("search")
@click.argument("server")
@click.argument("query")
@click.option("--limit", default=10, show_default=True, help="Max results (1-100).")
@click.pass_context
def member_search(ctx, server, query, limit):
    """Search members by username or nickname.

    Uses Discord's member search endpoint, which works without the Server
    Members privileged intent.
    """
    if not 1 <= limit <= 100:
        raise click.ClickException("--limit must be between 1 and 100.")

    def action(client):
        async def _action(client):
            guild = await resolve_guild(client, server)
            route = discord.http.Route("GET", "/guilds/{guild_id}/members/search", guild_id=guild.id)
            payload = await client.http.request(route, params={"query": query, "limit": str(limit)})
            results = []
            for entry in payload or []:
                user = entry.get("user", {})
                results.append({
                    "id": user.get("id"),
                    "name": user.get("username"),
                    "global_name": user.get("global_name"),
                    "display_name": entry.get("nick") or user.get("global_name") or user.get("username"),
                    "nick": entry.get("nick"),
                    "bot": bool(user.get("bot", False)),
                })
            plain_lines = []
            for r in results:
                line = f"{r['name']} (ID: {r['id']})"
                if r["nick"]:
                    line += f" aka {r['nick']}"
                plain_lines.append(line)
            output(ctx, results, plain_text="\n".join(plain_lines) if plain_lines else "No members found.")
        return _action(client)

    run_rest(ctx, action)


@member_group.command("bulk-ban")
@click.argument("server")
@click.argument("user_ids", nargs=-1, required=True)
@click.option("--delete-days", default=0, show_default=True, type=click.IntRange(0, MAX_BAN_DELETE_DAYS),
              help="Days of the banned users' recent messages to delete (0-7).")
@click.option("--reason", default=None, help="Reason for the bans.")
@click.option("--triggered-by", default=None, help="User ID who triggered this action (for permission check).")
@click.pass_context
def member_bulk_ban(ctx, server, user_ids, delete_days, reason, triggered_by):
    """Ban several users in one request, by user ID.

    Accepts up to 200 IDs. Users who are not in the server can be banned by ID.
    """
    if len(user_ids) > MAX_BULK_BAN:
        raise click.ClickException(f"bulk-ban accepts at most {MAX_BULK_BAN} user IDs per call.")
    try:
        ids = [int(u) for u in user_ids]
    except ValueError:
        raise click.ClickException("bulk-ban takes numeric user IDs only.")
    confirm_destructive("member bulk-ban", f"{len(ids)} users from {server}")

    def action(client):
        async def _action(client):
            rate_limiter.wait()
            guild = await resolve_guild(client, server)
            if triggered_by:
                from discli.security import check_user_permission
                await check_user_permission(guild, int(triggered_by), "ban")
            result = await guild.bulk_ban(
                [discord.Object(id=i) for i in ids],
                delete_message_seconds=delete_days * 86400,
                reason=reason,
            )
            banned = [str(u.id) for u in result.banned]
            failed = [str(u.id) for u in result.failed]
            audit_log(
                "member bulk-ban",
                {"server": server, "count": len(banned), "failed": len(failed), "reason": reason},
                user=triggered_by or "",
            )
            data = {"banned": banned, "failed": failed}
            plain = f"Banned {len(banned)} of {len(ids)} users"
            if failed:
                plain += f" (failed: {', '.join(failed)})"
            output(ctx, data, plain_text=plain)
        return _action(client)

    run_rest(ctx, action)


@member_group.command("prune")
@click.argument("server")
@click.option("--days", default=7, show_default=True, type=click.IntRange(1, 30),
              help="Remove members inactive for this many days (1-30).")
@click.option("--dry-run", is_flag=True, default=False, help="Only report how many members would be pruned.")
@click.option("--reason", default=None, help="Audit log reason.")
@click.option("--triggered-by", default=None, help="User ID who triggered this action (for permission check).")
@click.pass_context
def member_prune(ctx, server, days, dry_run, reason, triggered_by):
    """Kick members who have been inactive for N days (default 7).

    Use --dry-run first to see how many members would be removed.
    """
    if not dry_run:
        confirm_destructive("member prune", f"inactive members ({days}+ days) from {server}")

    def action(client):
        async def _action(client):
            rate_limiter.wait()
            guild = await resolve_guild(client, server)
            if triggered_by:
                from discli.security import check_user_permission
                await check_user_permission(guild, int(triggered_by), "kick")
            if dry_run:
                count = await guild.estimate_pruned_members(days=days)
                output(
                    ctx,
                    {"days": days, "would_prune": count, "dry_run": True},
                    plain_text=f"{count} members would be pruned (inactive {days}+ days)",
                )
                return
            count = await guild.prune_members(days=days, compute_prune_count=True, reason=reason)
            audit_log(
                "member prune",
                {"server": server, "days": days, "pruned": count, "reason": reason},
                user=triggered_by or "",
            )
            output(
                ctx,
                {"days": days, "pruned": count, "dry_run": False},
                plain_text=f"Pruned {count} members (inactive {days}+ days)",
            )
        return _action(client)

    run_rest(ctx, action)
