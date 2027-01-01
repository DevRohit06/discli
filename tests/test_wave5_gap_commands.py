"""Tests for the Wave 5 gap-fill commands.

`channel move` / `channel set-user-limit`, `role move` / `role sync`,
`member list --roles`, `message bulk-send`, `audit search`, `webhook edit`,
and `event edit`. Everything here is one-shot REST, so each fake client
asserts that ``start()`` is never called.
"""

import json
from datetime import datetime, timezone
from types import SimpleNamespace

import discord
import pytest
from click.testing import CliRunner

from discli.cli import main


@pytest.fixture(autouse=True)
def _no_audit_writes(monkeypatch):
    """Keep tests from appending to the real ~/.discli/audit.log."""
    monkeypatch.setattr("discli.security.audit_log", lambda *a, **k: None)


def _make_client(**attrs):
    """Build a REST-only fake client exposing the given resolver methods."""

    class FakeClient:
        def __init__(self, *, intents):
            self.closed = False

        async def login(self, token):
            assert token == "token"

        async def start(self, token):
            raise AssertionError("one-shot commands must not start Gateway")

        async def close(self):
            self.closed = True

    for name, value in attrs.items():
        setattr(FakeClient, name, value)
    return FakeClient


def _coro(value):
    """Wrap a value in an awaitable, for fakes standing in for async methods."""

    async def _inner():
        return value

    return _inner()


def _run(monkeypatch, client, argv):
    monkeypatch.setattr("discli.client.discord.Client", client)
    return CliRunner().invoke(main, ["--token", "token", *argv])


def _guild_client(guild):
    return _make_client(fetch_guild=lambda self, gid: _coro(guild))




class _FakeOverwrite:
    def __init__(self, payload):
        self._payload = payload

    def _asdict(self):
        return self._payload


class _FakeTextChannel(discord.TextChannel):
    """Bypass discord.py's __init__; only isinstance, attrs, and edit are used."""

    def __init__(self, guild, channel_id=10, name="general", category_id=None):
        self.id = channel_id
        self.name = name
        self.guild = guild
        self.category_id = category_id
        self.edited = None

    async def edit(self, **kwargs):
        self.edited = kwargs


class _FakeCategory(discord.CategoryChannel):
    def __init__(self, category_id=20, name="Voice", overwrites=()):
        self.id = category_id
        self.name = name
        self._overwrites = list(overwrites)


class _FakeThread(discord.Thread):
    def __init__(self):
        self.id = 77
        self.name = "some-thread"


class _FakeGuild:
    def __init__(self, channels=(), name="Test", guild_id=123):
        self.name = name
        self.id = guild_id
        self._channels = list(channels)

    async def fetch_channels(self):
        return self._channels


def test_channel_move_into_category(monkeypatch):
    category = _FakeCategory()
    channel = _FakeTextChannel(guild=_FakeGuild([category]))
    guild = channel.guild

    client = _make_client(fetch_channel=lambda self, cid: _coro(channel))
    result = _run(monkeypatch, client, ["channel", "move", "10", "20"])

    assert result.exit_code == 0, result.output
    assert channel.edited["category"] is category
    assert "permission_overwrites" not in channel.edited
    assert "Moved #general to category 'Voice'" in result.output


def test_channel_move_out_of_category(monkeypatch):
    channel = _FakeTextChannel(guild=_FakeGuild(), category_id=99)

    client = _make_client(fetch_channel=lambda self, cid: _coro(channel))
    result = _run(monkeypatch, client, ["channel", "move", "10", "none"])

    assert result.exit_code == 0, result.output
    assert channel.edited["category"] is None
    assert "Removed #general from its category" in result.output


def test_channel_move_sync_permissions_copies_overwrites(monkeypatch):
    """On a REST session discord.py's sync_permissions path is a silent no-op
    (the guild channel cache is empty), so the command copies them itself."""
    overwrite = _FakeOverwrite({"id": 55, "allow": "1024", "deny": "0", "type": 0})
    category = _FakeCategory(overwrites=[overwrite])
    channel = _FakeTextChannel(guild=_FakeGuild([category]))

    client = _make_client(fetch_channel=lambda self, cid: _coro(channel))
    result = _run(
        monkeypatch, client, ["channel", "move", "10", "20", "--sync-permissions"]
    )

    assert result.exit_code == 0, result.output
    assert channel.edited["permission_overwrites"] == [
        {"id": 55, "allow": "1024", "deny": "0", "type": 0}
    ]
    assert "(permissions synced)" in result.output


