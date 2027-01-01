from datetime import datetime, timezone

import click
import discord

from discli.client import run_rest
from discli.utils import output, resolve_guild


@click.group("event")
def event_group():
    """Manage guild scheduled events."""


def _parse_event_time(value: str, label: str) -> datetime:
    """Parse an ISO timestamp, treating a bare one as UTC.

    discord.py refuses naive datetimes ("start_time must be an aware
    datetime") before any request goes out, and discli's help and docs show
    offset-less examples, so a timestamp without an offset is interpreted as
    UTC -- the same default `schedule --tz` uses.
    """
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise click.ClickException(
            f"Invalid {label} time format: {value} (use ISO format like 2026-04-01T18:00:00)"
        )
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


@event_group.command("list")
@click.argument("server")
@click.pass_context
def event_list(ctx, server):
    """List scheduled events in a server."""
    def action(client):
        async def _action(client):
            guild = await resolve_guild(client, server)
            events = await guild.fetch_scheduled_events()
            data = []
            for e in events:
                data.append({
                    "id": str(e.id),
                    "name": e.name,
                    "description": e.description,
                    "start_time": e.start_time.isoformat() if e.start_time else None,
                    "end_time": e.end_time.isoformat() if e.end_time else None,
                    "status": str(e.status),
                    "location": str(e.location) if e.location else None,
                    "user_count": e.user_count,
                })
            plain_lines = [f"{ev['name']} ({ev['status']}) - {ev['start_time']}" for ev in data]
            output(ctx, data, plain_text="\n".join(plain_lines) if plain_lines else "No events.")
        return _action(client)
    run_rest(ctx, action)


@event_group.command("create")
@click.argument("server")
@click.argument("name")
@click.argument("start_time")
@click.option("--end-time", default=None, help="End time (ISO format; no offset means UTC).")
@click.option("--description", default=None, help="Event description.")
@click.option("--location", default=None, help="External location (makes this an external event).")
@click.option("--channel", default=None, help="Voice/stage channel for the event.")
@click.pass_context
def event_create(ctx, server, name, start_time, end_time, description, location, channel):
    """Create a scheduled event.

    START_TIME is ISO 8601; a timestamp without an offset is treated as UTC.
    Events are created guild-only -- the only privacy level Discord accepts
    for scheduled events.
    """

    def action(client):
        async def _action(client):
            guild = await resolve_guild(client, server)
            start = _parse_event_time(start_time, "start")
            kwargs = {
                "name": name,
                "start_time": start,
                # Discord requires privacy_level and discord.py omits it unless given; guild_only is the only level events allow.
                "privacy_level": discord.PrivacyLevel.guild_only,
            }
            if description:
                kwargs["description"] = description
            if end_time:
                kwargs["end_time"] = _parse_event_time(end_time, "end")
            if location:
                kwargs["location"] = location
                kwargs["entity_type"] = discord.EntityType.external
                if not end_time:
                    raise click.ClickException("External events require --end-time")
            elif channel:
                from discli.utils import resolve_channel
                ch = await resolve_channel(client, channel)
                kwargs["channel"] = ch
                if isinstance(ch, discord.StageChannel):
                    kwargs["entity_type"] = discord.EntityType.stage_instance
                else:
                    kwargs["entity_type"] = discord.EntityType.voice
            else:
                raise click.ClickException("Specify --location (external) or --channel (voice/stage)")
            event = await guild.create_scheduled_event(**kwargs)
            data = {"id": str(event.id), "name": event.name}
            output(ctx, data, plain_text=f"Created event '{event.name}' (ID: {event.id})")
        return _action(client)
    run_rest(ctx, action)


