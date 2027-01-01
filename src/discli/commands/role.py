import click
import discord

from discli.client import run_rest
from discli.utils import output, resolve_guild, resolve_member, resolve_role


@click.group("role")
def role_group():
    """Manage server roles."""


@role_group.command("list")
@click.argument("server")
@click.option(
    "--with-member-counts",
    is_flag=True,
    default=False,
    help=(
        "Include per-role member counts. One extra request; needs Manage Roles "
        "but no privileged intent."
    ),
)
@click.pass_context
def role_list(ctx, server, with_member_counts):
    """List roles in a server."""

    def action(client):
        async def _action(client):
            guild = await resolve_guild(client, server)
            fetched_roles = await guild.fetch_roles()
            member_counts = None
            if with_member_counts:
                try:
                    # One REST call and no privileged intent. REST caches nothing, so keys may be Object IDs; key on .id.
                    raw_counts = await guild.role_member_counts()
                    member_counts = {role.id: count for role, count in raw_counts.items()}
                except discord.Forbidden:
                    # None (not 0) marks counts as unavailable when they were not fetched.
                    member_counts = None
            roles = [
                {
                    "id": str(role.id),
                    "name": role.name,
                    "color": str(role.color),
                    "members": member_counts.get(role.id) if member_counts is not None else None,
                }
                for role in fetched_roles
                if role.name != "@everyone"
            ]
            plain_lines = [
                f"{r['name']} (ID: {r['id']}, color: {r['color']}, "
                f"members: {r['members'] if r['members'] is not None else 'unavailable'})"
                for r in roles
            ]
            output(ctx, roles, plain_text="\n".join(plain_lines) if plain_lines else "No roles.")
        return _action(client)

    run_rest(ctx, action)


@role_group.command("create")
@click.argument("server")
@click.argument("name")
@click.option("--color", default=None, help="Hex color (e.g. ff0000).")
@click.option("--permissions", default=None, help="Permission integer.")
@click.pass_context
def role_create(ctx, server, name, color, permissions):
    """Create a role."""

    def action(client):
        async def _action(client):
            guild = await resolve_guild(client, server)
            kwargs = {"name": name}
            if color:
                try:
                    kwargs["color"] = discord.Color(int(color.lstrip("#"), 16))
                except ValueError:
                    raise click.ClickException(f"Invalid color: {color} (use hex like ff0000)")
            if permissions:
                kwargs["permissions"] = discord.Permissions(int(permissions))
            role = await guild.create_role(**kwargs)
            data = {"id": str(role.id), "name": role.name}
            output(ctx, data, plain_text=f"Created role {role.name} (ID: {role.id})")
        return _action(client)

    run_rest(ctx, action)


@role_group.command("delete")
@click.argument("server")
@click.argument("role")
@click.pass_context
def role_delete(ctx, server, role):
    """Delete a role."""
    from discli.security import confirm_destructive, audit_log
    confirm_destructive("role delete", f"{role} in {server}")

    def action(client):
        async def _action(client):
            guild = await resolve_guild(client, server)
            r = await resolve_role(guild, role)
            name = r.name
            await r.delete()
            audit_log("role delete", {"server": server, "role": name})
            output(ctx, {"name": name, "deleted": True}, plain_text=f"Deleted role {name}")
        return _action(client)

    run_rest(ctx, action)


@role_group.command("assign")
@click.argument("server")
@click.argument("member")
@click.argument("role")
@click.pass_context
def role_assign(ctx, server, member, role):
    """Assign a role to a member."""

    def action(client):
        async def _action(client):
            guild = await resolve_guild(client, server)
            m = await resolve_member(guild, member)
            r = await resolve_role(guild, role)
            # A restricted profile must not hand out a role that grants administration.
            from discli.security import privileged_grants, profile_is_full

            risky = privileged_grants(r.permissions)
            if risky and not profile_is_full(ctx):
                raise click.ClickException(
                    f"Role '{r.name}' grants {', '.join(risky)}; a restricted profile cannot assign it."
                )
            await m.add_roles(r)
            output(ctx, {"member": str(m), "role": r.name}, plain_text=f"Assigned {r.name} to {m}")
        return _action(client)

    run_rest(ctx, action)