def test_channel_move_sync_permissions_rejected_without_category(monkeypatch):
    channel = _FakeTextChannel(guild=_FakeGuild())

    client = _make_client(fetch_channel=lambda self, cid: _coro(channel))
    result = _run(
        monkeypatch, client, ["channel", "move", "10", "none", "--sync-permissions"]
    )

    assert result.exit_code != 0
    assert "destination category" in result.output


def test_channel_move_unknown_category(monkeypatch):
    channel = _FakeTextChannel(guild=_FakeGuild([_FakeCategory()]))

    client = _make_client(fetch_channel=lambda self, cid: _coro(channel))
    result = _run(monkeypatch, client, ["channel", "move", "10", "Nope"])

    assert result.exit_code != 0
    assert "Category not found in Test: Nope" in result.output


def test_channel_move_refetches_guild_for_the_error_name(monkeypatch):
    """resolve_channel(id) leaves an unavailable stub whose name is empty;
    the error must still name the server."""
    channel = _FakeTextChannel(guild=_FakeGuild([_FakeCategory()], name=""))
    named_guild = SimpleNamespace(name="Real Name")

    client = _make_client(
        fetch_channel=lambda self, cid: _coro(channel),
        fetch_guild=lambda self, gid: _coro(named_guild),
    )
    result = _run(monkeypatch, client, ["channel", "move", "10", "Nope"])

    assert result.exit_code != 0
    assert "Category not found in Real Name: Nope" in result.output


def test_channel_move_rejects_a_thread(monkeypatch):
    thread = _FakeThread()

    client = _make_client(fetch_channel=lambda self, cid: _coro(thread))
    result = _run(monkeypatch, client, ["channel", "move", "77", "20"])

    assert result.exit_code != 0
    assert "cannot be moved" in result.output




class _FakeVoiceChannel(discord.VoiceChannel):
    def __init__(self, channel_id=11, name="Lounge"):
        self.id = channel_id
        self.name = name
        self.edited = None

    async def edit(self, **kwargs):
        self.edited = kwargs


def test_channel_set_user_limit(monkeypatch):
    channel = _FakeVoiceChannel()

    client = _make_client(fetch_channel=lambda self, cid: _coro(channel))
    result = _run(monkeypatch, client, ["channel", "set-user-limit", "11", "5"])

    assert result.exit_code == 0, result.output
    assert channel.edited["user_limit"] == 5
    assert "Set the user limit on #Lounge to 5" in result.output


def test_channel_set_user_limit_zero_clears(monkeypatch):
    channel = _FakeVoiceChannel()

    client = _make_client(fetch_channel=lambda self, cid: _coro(channel))
    result = _run(monkeypatch, client, ["channel", "set-user-limit", "11", "0"])

    assert result.exit_code == 0, result.output
    assert channel.edited["user_limit"] == 0
    assert "Cleared the user limit on #Lounge" in result.output


def test_channel_set_user_limit_rejects_text_channel(monkeypatch):
    channel = _FakeTextChannel(guild=_FakeGuild())

    client = _make_client(fetch_channel=lambda self, cid: _coro(channel))
    result = _run(monkeypatch, client, ["channel", "set-user-limit", "10", "5"])

    assert result.exit_code != 0
    assert "not a voice or stage channel" in result.output


def test_channel_set_user_limit_rejects_above_discord_max(monkeypatch):
    channel = _FakeVoiceChannel()

    client = _make_client(fetch_channel=lambda self, cid: _coro(channel))
    result = _run(monkeypatch, client, ["channel", "set-user-limit", "11", "100"])

    assert result.exit_code != 0
    assert "between 0 and 99" in result.output




class _FakeRole:
    def __init__(self, role_id, name, position=0, permissions=0, is_default=False):
        self.id = role_id
        self.name = name
        self.position = position
        self.permissions = discord.Permissions(permissions)
        self._is_default = is_default
        self.edited = None

    def is_default(self):
        return self._is_default

    async def edit(self, **kwargs):
        self.edited = kwargs


class _RoleGuild:
    def __init__(self, roles):
        self.name = "Test"
        self.id = 123
        self.roles = roles
        self.position_edits = []

    def get_role(self, role_id):
        return next((r for r in self.roles if r.id == role_id), None)

    async def edit_role_positions(self, positions, reason=None):
        self.position_edits.append({"positions": positions, "reason": reason})
        for role, position in positions.items():
            role.position = position
        return list(positions)

    async def fetch_roles(self):
        return list(self.roles)


