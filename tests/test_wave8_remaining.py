"""Tests for the remaining API-surface items: soundboard, server widget,
event subscribers, voice set-status, bot whoami / identity set, invite
--role, and message forward --only.

All one-shot REST; every fake client asserts that ``start()`` is never called.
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


def _run(monkeypatch, client, argv, input=None):
    monkeypatch.setattr("discli.client.discord.Client", client)
    return CliRunner().invoke(main, ["--token", "token", *argv], input=input)


class _Http:
    """Records raw HTTP calls and returns canned responses by route path."""

    def __init__(self, responses=None):
        self.calls = []
        self.responses = responses or {}

    async def request(self, route, **kwargs):
        self.calls.append((route.method, route.path, kwargs))
        return self.responses.get(route.path)

    async def send_soundboard_sound(self, channel_id, **payload):
        self.calls.append(("SOUND", channel_id, payload))


class _Guild:
    def __init__(self, name="Test", guild_id=123, sounds=(), events=()):
        self.name = name
        self.id = guild_id
        self._sounds = list(sounds)
        self._events = list(events)
        self.created = None

    async def fetch_soundboard_sounds(self):
        return self._sounds

    async def create_soundboard_sound(self, **kwargs):
        self.created = kwargs
        return SimpleNamespace(id=88, name=kwargs["name"], volume=kwargs["volume"], emoji=None, available=True)

    async def fetch_scheduled_event(self, eid):
        for e in self._events:
            if e.id == eid:
                return e
        raise discord.NotFound(SimpleNamespace(status=404, reason="nf"), "nope")


def _sound(sid=7, name="airhorn"):
    async def _delete(reason=None):
        _sound.deleted.append(reason)

    s = SimpleNamespace(id=sid, name=name, volume=1.0, emoji=None, available=True, delete=_delete)
    return s


_sound.deleted = []


class _VC(discord.VoiceChannel):
    def __init__(self, cid=55, name="lobby"):
        self.id = cid
        self.name = name




def test_soundboard_list_outputs_json(monkeypatch):
    guild = _Guild(sounds=[_sound()])
    client = _make_client(fetch_guild=lambda self, gid: _coro(guild))
    result = _run(monkeypatch, client, ["--json", "soundboard", "list", "123"])
    assert result.exit_code == 0, result.output
    assert '"name": "airhorn"' in result.output


def test_soundboard_upload_rejects_bad_extension(monkeypatch, tmp_path):
    f = tmp_path / "s.wav"
    f.write_bytes(b"x")
    result = _run(monkeypatch, _make_client(), ["soundboard", "upload", "123", "horn", str(f)])
    assert result.exit_code != 0
    assert "mp3 or .ogg" in result.output


def test_soundboard_upload_rejects_oversized(monkeypatch, tmp_path):
    f = tmp_path / "s.mp3"
    f.write_bytes(b"0" * (512 * 1024 + 1))
    result = _run(monkeypatch, _make_client(), ["soundboard", "upload", "123", "horn", str(f)])
    assert result.exit_code != 0
    assert "512 KB" in result.output


def test_soundboard_upload_sends_bytes(monkeypatch, tmp_path):
    f = tmp_path / "s.ogg"
    f.write_bytes(b"ogg-bytes")
    guild = _Guild()
    client = _make_client(fetch_guild=lambda self, gid: _coro(guild))
    result = _run(monkeypatch, client, ["soundboard", "upload", "123", "horn", str(f), "--volume", "0.5"])
    assert result.exit_code == 0, result.output
    assert guild.created["sound"] == b"ogg-bytes"
    assert guild.created["volume"] == 0.5


def test_soundboard_delete_requires_confirmation(monkeypatch):
    guild = _Guild(sounds=[_sound()])
    client = _make_client(fetch_guild=lambda self, gid: _coro(guild))
    result = _run(monkeypatch, client, ["soundboard", "delete", "123", "airhorn"], input="n\n")
    assert result.exit_code != 0
    assert _sound.deleted == []


def test_soundboard_delete_by_name_with_yes(monkeypatch):
    _sound.deleted.clear()
    guild = _Guild(sounds=[_sound()])
    client = _make_client(fetch_guild=lambda self, gid: _coro(guild))
    result = _run(monkeypatch, client, ["--yes", "soundboard", "delete", "123", "airhorn"])
    assert result.exit_code == 0, result.output
    assert _sound.deleted == [None]


def test_soundboard_play_sends_sound_id(monkeypatch):
    http = _Http()
    guild = _Guild(sounds=[_sound(sid=7)])
    channel = _VC()
    client = _make_client(
        fetch_guild=lambda self, gid: _coro(guild),
        fetch_channel=lambda self, cid: _coro(channel),
        http=http,
    )
    result = _run(monkeypatch, client, ["soundboard", "play", "123", "55", "airhorn"])
    assert result.exit_code == 0, result.output
    assert http.calls == [("SOUND", 55, {"sound_id": "7"})]




def test_server_widget_show_reads_widget_json(monkeypatch):
    http = _Http({"/guilds/{guild_id}/widget.json": {
        "id": "123", "name": "Srv", "instant_invite": "https://discord.gg/x",
        "presence_count": 4, "channels": [{"id": "9", "name": "vc", "position": 0}], "members": [],
    }})
    guild = _Guild()
    client = _make_client(fetch_guild=lambda self, gid: _coro(guild), http=http)
    result = _run(monkeypatch, client, ["--json", "server", "widget", "show", "123"])
    assert result.exit_code == 0, result.output
    assert '"presence_count": 4' in result.output
    assert http.calls[0][0] == "GET"


def test_server_widget_edit_patches_settings(monkeypatch):
    http = _Http({"/guilds/{guild_id}/widget": {"enabled": True, "channel_id": None}})
    guild = _Guild()
    client = _make_client(fetch_guild=lambda self, gid: _coro(guild), http=http)
    result = _run(monkeypatch, client, ["server", "widget", "edit", "123", "--enabled"])
    assert result.exit_code == 0, result.output
    method, path, kwargs = http.calls[0]
    assert (method, path) == ("PATCH", "/guilds/{guild_id}/widget")
    assert kwargs["json"] == {"enabled": True}


def test_server_widget_edit_requires_an_option(monkeypatch):
    result = _run(monkeypatch, _make_client(), ["server", "widget", "edit", "123"])
    assert result.exit_code != 0




class _Event:
    def __init__(self, eid, users):
        self.id = eid
        self._users = users

    def users(self, *, limit=None, **_):
        async def _gen():
            for u in self._users[: limit or len(self._users)]:
                yield u

        return _gen()


def test_event_subscribers_lists_users(monkeypatch):
    users = [SimpleNamespace(id=1, __str__=None)]

    class _U:
        id = 1

        def __str__(self):
            return "alice"

    guild = _Guild(events=[_Event(42, [_U()])])
    client = _make_client(fetch_guild=lambda self, gid: _coro(guild))
    result = _run(monkeypatch, client, ["--json", "event", "subscribers", "123", "42"])
    assert result.exit_code == 0, result.output
    assert '"name": "alice"' in result.output




def test_voice_set_status_puts_status(monkeypatch):
    http = _Http()
    client = _make_client(fetch_channel=lambda self, cid: _coro(_VC()), http=http)
    result = _run(monkeypatch, client, ["voice", "set-status", "55", "ranked, 2 more"])
    assert result.exit_code == 0, result.output
    method, path, kwargs = http.calls[0]
    assert (method, path) == ("PUT", "/channels/{channel_id}/voice-status")
    assert kwargs["json"] == {"status": "ranked, 2 more"}


def test_voice_set_status_rejects_long_text(monkeypatch):
    result = _run(monkeypatch, _make_client(), ["voice", "set-status", "55", "x" * 501])
    assert result.exit_code != 0
    assert "500" in result.output


def test_voice_set_status_text_and_clear_conflict(monkeypatch):
    result = _run(monkeypatch, _make_client(), ["voice", "set-status", "55", "x", "--clear"])
    assert result.exit_code != 0


def test_voice_set_status_clear_sends_null(monkeypatch):
    http = _Http()
    client = _make_client(fetch_channel=lambda self, cid: _coro(_VC()), http=http)
    result = _run(monkeypatch, client, ["voice", "set-status", "55", "--clear"])
    assert result.exit_code == 0, result.output
    assert http.calls[0][2]["json"] == {"status": None}




def test_bot_whoami_lists_guild_permissions(monkeypatch):
    http = _Http({
        "/users/@me": {"id": "99", "username": "discli", "bot": True},
        "/users/@me/guilds": [{"id": "1", "name": "Srv", "owner": False, "permissions": "8"}],
    })
    client = _make_client(http=http)
    result = _run(monkeypatch, client, ["--json", "bot", "whoami"])
    assert result.exit_code == 0, result.output
    assert '"permissions": "8"' in result.output
    assert '"username": "discli"' in result.output


def test_bot_identity_set_needs_something(monkeypatch):
    result = _run(monkeypatch, _make_client(), ["bot", "identity", "set"])
    assert result.exit_code != 0


def test_bot_identity_nick_needs_server(monkeypatch):
    result = _run(monkeypatch, _make_client(), ["bot", "identity", "set", "--nick", "x"])
    assert result.exit_code != 0
    assert "--server" in result.output


def test_bot_identity_set_nick_in_server(monkeypatch):
    calls = []

    class _HTTP(_Http):
        async def edit_my_member(self, guild_id, *, nick=None, reason=None, **_):
            calls.append((guild_id, nick, reason))

    guild = _Guild()
    client = _make_client(fetch_guild=lambda self, gid: _coro(guild), http=_HTTP())
    result = _run(monkeypatch, client, ["bot", "identity", "set", "--server", "123", "--nick", "Helper"])
    assert result.exit_code == 0, result.output
    assert calls == [(123, "Helper", None)]


def test_bot_identity_set_avatar_uploads_bytes(monkeypatch, tmp_path):
    f = tmp_path / "a.png"
    f.write_bytes(b"png")
    seen = {}

    class _User:
        async def edit(self, **kwargs):
            seen.update(kwargs)

    client = _make_client()

    # The avatar path reads client.user, so the fake class carries one.
    class _Client2(client):
        user = _User()

    result = _run(monkeypatch, _Client2, ["bot", "identity", "set", "--avatar", str(f)])
    assert result.exit_code == 0, result.output
    assert seen == {"avatar": b"png"}




class _Role:
    def __init__(self, rid, name):
        self.id = rid
        self.name = name


class _Chan(discord.TextChannel):
    def __init__(self):
        self.id = 10
        self.name = "general"
        self.guild_id = 123


async def _get_channel(channel_id):
    return {"id": str(channel_id), "guild_id": "123", "type": 0, "name": "general"}


def test_invite_create_with_role_posts_role_ids(monkeypatch):
    http = _Http({"/channels/{channel_id}/invites": {"code": "abc"}})
    http.get_channel = _get_channel
    guild = _Guild()
    guild.roles = [_Role(77, "Member")]

    async def _get_roles(guild_id):
        return [{"id": "77", "permissions": "0"}]

    http.get_roles = _get_roles

    async def _roles(self, identifier):
        return _Role(77, "Member")

    monkeypatch.setattr("discli.commands.invite.resolve_role", _roles)
    client = _make_client(
        fetch_channel=lambda self, cid: _coro(_Chan()),
        fetch_guild=lambda self, gid: _coro(guild),
        http=http,
    )
    result = _run(monkeypatch, client, ["--json", "invite", "create", "10", "--role", "Member"])
    assert result.exit_code == 0, result.output
    method, path, kwargs = http.calls[0]
    assert (method, path) == ("POST", "/channels/{channel_id}/invites")
    assert kwargs["json"]["role_ids"] == [77]
    assert '"url": "https://discord.gg/abc"' in result.output


def test_invite_create_refuses_privileged_role(monkeypatch):
    http = _Http({"/channels/{channel_id}/invites": {"code": "abc"}})
    http.get_channel = _get_channel

    async def _get_roles(guild_id):
        return [{"id": "77", "permissions": str(1 << 3)}]  # ADMINISTRATOR

    http.get_roles = _get_roles
    guild = _Guild()
    guild.roles = [_Role(77, "Admin")]

    async def _roles(self, identifier):
        return _Role(77, "Admin")

    monkeypatch.setattr("discli.commands.invite.resolve_role", _roles)
    client = _make_client(
        fetch_channel=lambda self, cid: _coro(_Chan()),
        fetch_guild=lambda self, gid: _coro(guild),
        http=http,
    )
    result = _run(monkeypatch, client, ["invite", "create", "10", "--role", "Admin"])
    assert result.exit_code != 0
    assert "privileged" in result.output
    assert not any(call[0] == "POST" for call in http.calls)




class _RawForwardHttp(_Http):
    """Echoes the forward's selection into message_snapshots, as Discord does.

    ``empty_copy=True`` simulates a copy that dropped the selection.
    """

    def __init__(self, message, empty_copy=False):
        super().__init__()
        self._message = message
        self._empty_copy = empty_copy

    async def request(self, route, **kwargs):
        self.calls.append((route.method, route.path, kwargs))
        if route.path != "/channels/{channel_id}/messages":
            return None
        ref = kwargs["json"]["message_reference"]
        only = ref.get("forward_only", {})
        copied_atts = [] if self._empty_copy else [{"id": i} for i in only.get("attachment_ids", [])]
        copied_embeds = [] if self._empty_copy else [{"title": "t"} for _ in only.get("embed_indices", [])]
        return {
            "id": "900",
            "content": "",
            "attachments": [],
            "embeds": [],
            "message_snapshots": [{"message": {"content": "src", "attachments": copied_atts, "embeds": copied_embeds}}],
        }

    async def get_channel(self, channel_id):
        return {"id": str(channel_id), "guild_id": "123", "type": 0, "name": "src"}

    async def get_message(self, channel_id, message_id):
        return self._message


def _fwd_client(http):
    channels = {"10": _Chan(), "20": _Chan()}
    return _make_client(fetch_channel=lambda self, cid: _coro(channels[str(cid)]), http=http)


class _Chan:
    """Resolved channel without guild_id, like a one-shot REST session."""

    def __init__(self):
        self.id = 10
        self.name = "ch"


def _msg(attachments=(), embeds=()):
    return {
        "id": "555", "type": 0,
        "attachments": [{"id": str(i)} for i in attachments],
        "embeds": [{} for _ in embeds],
    }


def test_forward_only_empty_copy_fails_loudly(monkeypatch):
    http = _RawForwardHttp(_msg(attachments=[1]), empty_copy=True)
    result = _run(monkeypatch, _fwd_client(http),
                  ["message", "forward", "10", "555", "20", "--only", "attachments"])
    assert result.exit_code != 0
    assert "900" in result.output
    assert "did not reach the copy" in result.output


def test_forward_only_attachments_by_id(monkeypatch):
    http = _RawForwardHttp(_msg(attachments=[1, 2]))
    result = _run(monkeypatch, _fwd_client(http),
                  ["--json", "message", "forward", "10", "555", "20", "--only", "attachments", "--attachment-id", "2"])
    assert result.exit_code == 0, result.output
    ref = http.calls[0][2]["json"]["message_reference"]
    assert ref["type"] == 1
    assert ref["guild_id"] == "123"
    assert ref["forward_only"] == {"attachment_ids": ["2"]}


def test_forward_only_all_embeds_when_no_index(monkeypatch):
    http = _RawForwardHttp(_msg(embeds=[1, 2, 3]))
    result = _run(monkeypatch, _fwd_client(http), ["message", "forward", "10", "555", "20", "--only", "embed"])
    assert result.exit_code == 0, result.output
    assert http.calls[0][2]["json"]["message_reference"]["forward_only"] == {"embed_indices": [0, 1, 2]}


def test_forward_only_output_reports_copied_snapshot(monkeypatch):
    http = _RawForwardHttp(_msg(attachments=[7]))
    result = _run(monkeypatch, _fwd_client(http), ["--json", "message", "forward", "10", "555", "20", "--only", "attachments"])
    assert result.exit_code == 0, result.output
    assert '"forwarded"' in result.output
    assert '"id": "7"' in result.output


def test_message_get_shows_forwarded_copy(monkeypatch):
    class _Flags:
        value = 1 << 14

    class _Author:
        id = 1

        def __str__(self):
            return "bob"

    class _Msg:
        id = 900
        content = ""
        created_at = __import__("datetime").datetime(2026, 1, 1)
        attachments = []
        embeds = []
        reference = None
        jump_url = "x"
        author = _Author()
        flags = _Flags()

    class _Ch2:
        id = 20

        async def fetch_message(self, mid):
            return _Msg()

    http = _Http()

    async def _get_message(channel_id, message_id):
        return {"message_snapshots": [{"message": {"content": "hello", "attachments": [{"id": "1", "filename": "a.png", "url": "u"}], "embeds": []}}]}

    http.get_message = _get_message
    client = _make_client(fetch_channel=lambda self, cid: _coro(_Ch2()), http=http)
    result = _run(monkeypatch, client, ["--json", "message", "get", "20", "900"])
    assert result.exit_code == 0, result.output
    assert '"forwarded"' in result.output
    assert '"content": "hello"' in result.output


def test_forward_only_all_attachments_when_no_ids(monkeypatch):
    http = _RawForwardHttp(_msg(attachments=[4, 5]))
    result = _run(monkeypatch, _fwd_client(http), ["message", "forward", "10", "555", "20", "--only", "attachments"])
    assert result.exit_code == 0, result.output
    assert http.calls[0][2]["json"]["message_reference"]["forward_only"] == {"attachment_ids": ["4", "5"]}


def test_forward_rejects_unknown_attachment(monkeypatch):
    http = _RawForwardHttp(_msg(attachments=[1]))
    result = _run(monkeypatch, _fwd_client(http),
                  ["message", "forward", "10", "555", "20", "--only", "attachments", "--attachment-id", "99"])
    assert result.exit_code != 0
    assert http.calls == []


def test_forward_rejects_index_out_of_range(monkeypatch):
    http = _RawForwardHttp(_msg(embeds=[1]))
    result = _run(monkeypatch, _fwd_client(http),
                  ["message", "forward", "10", "555", "20", "--only", "embed", "--embed-index", "5"])
    assert result.exit_code != 0
    assert http.calls == []


def test_forward_id_flag_needs_matching_only(monkeypatch):
    result = _run(monkeypatch, _fwd_client(_RawForwardHttp(_msg())),
                  ["message", "forward", "10", "555", "20", "--attachment-id", "1"])
    assert result.exit_code != 0
    assert "--only attachments" in result.output


def test_server_widget_show_disabled_gives_hint(monkeypatch):
    class _Err(discord.HTTPException):
        def __init__(self):
            self.code = 50004
            self.status = 403
            self.text = "Widget Disabled"

    class _H(_Http):
        async def request(self, route, **kwargs):
            raise _Err()

    guild = _Guild()
    client = _make_client(fetch_guild=lambda self, gid: _coro(guild), http=_H())
    result = _run(monkeypatch, client, ["server", "widget", "show", "123"])
    assert result.exit_code != 0
    assert "server widget edit" in result.output




@pytest.mark.parametrize("path", ["soundboard delete", "soundboard upload", "soundboard play"])
def test_readonly_denies_soundboard_writes(path):
    from discli.security import DEFAULT_PROFILES

    allowed = DEFAULT_PROFILES["readonly"]["allowed"]
    assert not any(path == a or path.startswith(a + " ") for a in allowed)


def test_soundboard_delete_is_destructive():
    from discli.security import DESTRUCTIVE_COMMANDS

    assert "soundboard delete" in DESTRUCTIVE_COMMANDS
