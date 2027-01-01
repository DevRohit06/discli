"""Tests for the API-surface wave: sticker, member bulk-ban/prune/search,
message forward, channel clone, and member info guild tags.

Every command here is one-shot REST, so each fake client asserts that
``start()`` is never called.
"""

from types import SimpleNamespace

import discord
import pytest
from click.testing import CliRunner

from discli.cli import main


@pytest.fixture(autouse=True)
def _no_audit_writes(monkeypatch):
    monkeypatch.setattr("discli.security.audit_log", lambda *a, **k: None)


def _make_client(**attrs):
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
    async def _inner():
        return value

    return _inner()


def _run(monkeypatch, client, argv):
    monkeypatch.setattr("discli.client.discord.Client", client)
    return CliRunner().invoke(main, ["--token", "token", *argv])


class _Recorder:
    """Records HTTP calls made through ``client.http``."""

    def __init__(self, response=None):
        self.calls = []
        self.response = response

    async def request(self, route, **kwargs):
        self.calls.append((route, kwargs))
        return self.response

    async def create_channel(self, guild_id, channel_type, **kwargs):
        self.calls.append(("create_channel", guild_id, channel_type, kwargs))
        return self.response




def _sticker(sid=5, name="wave", emoji="👋"):
    return SimpleNamespace(
        id=sid,
        name=name,
        description="a wave",
        emoji=emoji,
        format=SimpleNamespace(name="png"),
        available=True,
        url=f"https://cdn.example/{sid}.png",
        deleted=False,
        delete=None,
    )


class _FakeGuild:
    def __init__(self, stickers=(), name="Test", guild_id=123):
        self.name = name
        self.id = guild_id
        self._stickers = list(stickers)
        self.created = None

    async def fetch_stickers(self):
        return self._stickers

    async def create_sticker(self, **kwargs):
        self.created = kwargs
        return _sticker(sid=9, name=kwargs["name"])


def test_sticker_list_outputs_json(monkeypatch):
    guild = _FakeGuild([_sticker()])
    client = _make_client(fetch_guild=lambda self, gid: _coro(guild))
    result = _run(monkeypatch, client, ["--json", "sticker", "list", "123"])
    assert result.exit_code == 0, result.output
    assert '"name": "wave"' in result.output
    assert '"format": "png"' in result.output


def test_sticker_upload_rejects_bad_name_before_network(monkeypatch, tmp_path):
    img = tmp_path / "s.png"
    img.write_bytes(b"x")
    result = _run(monkeypatch, _make_client(), ["sticker", "upload", "123", "x", str(img)])
    assert result.exit_code != 0
    assert "2-30 characters" in result.output


def test_sticker_upload_rejects_oversized_file(monkeypatch, tmp_path):
    img = tmp_path / "big.png"
    img.write_bytes(b"0" * (512 * 1024 + 1))
    result = _run(monkeypatch, _make_client(), ["sticker", "upload", "123", "wave", str(img)])
    assert result.exit_code != 0
    assert "512 KB" in result.output


def test_sticker_upload_sends_file_and_name(monkeypatch, tmp_path):
    img = tmp_path / "s.png"
    img.write_bytes(b"png-bytes")
    guild = _FakeGuild()
    client = _make_client(fetch_guild=lambda self, gid: _coro(guild))
    result = _run(monkeypatch, client, ["sticker", "upload", "123", "wave", str(img), "--emoji", "👋"])
    assert result.exit_code == 0, result.output
    assert guild.created["name"] == "wave"
    assert guild.created["emoji"] == "👋"
    assert isinstance(guild.created["file"], discord.File)
    assert "description" not in guild.created


def test_sticker_delete_requires_confirmation(monkeypatch):
    guild = _FakeGuild([_sticker()])
    client = _make_client(fetch_guild=lambda self, gid: _coro(guild))
    monkeypatch.setattr("discli.client.discord.Client", client)
    result = CliRunner().invoke(main, ["--token", "token", "sticker", "delete", "123", "wave"], input="n\n")
    assert result.exit_code != 0