def test_role_move(monkeypatch):
    role = _FakeRole(1, "Mod", position=2)
    guild = _RoleGuild([role])

    result = _run(monkeypatch, _guild_client(guild), ["role", "move", "123", "Mod", "5"])

    assert result.exit_code == 0, result.output
    assert guild.position_edits[0]["positions"] == {role: 5}
    assert "from position 2 to 5" in result.output


class _ClampingRoleGuild(_RoleGuild):
    """Discord places the role at a different position than requested."""

    async def edit_role_positions(self, positions, reason=None):
        await super().edit_role_positions(positions, reason)
        for role in positions:
            role.position = 4


def test_role_move_reports_the_position_discord_actually_used(monkeypatch):
    role = _FakeRole(1, "Mod", position=2)
    guild = _ClampingRoleGuild([role])

    result = _run(monkeypatch, _guild_client(guild), ["role", "move", "123", "Mod", "9"])

    assert result.exit_code == 0, result.output
    assert "from position 2 to 4" in result.output


def test_role_move_rejects_everyone(monkeypatch):
    role = _FakeRole(123, "@everyone", position=0, is_default=True)
    guild = _RoleGuild([role])

    result = _run(monkeypatch, _guild_client(guild), ["role", "move", "123", "@everyone", "5"])

    assert result.exit_code != 0
    assert "cannot be moved" in result.output


def test_role_move_rejects_negative_position(monkeypatch):
    guild = _RoleGuild([_FakeRole(1, "Mod", position=2)])

    result = _run(
        monkeypatch, _guild_client(guild), ["role", "move", "123", "Mod", "--", "-1"]
    )

    assert result.exit_code != 0
    assert "must be >= 0" in result.output




def test_role_sync_copies_permissions(monkeypatch):
    source = _FakeRole(1, "Admin", permissions=8)
    target = _FakeRole(2, "Helper", permissions=0)
    guild = _RoleGuild([source, target])

    result = _run(
        monkeypatch, _guild_client(guild), ["role", "sync", "123", "Admin", "Helper"]
    )

    assert result.exit_code == 0, result.output
    assert target.edited["permissions"] == discord.Permissions(8)
    assert "Copied 1 permissions from Admin to Helper" in result.output


def test_role_sync_same_role_is_rejected(monkeypatch):
    role = _FakeRole(1, "Admin", permissions=8)
    guild = _RoleGuild([role])

    result = _run(
        monkeypatch, _guild_client(guild), ["role", "sync", "123", "Admin", "Admin"]
    )

    assert result.exit_code != 0
    assert "same" in result.output




class _FakeMember:
    def __init__(self, member_id, name, role_ids, nick=None, bot=False):
        self.id = member_id
        self.name = name
        self._roles = list(role_ids)
        self.nick = nick
        self.global_name = None
        self.display_name = nick or name
        self.bot = bot

    def __str__(self):
        return self.name


class _MemberGuild:
    def __init__(self, members, roles):
        self.name = "Test"
        self.id = 123
        self._members = members
        self._roles = roles

    async def fetch_roles(self):
        return self._roles

    async def fetch_members(self, *, limit=1000, after=None):
        for member in self._members:
            yield member


def test_member_list_roles_sorts_by_hierarchy(monkeypatch):
    admin = _FakeRole(1, "Admin", position=5)
    member_role = _FakeRole(2, "Member", position=1)
    everyone = _FakeRole(123, "@everyone", position=0)
    guild = _MemberGuild(
        [
            # carol's payload has only @everyone, which must not count as a granted role.
            _FakeMember(1, "carol", [everyone.id]),
            _FakeMember(2, "bob", [member_role.id]),
            _FakeMember(3, "alice", [member_role.id, admin.id]),
        ],
        [admin, member_role, everyone],
    )

    result = _run(
        monkeypatch, _guild_client(guild), ["--json", "member", "list", "123", "--roles"]
    )

    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert [m["name"] for m in data] == ["alice", "bob", "carol"]
    assert data[0]["roles"] == ["Admin", "Member"]
    assert data[0]["top_role"] == "Admin"
    assert data[1]["roles"] == ["Member"]
    assert data[2]["roles"] == []
    assert data[2]["top_role"] is None


def test_member_list_without_roles_flag_has_no_role_fields(monkeypatch):
    guild = _MemberGuild([_FakeMember(1, "alice", [1])], [_FakeRole(1, "Admin", position=5)])

    result = _run(monkeypatch, _guild_client(guild), ["--json", "member", "list", "123"])

    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert "roles" not in data[0]
    assert "top_role" not in data[0]




