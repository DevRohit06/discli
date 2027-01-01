"""Tests for the three live-test bugs from the 2026-12-13 command report.

1. ``event create`` — Discord answers 400 (50035) when ``privacy_level`` is
   missing, and discli never sent it, so every create failed. discord.py also
   refuses naive datetimes before any request goes out, which the offset-less
   examples in the docs hit.
2. ``emoji rename`` — the PATCH lands, then discord.py rebuilds the return
   value through ``Emoji.guild`` (a Gateway-cache lookup) and raises
   ``AttributeError`` on a cold REST session, reporting failure for a rename
   that actually succeeded.
3. ``voice where`` — ``guild.voice_states`` was removed in discord.py 2.x;
   the cache lives in ``guild._voice_states``. serve's ``voice_where`` action
   carries the same defect but is a closure inside ``serve_cmd`` and
   unreachable from a test, so only the CLI side is pinned here.
"""

import json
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
    async def _inner():
        return value

    return _inner()


def _run(monkeypatch, client, argv):
    monkeypatch.setattr("discli.client.discord.Client", client)
    return CliRunner().invoke(main, ["--token", "token", *argv])


def _guild_client(guild):
    return _make_client(fetch_guild=lambda self, gid: _coro(guild))


class _FakeVoiceChannel(discord.VoiceChannel):
    """Bypass discord.py's __init__; only resolve_channel's isinstance runs."""

    def __init__(self, channel_id=11, name="Lounge"):
        self.id = channel_id
        self.name = name




class _EventGuild:
    name = "Test"
    id = 123

    def __init__(self):
        self.created = None

    async def create_scheduled_event(self, **kwargs):
        self.created = kwargs
        return SimpleNamespace(id=9, name=kwargs["name"])


class _FakeEvent:
    def __init__(self, event_id=55, name="Hangout", end_time=None):
        self.id = event_id
        self.name = name
        self.end_time = end_time
        self.edited = None

    async def edit(self, **kwargs):
        self.edited = kwargs
        return SimpleNamespace(id=self.id, name=kwargs.get("name", self.name))


class _EventEditGuild:
    name = "Test"

    def __init__(self, event):
        self._event = event

    async def fetch_scheduled_event(self, event_id):
        return self._event


def test_event_create_sends_the_required_privacy_level(monkeypatch):
    """Discord rejects event creation without privacy_level (400 / 50035)."""
    guild = _EventGuild()
    client = _make_client(
        fetch_guild=lambda self, gid: _coro(guild),
        fetch_channel=lambda self, cid: _coro(_FakeVoiceChannel()),
    )
    result = _run(
        monkeypatch,
        client,
        [
            "event", "create", "123", "Game Night", "2026-04-01T18:00:00+03:00",
            "--channel", "11",
        ],
    )

    assert result.exit_code == 0, result.output
    assert guild.created["privacy_level"] is discord.PrivacyLevel.guild_only
    # An explicit offset must survive parsing untouched.
    assert guild.created["start_time"].utcoffset().total_seconds() == 3 * 3600


def test_event_create_treats_a_bare_timestamp_as_utc(monkeypatch):
    """discord.py raises on naive datetimes before sending anything."""
    guild = _EventGuild()
    client = _make_client(
        fetch_guild=lambda self, gid: _coro(guild),
        fetch_channel=lambda self, cid: _coro(_FakeVoiceChannel()),
    )
    result = _run(
        monkeypatch,
        client,
        [
            "event", "create", "123", "Game Night", "2026-04-01T18:00:00",
            "--end-time", "2026-04-01T20:00:00",
            "--channel", "11",
        ],
    )

    assert result.exit_code == 0, result.output
    start = guild.created["start_time"]
    end = guild.created["end_time"]
    assert start.tzinfo is not None
    assert start.utcoffset().total_seconds() == 0
    assert end.tzinfo is not None
    assert end.utcoffset().total_seconds() == 0


def test_event_create_rejects_an_unparseable_time(monkeypatch):
    guild = _EventGuild()
    client = _make_client(
        fetch_guild=lambda self, gid: _coro(guild),
        fetch_channel=lambda self, cid: _coro(_FakeVoiceChannel()),
    )
    result = _run(
        monkeypatch,
        client,
        ["event", "create", "123", "Game Night", "not-a-date", "--channel", "11"],
    )

    assert result.exit_code != 0
    assert "Invalid start time format" in result.output
    assert guild.created is None


def test_event_edit_treats_a_bare_timestamp_as_utc(monkeypatch):
    event = _FakeEvent()
    guild = _EventEditGuild(event)

    result = _run(
        monkeypatch,
        _guild_client(guild),
        ["event", "edit", "123", "55", "--start-time", "2026-04-01T18:00:00"],
    )

    assert result.exit_code == 0, result.output
    start = event.edited["start_time"]
    assert start.tzinfo is not None
    assert start.utcoffset().total_seconds() == 0