def test_sticker_delete_by_name(monkeypatch):
    deleted = []
    sticker = _sticker()

    async def _delete(reason=None):
        deleted.append(reason)

    sticker.delete = _delete
    guild = _FakeGuild([sticker])
    client = _make_client(fetch_guild=lambda self, gid: _coro(guild))
    result = _run(monkeypatch, client, ["--yes", "sticker", "delete", "123", "wave"])
    assert result.exit_code == 0, result.output
    assert deleted == [None]




def test_member_search_uses_search_endpoint(monkeypatch):
    http = _Recorder(response=[
        {"user": {"id": "42", "username": "alice", "global_name": "Alice"}, "nick": "al"},
    ])
    guild = _FakeGuild()
    client = _make_client(fetch_guild=lambda self, gid: _coro(guild), http=http)
    result = _run(monkeypatch, client, ["--json", "member", "search", "123", "ali", "--limit", "5"])
    assert result.exit_code == 0, result.output
    route, kwargs = http.calls[0]
    assert route.path == "/guilds/{guild_id}/members/search"
    assert route.guild_id == 123
    assert kwargs["params"] == {"query": "ali", "limit": "5"}
    assert '"id": "42"' in result.output


def test_member_search_rejects_bad_limit(monkeypatch):
    result = _run(monkeypatch, _make_client(), ["member", "search", "123", "a", "--limit", "0"])
    assert result.exit_code != 0


def test_member_bulk_ban_reports_banned_and_failed(monkeypatch):
    captured = {}

    class _Result:
        banned = [SimpleNamespace(id=1)]
        failed = [SimpleNamespace(id=2)]

    async def _bulk_ban(self, users, *, delete_message_seconds, reason=None):
        captured["ids"] = [u.id for u in users]
        captured["seconds"] = delete_message_seconds
        captured["reason"] = reason
        return _Result()

    class _Guild(_FakeGuild):
        bulk_ban = _bulk_ban

    guild = _Guild()
    client = _make_client(fetch_guild=lambda self, gid: _coro(guild))
    result = _run(monkeypatch, client, [
        "--yes", "--json", "member", "bulk-ban", "123", "1", "2",
        "--delete-days", "2", "--reason", "raid",
    ])
    assert result.exit_code == 0, result.output
    assert captured == {"ids": [1, 2], "seconds": 2 * 86400, "reason": "raid"}
    assert '"banned": [' in result.output and '"2"' in result.output


def test_member_bulk_ban_rejects_more_than_200(monkeypatch):
    ids = [str(i) for i in range(201)]
    result = _run(monkeypatch, _make_client(), ["--yes", "member", "bulk-ban", "123", *ids])
    assert result.exit_code != 0
    assert "200" in result.output


def test_member_bulk_ban_rejects_non_numeric_ids(monkeypatch):
    result = _run(monkeypatch, _make_client(), ["--yes", "member", "bulk-ban", "123", "alice"])
    assert result.exit_code != 0
    assert "numeric" in result.output


def test_member_bulk_ban_requires_confirmation(monkeypatch):
    monkeypatch.setattr("discli.client.discord.Client", _make_client())
    result = CliRunner().invoke(main, ["--token", "token", "member", "bulk-ban", "123", "1"], input="n\n")
    assert result.exit_code != 0


def test_member_prune_dry_run_does_not_prune(monkeypatch):
    calls = []

    async def estimate(self, *, days, roles=()):
        calls.append(("estimate", days))
        return 7

    async def prune(self, **kwargs):
        calls.append(("prune", kwargs))
        return 7

    class _Guild(_FakeGuild):
        estimate_pruned_members = estimate
        prune_members = prune

    guild = _Guild()
    client = _make_client(fetch_guild=lambda self, gid: _coro(guild))
    result = _run(monkeypatch, client, ["--json", "member", "prune", "123", "--days", "14", "--dry-run"])
    assert result.exit_code == 0, result.output
    assert calls == [("estimate", 14)]
    assert '"would_prune": 7' in result.output