class _FakeSentMessage:
    def __init__(self, message_id, content):
        self.id = message_id
        self.content = content
        self.jump_url = f"https://discord.com/channels/1/2/{message_id}"


class _FakeSendChannel:
    def __init__(self):
        self.name = "general"
        self.id = 2
        self.sent = []

    async def send(self, content):
        self.sent.append(content)
        return _FakeSentMessage(100 + len(self.sent), content)


def test_message_bulk_send(monkeypatch):
    channel = _FakeSendChannel()

    client = _make_client(fetch_channel=lambda self, cid: _coro(channel))
    result = _run(
        monkeypatch,
        client,
        ["--json", "message", "bulk-send", "2", "first", "second", "--delay", "0"],
    )

    assert result.exit_code == 0, result.output
    assert channel.sent == ["first", "second"]
    data = json.loads(result.stdout)
    assert data["count"] == 2
    assert [m["content"] for m in data["messages"]] == ["first", "second"]


def test_message_bulk_send_plain_output(monkeypatch):
    channel = _FakeSendChannel()

    client = _make_client(fetch_channel=lambda self, cid: _coro(channel))
    result = _run(
        monkeypatch, client, ["message", "bulk-send", "2", "one", "--delay", "0"]
    )

    assert result.exit_code == 0, result.output
    assert "Sent 1 message(s) to #general" in result.output


def test_message_bulk_send_rejects_negative_delay(monkeypatch):
    channel = _FakeSendChannel()

    client = _make_client(fetch_channel=lambda self, cid: _coro(channel))
    result = _run(monkeypatch, client, ["message", "bulk-send", "2", "one", "--delay", "-1"])

    assert result.exit_code != 0
    assert "--delay must be >= 0" in result.output




def _write_audit_log(tmp_path, entries):
    from discli.security import AUDIT_LOG_PATH

    log = tmp_path / "audit.log"
    log.write_text("".join(json.dumps(e) + "\n" for e in entries))
    return log


def _audit_entry(command, **args):
    return {
        "timestamp": datetime(2026, 9, 1, 12, 0, tzinfo=timezone.utc).isoformat(),
        "command": command,
        "args": args,
        "result": "ok",
        "user": "",
    }


def test_audit_search_filters_by_query(monkeypatch, tmp_path):
    log = _write_audit_log(
        tmp_path,
        [
            _audit_entry("member ban", server="Test", member="troll"),
            _audit_entry("channel delete", channel="spam"),
            _audit_entry("member kick", server="Test"),
        ],
    )
    monkeypatch.setattr("discli.security.AUDIT_LOG_PATH", log)

    result = _run(monkeypatch, _make_client(), ["--json", "audit", "search", "member"])

    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert [e["command"] for e in data] == ["member ban", "member kick"]


def test_audit_search_filters_by_command(monkeypatch, tmp_path):
    log = _write_audit_log(
        tmp_path,
        [
            _audit_entry("member ban", member="troll"),
            _audit_entry("member kick", member="noisy"),
            _audit_entry("channel delete", channel="old"),
        ],
    )
    monkeypatch.setattr("discli.security.AUDIT_LOG_PATH", log)

    result = _run(
        monkeypatch, _make_client(), ["--json", "audit", "search", "--command", "member"]
    )

    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert [e["command"] for e in data] == ["member ban", "member kick"]


def test_audit_search_limit_keeps_most_recent_matches(monkeypatch, tmp_path):
    log = _write_audit_log(
        tmp_path,
        [
            _audit_entry("member ban", member="first"),
            _audit_entry("member kick", member="second"),
            _audit_entry("member ban", member="third"),
        ],
    )
    monkeypatch.setattr("discli.security.AUDIT_LOG_PATH", log)

    result = _run(
        monkeypatch,
        _make_client(),
        ["--json", "audit", "search", "--command", "member", "--limit", "1"],
    )

    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert len(data) == 1
    assert data[0]["args"]["member"] == "third"


def test_audit_search_requires_a_query_or_filter(monkeypatch, tmp_path):
    monkeypatch.setattr("discli.security.AUDIT_LOG_PATH", tmp_path / "missing.log")

    result = _run(monkeypatch, _make_client(), ["audit", "search"])

    assert result.exit_code != 0
    assert "Give a query or at least one filter" in result.output


def test_audit_search_reports_a_missing_log(monkeypatch, tmp_path):
    monkeypatch.setattr("discli.security.AUDIT_LOG_PATH", tmp_path / "missing.log")

    result = _run(monkeypatch, _make_client(), ["audit", "search", "anything"])

    assert result.exit_code == 0, result.output
    assert "No audit log entries." in result.output