@role_group.command("remove")
@click.argument("server")
@click.argument("member")
@click.argument("role")
@click.pass_context
def role_remove(ctx, server, member, role):
    """Remove a role from a member."""

    def action(client):
        async def _action(client):
            guild = await resolve_guild(client, server)
            m = await resolve_member(guild, member)
            r = await resolve_role(guild, role)
            await m.remove_roles(r)
            output(ctx, {"member": str(m), "role": r.name}, plain_text=f"Removed {r.name} from {m}")
        return _action(client)

    run_rest(ctx, action)


@role_group.command("move")
@click.argument("server")
@click.argument("role")
@click.argument("position", type=int)
@click.option("--reason", default=None, help="Audit log reason.")
@click.pass_context
def role_move(ctx, server, role, position, reason):
    """Change a role's position in the hierarchy.

    Position 0 is the bottom (just above @everyone). Needs Manage Roles.
    """
    if position < 0:
        raise click.ClickException("Position must be >= 0.")

    def action(client):
        async def _action(client):
            guild = await resolve_guild(client, server)
            r = await resolve_role(guild, role)
            if r.is_default():
                raise click.ClickException("@everyone cannot be moved.")
            previous = r.position
            await guild.edit_role_positions(positions={r: position}, reason=reason)
            # Discord shifts other roles when one moves, so read the position back.
            roles = await guild.fetch_roles()
            final = next((x.position for x in roles if x.id == r.id), position)
            data = {"id": str(r.id), "name": r.name, "previous_position": previous, "position": final}
            output(
                ctx,
                data,
                plain_text=f"Moved role {r.name} from position {previous} to {final}",
            )
        return _action(client)

    run_rest(ctx, action)


@role_group.command("sync")
@click.argument("server")
@click.argument("source")
@click.argument("target")
@click.option("--reason", default=None, help="Audit log reason.")
@click.pass_context
def role_sync(ctx, server, source, target, reason):
    """Copy a role's permissions onto another role.

    Only permissions are copied -- name, color, hoist, and mentionable stay as
    they are. Needs Manage Roles on both roles.
    """
    def action(client):
        async def _action(client):
            guild = await resolve_guild(client, server)
            source_role = await resolve_role(guild, source)
            target_role = await resolve_role(guild, target)
            if source_role.id == target_role.id:
                raise click.ClickException("Source and target roles are the same.")
            await target_role.edit(permissions=source_role.permissions, reason=reason)
            granted = sum(1 for _, enabled in source_role.permissions if enabled)
            data = {
                "source": source_role.name,
                "source_id": str(source_role.id),
                "target": target_role.name,
                "target_id": str(target_role.id),
                "permissions": source_role.permissions.value,
                "permissions_enabled": granted,
            }
            output(
                ctx,
                data,
                plain_text=(
                    f"Copied {granted} permissions from {source_role.name} to {target_role.name}"
                ),
            )
        return _action(client)

    run_rest(ctx, action)


@role_group.command("edit")
@click.argument("server")
@click.argument("role")
@click.option("--name", default=None, help="New role name.")
@click.option("--color", default=None, help="New hex color.")
@click.option("--hoist/--no-hoist", default=None, help="Display separately in member list.")
@click.option("--mentionable/--no-mentionable", default=None, help="Allow @mentioning this role.")
@click.pass_context
def role_edit(ctx, server, role, name, color, hoist, mentionable):
    """Edit a role's properties."""
    def action(client):
        async def _action(client):
            guild = await resolve_guild(client, server)
            r = await resolve_role(guild, role)
            kwargs = {}
            if name is not None:
                kwargs["name"] = name
            if color is not None:
                try:
                    kwargs["color"] = discord.Color(int(color.lstrip("#"), 16))
                except ValueError:
                    raise click.ClickException(f"Invalid color: {color} (use hex like ff0000)")
            if hoist is not None:
                kwargs["hoist"] = hoist
            if mentionable is not None:
                kwargs["mentionable"] = mentionable
            if not kwargs:
                raise click.ClickException("No changes specified.")
            await r.edit(**kwargs)
            data = {"id": str(r.id), "name": r.name, "updated": list(kwargs.keys())}
            output(ctx, data, plain_text=f"Updated role {r.name}: {', '.join(kwargs.keys())}")
        return _action(client)
    run_rest(ctx, action)