def test_member_prune_runs_after_confirmation(monkeypatch):
    calls = []

    async def prune(self, *, days, compute_prune_count=True, roles=(), reason=None):
        calls.append((days, reason))
        return 3

    class _Guild(_FakeGuild):
        prune_members = prune

    guild = _Guild()
    client = _make_client(fetch_guild=lambda self, gid: _coro(guild))
    result = _run(monkeypatch, client, ["--yes", "member", "prune", "123", "--days", "7", "--reason", "cleanup"])
    assert result.exit_code == 0, result.output
    assert calls == [(7, "cleanup")]
    assert "Pruned 3 members" in result.output


def test_member_prune_rejects_out_of_range_days(monkeypatch):
    result = _run(monkeypatch, _make_client(), ["--yes", "member", "prune", "123", "--days", "31"])
    assert result.exit_code != 0




class _RawHttp(_Recorder):
    """Recorder that also serves raw channel and message payloads."""

    def __init__(self, channels=None, messages=None, response=None):
        super().__init__(response=response)
        self.channels = channels or {}
        self.messages = messages or {}

    async def get_channel(self, channel_id):
        return self.channels[int(channel_id)]

    async def get_message(self, channel_id, message_id):
        return self.messages[(int(channel_id), int(message_id))]


class _Ch:
    """A resolved channel object with no guild_id, like a one-shot REST session."""

    def __init__(self, cid):
        self.id = cid
        self.name = f"ch{cid}"


def _forward_client(http):
    channels = {10: _Ch(10), 20: _Ch(20)}
    return _make_client(fetch_channel=lambda self, cid: _coro(channels[int(cid)]), http=http)


def test_message_forward_posts_reference_with_guild_id(monkeypatch):
    http = _RawHttp(
        channels={10: {"id": "10", "guild_id": "123", "type": 0}, 20: {"id": "20", "guild_id": "999", "type": 0}},
        messages={(10, 555): {"id": "555", "type": 0, "attachments": [], "embeds": []}},
        response={"id": "777"},
    )
    result = _run(monkeypatch, _forward_client(http), ["--json", "message", "forward", "10", "555", "20"])
    assert result.exit_code == 0, result.output
    route, kwargs = http.calls[0]
    assert route.path == "/channels/{channel_id}/messages"
    assert kwargs["json"]["message_reference"] == {
        "type": 1, "message_id": "555", "channel_id": "10", "guild_id": "123",
    }
    assert '"id": "777"' in result.output
    # The link must point at the new message in the destination, not at the source channel.
    assert "https://discord.com/channels/999/20/777" in result.output


def test_message_forward_refuses_unforwardable(monkeypatch):
    http = _RawHttp(
        channels={10: {"id": "10", "guild_id": "123", "type": 0}},
        messages={(10, 555): {"id": "555", "type": 0, "poll": {"question": {"text": "?"}}}},
    )
    result = _run(monkeypatch, _forward_client(http), ["message", "forward", "10", "555", "20"])
    assert result.exit_code != 0
    assert http.calls == []


def test_message_forward_deleted_source_gives_clear_error(monkeypatch):
    class _NF(Exception):
        pass

    http = _RawHttp(channels={10: {"id": "10", "guild_id": "123", "type": 0}})

    async def _missing(channel_id, message_id):
        raise discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown Message")

    http.get_message = _missing
    result = _run(monkeypatch, _forward_client(http), ["message", "forward", "10", "555", "20"])
    assert result.exit_code != 0
    assert "must still exist" in result.output


def test_message_forward_no_fail_flag_is_gone(monkeypatch):
    result = _run(monkeypatch, _forward_client(_RawHttp()), ["message", "forward", "10", "555", "20", "--no-fail"])
    assert result.exit_code != 0




class _Overwrite:
    def __init__(self, allow, deny):
        self._pair = (discord.Permissions(allow), discord.Permissions(deny))

    def pair(self):
        return self._pair


class _FakeRole(discord.Role):
    def __init__(self, role_id):
        self.id = role_id

    def __hash__(self):
        return hash(self.id)


class _SourceChannel:
    type = discord.ChannelType.text

    def __init__(self):
        self.id = 10
        self.name = "general"
        self.guild_id = 123
        self.category_id = 20
        self.topic = "hello"
        self.nsfw = False
        self.slowmode_delay = 5
        role = _FakeRole(99)
        self.overwrites = {role: _Overwrite(allow=1024, deny=2048)}