def test_audit_search_skips_unparseable_lines(monkeypatch, tmp_path):
    log = tmp_path / "audit.log"
    log.write_text(
        json.dumps(_audit_entry("member ban")) + "\n{broken json\n"
    )
    monkeypatch.setattr("discli.security.AUDIT_LOG_PATH", log)

    result = _run(
        monkeypatch, _make_client(), ["--json", "audit", "search", "--command", "member"]
    )

    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert len(data) == 1




class _FakeWebhook:
    def __init__(self, webhook_id, name):
        self.id = webhook_id
        self.name = name
        self.edited = None

    async def edit(self, **kwargs):
        self.edited = kwargs
        self.name = kwargs.get("name", self.name)
        return self


class _FakeWebhookChannel:
    name = "general"

    def __init__(self, webhooks):
        self._webhooks = webhooks

    async def webhooks(self):
        return self._webhooks


def test_webhook_edit_name(monkeypatch):
    webhook = _FakeWebhook(99, "old-name")
    channel = _FakeWebhookChannel([webhook])

    client = _make_client(fetch_channel=lambda self, cid: _coro(channel))
    result = _run(
        monkeypatch, client, ["webhook", "edit", "2", "old-name", "--name", "new-name"]
    )

    assert result.exit_code == 0, result.output
    assert webhook.edited["name"] == "new-name"
    assert "Updated webhook 'new-name': name" in result.output


def test_webhook_edit_avatar(monkeypatch, tmp_path):
    avatar = tmp_path / "avatar.png"
    avatar.write_bytes(b"\x89PNG fake")
    webhook = _FakeWebhook(99, "announcer")
    channel = _FakeWebhookChannel([webhook])

    client = _make_client(fetch_channel=lambda self, cid: _coro(channel))
    result = _run(
        monkeypatch, client, ["webhook", "edit", "2", "announcer", "--avatar", str(avatar)]
    )

    assert result.exit_code == 0, result.output
    assert webhook.edited["avatar"] == b"\x89PNG fake"
    assert "Updated webhook 'announcer': avatar" in result.output


def test_webhook_edit_requires_an_option(monkeypatch):
    webhook = _FakeWebhook(99, "announcer")
    channel = _FakeWebhookChannel([webhook])

    client = _make_client(fetch_channel=lambda self, cid: _coro(channel))
    result = _run(monkeypatch, client, ["webhook", "edit", "2", "announcer"])

    assert result.exit_code != 0
    assert "Nothing to change" in result.output




class _FakeEvent:
    def __init__(self, event_id=55, name="Hangout", end_time=None):
        self.id = event_id
        self.name = name
        self.end_time = end_time
        self.edited = None

    async def edit(self, **kwargs):
        self.edited = kwargs
        return SimpleNamespace(id=self.id, name=kwargs.get("name", self.name))


class _EventGuild:
    name = "Test"

    def __init__(self, event):
        self._event = event

    async def fetch_scheduled_event(self, event_id):
        assert event_id == 55
        return self._event


def test_event_edit_name_and_status(monkeypatch):
    event = _FakeEvent()
    guild = _EventGuild(event)

    result = _run(
        monkeypatch,
        _guild_client(guild),
        ["event", "edit", "123", "55", "--name", "Renamed", "--status", "active"],
    )

    assert result.exit_code == 0, result.output
    assert event.edited["name"] == "Renamed"
    assert event.edited["status"] is discord.EventStatus.active
    assert "Updated event 'Renamed': name, status" in result.output


def test_event_edit_rejects_bad_start_time(monkeypatch):
    event = _FakeEvent()
    guild = _EventGuild(event)

    result = _run(
        monkeypatch,
        _guild_client(guild),
        ["event", "edit", "123", "55", "--start-time", "not-a-date"],
    )

    assert result.exit_code != 0
    assert "Invalid start time format" in result.output


def test_event_edit_requires_an_option(monkeypatch):
    guild = _EventGuild(_FakeEvent())

    result = _run(monkeypatch, _guild_client(guild), ["event", "edit", "123", "55"])

    assert result.exit_code != 0
    assert "Nothing to change" in result.output


def test_event_edit_rejects_location_and_channel_together(monkeypatch):
    guild = _EventGuild(_FakeEvent())

    result = _run(
        monkeypatch,
        _guild_client(guild),
        ["event", "edit", "123", "55", "--location", "Park", "--channel", "11"],
    )

    assert result.exit_code != 0
    assert "not both" in result.output