class _FakeEmoji:
    def __init__(self, emoji_id=7, name="party", animated=False):
        self.id = emoji_id
        self.name = name
        self.animated = animated
        self.available = True
        self.managed = False
        self.url = f"https://cdn.discordapp.com/emojis/{emoji_id}.png"

    def __str__(self):
        return f"<:{self.name}:{self.id}>"


class _FakeHttp:
    def __init__(self, emoji):
        self._emoji = emoji
        self.calls = []

    async def edit_custom_emoji(self, guild_id, emoji_id, *, payload, reason=None):
        self.calls.append(
            {"guild_id": guild_id, "emoji_id": emoji_id, "payload": payload, "reason": reason}
        )
        return {"id": str(emoji_id), "name": payload["name"]}


class _EmojiGuild:
    name = "Test"
    id = 123

    def __init__(self, emoji):
        self._emoji = emoji

    async def fetch_emojis(self):
        return [self._emoji]


def test_rename_goes_through_the_http_layer(monkeypatch):
    """Emoji.edit() rebuilds its result via the Gateway guild cache, which is
    empty on a one-shot REST session -- the rename succeeds server-side and
    then the reconstruction raises. The direct PATCH must be used instead."""
    emoji = _FakeEmoji()
    http = _FakeHttp(emoji)
    client = _make_client(fetch_guild=lambda self, gid: _coro(_EmojiGuild(emoji)), http=http)

    result = _run(
        monkeypatch, client, ["emoji", "rename", "123", "party", "celebrate", "--reason", "x"]
    )

    assert result.exit_code == 0, result.output
    assert len(http.calls) == 1
    assert http.calls[0]["payload"] == {"name": "celebrate"}
    assert http.calls[0]["reason"] == "x"
    assert "Renamed emoji 'party' to 'celebrate'" in result.output


def test_rename_json_reports_the_new_name_and_mention(monkeypatch):
    emoji = _FakeEmoji()
    http = _FakeHttp(emoji)
    client = _make_client(fetch_guild=lambda self, gid: _coro(_EmojiGuild(emoji)), http=http)

    result = _run(
        monkeypatch, client, ["--json", "emoji", "rename", "123", "party", "celebrate"]
    )

    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["name"] == "celebrate"
    assert data["previous_name"] == "party"
    assert data["mention"] == "<:celebrate:7>"
    # id and url do not change with a rename
    assert data["id"] == "7"
    assert data["url"] == emoji.url


def test_rename_rejects_an_unknown_emoji(monkeypatch):
    emoji = _FakeEmoji()
    http = _FakeHttp(emoji)
    client = _make_client(fetch_guild=lambda self, gid: _coro(_EmojiGuild(emoji)), http=http)

    result = _run(monkeypatch, client, ["emoji", "rename", "123", "missing", "new"])

    assert result.exit_code != 0
    assert "Emoji not found" in result.output
    assert http.calls == []




class _FakeVoiceState:
    def __init__(self, channel):
        self.channel = channel
        self.self_mute = False
        self.self_deaf = False
        self.mute = False
        self.deaf = False


def test_voice_where_reads_the_gateway_voice_state_cache(monkeypatch):
    """guild.voice_states no longer exists in discord.py 2.7; the data lives
    in guild._voice_states, populated under the voice-states intent this
    command already requests."""
    channel = SimpleNamespace(id=5, name="Lounge")
    guild = SimpleNamespace(
        id=1,
        name="Test",
        _voice_states={42: _FakeVoiceState(channel)},
        get_member=lambda uid: None,
    )
    client = _make_client(guilds=[guild])

    async def _fake_gateway(token, action, intents):
        # Run the action against the fake client, skipping the socket.
        return await action(client)

    monkeypatch.setattr("discli.client.run_gateway_action", _fake_gateway)

    result = _run(monkeypatch, client, ["voice", "where", "42"])

    assert result.exit_code == 0, result.output
    assert "#Lounge" in result.output
    assert "Test" in result.output


def test_voice_where_reports_a_user_not_in_voice(monkeypatch):
    guild = SimpleNamespace(
        id=1, name="Test", _voice_states={}, get_member=lambda uid: None
    )
    client = _make_client(guilds=[guild])

    async def _fake_gateway(token, action, intents):
        return await action(client)

    monkeypatch.setattr("discli.client.run_gateway_action", _fake_gateway)

    result = _run(monkeypatch, client, ["voice", "where", "42"])

    assert result.exit_code == 0, result.output
    assert "not in any voice channel" in result.output