@event_group.command("edit")
@click.argument("server")
@click.argument("event_id")
@click.option("--name", default=None, help="New event name.")
@click.option("--description", default=None, help="New event description.")
@click.option("--start-time", default=None, help="New start time (ISO format; no offset means UTC).")
@click.option("--end-time", default=None, help="New end time (ISO format; no offset means UTC).")
@click.option("--location", default=None, help="New external location (makes this an external event).")
@click.option("--channel", default=None, help="Move the event to another voice/stage channel.")
@click.option(
    "--status",
    type=click.Choice(["scheduled", "active", "completed", "canceled"]),
    default=None,
    help="New event status.",
)
@click.option("--reason", default=None, help="Audit log reason.")
@click.pass_context
def event_edit(
    ctx, server, event_id, name, description, start_time, end_time,
    location, channel, status, reason,
):
    """Edit a scheduled event.

    Pass the options that should change; everything else is left alone.
    START_TIME and END_TIME are ISO 8601; a timestamp without an offset is
    treated as UTC.
    """
    if not any([name, description is not None, start_time, end_time, location, channel, status]):
        raise click.ClickException("Nothing to change. Pass at least one option; see --help.")
    if location and channel:
        raise click.ClickException("Pass either --location (external) or --channel (voice/stage), not both.")

    def action(client):
        async def _action(client):
            guild = await resolve_guild(client, server)
            event = await guild.fetch_scheduled_event(int(event_id))

            kwargs = {}
            if name is not None:
                kwargs["name"] = name
            if description is not None:
                kwargs["description"] = description
            if start_time:
                kwargs["start_time"] = _parse_event_time(start_time, "start")
            if end_time:
                kwargs["end_time"] = _parse_event_time(end_time, "end")
            if location:
                kwargs["location"] = location
                kwargs["entity_type"] = discord.EntityType.external
                if not kwargs.get("end_time") and event.end_time is None:
                    raise click.ClickException("External events require an end time (--end-time).")
            elif channel:
                from discli.utils import resolve_channel

                ch = await resolve_channel(client, channel)
                kwargs["channel"] = ch
                if isinstance(ch, discord.StageChannel):
                    kwargs["entity_type"] = discord.EntityType.stage_instance
                else:
                    kwargs["entity_type"] = discord.EntityType.voice
            if status:
                kwargs["status"] = discord.EventStatus[status]
            if reason:
                kwargs["reason"] = reason

            updated = await event.edit(**kwargs)
            changed = sorted(kwargs)
            if "reason" in changed:
                changed.remove("reason")
            data = {
                "id": str(event.id),
                "name": updated.name if updated is not None else name,
                "changed": changed,
            }
            output(ctx, data, plain_text=f"Updated event '{data['name']}': {', '.join(changed)}")
        return _action(client)

    run_rest(ctx, action)


@event_group.command("delete")
@click.argument("server")
@click.argument("event_id")
@click.pass_context
def event_delete(ctx, server, event_id):
    """Delete a scheduled event."""
    from discli.security import confirm_destructive, audit_log
    confirm_destructive("event delete", f"event {event_id}")

    def action(client):
        async def _action(client):
            guild = await resolve_guild(client, server)
            event = await guild.fetch_scheduled_event(int(event_id))
            name = event.name
            await event.delete()
            audit_log("event delete", {"server": server, "event_id": event_id})
            output(ctx, {"id": event_id, "deleted": True}, plain_text=f"Deleted event '{name}'")
        return _action(client)
    run_rest(ctx, action)


@event_group.command("subscribers")
@click.argument("server")
@click.argument("event_id")
@click.option("--limit", default=100, show_default=True, type=click.IntRange(1, 100),
              help="Max subscribers to return (1-100).")
@click.pass_context
def event_subscribers(ctx, server, event_id, limit):
    """List users who marked interest in a scheduled event."""

    def action(client):
        async def _action(client):
            guild = await resolve_guild(client, server)
            try:
                event = await guild.fetch_scheduled_event(int(event_id))
            except ValueError:
                raise click.ClickException(f"Event ID must be numeric: {event_id}")
            users = [
                {"id": str(u.id), "name": str(u)}
                async for u in event.users(limit=limit)
            ]
            plain_lines = [f"{u['name']} (ID: {u['id']})" for u in users]
            output(ctx, users, plain_text="\n".join(plain_lines) if plain_lines else "No subscribers.")
        return _action(client)

    run_rest(ctx, action)