def test_channel_clone_copies_settings_through_http(monkeypatch):
    raw = {
        "id": "10", "guild_id": "123", "type": 0, "name": "general",
        "topic": "hello", "nsfw": False, "rate_limit_per_user": 5, "parent_id": "20",
        "permission_overwrites": [{"id": "99", "type": 0, "allow": "1024", "deny": "2048"}],
    }
    http = _RawHttp(channels={10: raw}, response={"id": "300", "name": "general-copy"})
    channel = _SourceChannel()
    client = _make_client(
        fetch_channel=lambda self, cid: _coro(channel),
        http=http,
    )
    result = _run(monkeypatch, client, ["--json", "channel", "clone", "10", "--name", "general-copy"])
    assert result.exit_code == 0, result.output
    _, guild_id, ctype, kwargs = http.calls[0]
    assert guild_id == 123
    assert ctype == discord.ChannelType.text.value
    assert kwargs["name"] == "general-copy"
    assert kwargs["topic"] == "hello"
    assert kwargs["rate_limit_per_user"] == 5
    assert kwargs["parent_id"] == "20"
    assert kwargs["permission_overwrites"] == [
        {"id": "99", "type": 0, "allow": "1024", "deny": "2048"}
    ]
    assert '"cloned_from": "10"' in result.output


def test_channel_clone_works_when_resolved_object_has_no_guild_id(monkeypatch):
    """Regression: a REST-resolved channel has no guild_id attribute."""
    raw = {"id": "10", "guild_id": "123", "type": 0, "name": "general", "permission_overwrites": []}
    http = _RawHttp(channels={10: raw}, response={"id": "300", "name": "copy"})

    class _Bare:
        id = 10
        name = "general"
        overwrites = {}

    client = _make_client(fetch_channel=lambda self, cid: _coro(_Bare()), http=http)
    result = _run(monkeypatch, client, ["channel", "clone", "10"])
    assert result.exit_code == 0, result.output
    assert http.calls[0][1] == 123


class _FakeCategory(discord.CategoryChannel):
    def __init__(self):
        self.id = 20
        self.name = "Cat"
        self.guild_id = 123
        self._overwrites = []


def test_channel_clone_rejects_categories(monkeypatch):
    category = _FakeCategory()
    client = _make_client(fetch_channel=lambda self, cid: _coro(category))
    result = _run(monkeypatch, client, ["channel", "clone", "20"])
    assert result.exit_code != 0




def test_member_info_shows_guild_tag(monkeypatch):
    class _Member:
        id = 42
        nick = None
        global_name = None
        display_name = "alice"
        bot = False
        roles = []
        joined_at = None
        primary_guild = SimpleNamespace(identity_enabled=True, tag="DEV")

        def __str__(self):
            return "alice"

    member = _Member()
    guild = _FakeGuild()

    async def _resolve(g, identifier):
        return member

    monkeypatch.setattr("discli.commands.member.resolve_member", _resolve)
    client = _make_client(fetch_guild=lambda self, gid: _coro(guild))
    result = _run(monkeypatch, client, ["--json", "member", "info", "123", "42"])
    assert result.exit_code == 0, result.output
    assert '"guild_tag": "DEV"' in result.output




@pytest.mark.parametrize("path", ["member bulk-ban", "member prune", "sticker delete"])
def test_readonly_denies_new_mutating_commands(path):
    from discli.security import DEFAULT_PROFILES

    allowed = DEFAULT_PROFILES["readonly"]["allowed"]
    assert not any(path == a or path.startswith(a + " ") for a in allowed)


@pytest.mark.parametrize("path", ["sticker list", "member search", "member bulk-ban", "member prune", "sticker delete"])
def test_moderation_allows_new_moderation_commands(path):
    from discli.security import DEFAULT_PROFILES

    allowed = DEFAULT_PROFILES["moderation"]["allowed"]
    assert any(path == a or path.startswith(a + " ") for a in allowed)


def test_new_destructive_commands_are_registered():
    from discli.security import DESTRUCTIVE_COMMANDS

    assert {"member bulk-ban", "member prune", "sticker delete"} <= DESTRUCTIVE_COMMANDS
