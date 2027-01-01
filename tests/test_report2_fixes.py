"""Regression tests for the defects in report-2.md (voice and TTS excluded)."""

import asyncio

import click
import discord
import pytest
from click.testing import CliRunner

from discli.cli import main
from discli.client import _run
from discli.commands.interact import _load_spec
from discli.interact_engine import InteractEngine, InteractError




def test_run_converts_interact_error_to_click_exception():
    async def boom():
        raise InteractError("All pages of a dashboard must use the same layout")

    ctx = click.Context(click.Command("x"))
    with pytest.raises(click.ClickException, match="same layout"):
        _run(ctx, boom())


def test_load_spec_reports_bad_json(tmp_path):
    bad = tmp_path / "spec.json"
    bad.write_text("{not json")
    with pytest.raises(InteractError, match="Could not read spec file"):
        _load_spec(str(bad), top=("dashboard_id",))


def test_load_spec_reports_missing_top_level_key(tmp_path):
    spec = tmp_path / "spec.json"
    spec.write_text("{}")
    with pytest.raises(InteractError, match="dashboard_id"):
        _load_spec(str(spec), top=("dashboard_id",))


def test_load_spec_reports_missing_step_field(tmp_path):
    spec = tmp_path / "wf.json"
    spec.write_text('{"workflow_id": "w", "steps": [{"step_id": "a"}]}')
    with pytest.raises(InteractError, match=r"steps\[0\].*step_type"):
        _load_spec(str(spec), top=("workflow_id",), items=("steps", ("step_id", "step_type")))


def test_load_spec_accepts_valid_file(tmp_path):
    spec = tmp_path / "wf.json"
    spec.write_text('{"workflow_id": "w", "steps": [{"step_id": "a", "step_type": "text"}]}')
    raw = _load_spec(str(spec), top=("workflow_id",), items=("steps", ("step_id", "step_type")))
    assert raw["workflow_id"] == "w"




class _Component:
    def __init__(self, custom_id=None, children=()):
        self.custom_id = custom_id
        self.children = list(children)


class _Msg:
    def __init__(self, mid, components=()):
        self.id = mid
        self.components = list(components)
        self.deleted = False

    async def delete(self):
        self.deleted = True


class _Channel:
    name = "tests"

    def __init__(self, messages):
        self._messages = messages

    def history(self, limit=100):
        async def gen():
            for m in self._messages[:limit]:
                yield m

        return gen()

    async def fetch_message(self, mid):
        raise discord.NotFound(_FakeResponse(), "gone")


class _FakeResponse:
    status = 404
    reason = "Not Found"


def test_dashboard_delete_removes_message_found_by_custom_id():
    dash = _Msg(1, [_Component(children=[_Component("dash:abc123:next")])])
    other = _Msg(2, [_Component("dash:zzz:next")])
    channel = _Channel([other, dash])

    asyncio.run(InteractEngine().dashboard_delete("abc123", channel))

    assert dash.deleted is True
    assert other.deleted is False


def test_dashboard_delete_unknown_id_fails_instead_of_claiming_success():
    channel = _Channel([_Msg(2, [_Component("dash:zzz:next")])])
    with pytest.raises(InteractError, match="not found"):
        asyncio.run(InteractEngine().dashboard_delete("fake-id-123", channel))




def test_short_help_flag_is_accepted_everywhere():
    root = CliRunner().invoke(main, ["-h"])
    sub = CliRunner().invoke(main, ["message", "send", "-h"])
    assert root.exit_code == 0 and "Usage" in root.output
    assert sub.exit_code == 0 and "Usage" in sub.output




class _WidgetErr(discord.HTTPException):
    def __init__(self):
        self.code = 50004
        self.status = 403
        self.text = "Widget Disabled"


def _widget_client(settings_enabled):
    class _Http:
        async def request(self, route, **kwargs):
            if route.path.endswith("widget.json"):
                raise _WidgetErr()
            return {"enabled": settings_enabled}

    class _Guild:
        id = 123
        name = "Test"

    class FakeClient:
        def __init__(self, *, intents):
            self.http = _Http()
            self.user = None

        async def login(self, token):
            return None

        async def close(self):
            return None

    async def _fetch_guild(self, gid):
        return _Guild()

    FakeClient.fetch_guild = _fetch_guild
    return FakeClient


def test_widget_show_distinguishes_propagating_from_disabled(monkeypatch):
    monkeypatch.setattr("discli.client.discord.Client", _widget_client(True))
    monkeypatch.setattr("discli.commands.server.resolve_guild", _async_return(_Guild()))
    result = CliRunner().invoke(main, ["--token", "t", "server", "widget", "show", "123"])
    assert result.exit_code != 0
    assert "not published yet" in result.output
    assert "disabled" not in result.output


def test_widget_show_still_reports_disabled_when_settings_are_off(monkeypatch):
    monkeypatch.setattr("discli.client.discord.Client", _widget_client(False))
    monkeypatch.setattr("discli.commands.server.resolve_guild", _async_return(_Guild()))
    result = CliRunner().invoke(main, ["--token", "t", "server", "widget", "show", "123"])
    assert result.exit_code != 0
    assert "widget is disabled" in result.output


class _Guild:
    id = 123
    name = "Test"


def _async_return(value):
    async def inner(client, identifier):
        return value

    return inner




def test_permission_overwrite_names_include_view_channel():
    names = {
        p for p in dir(discord.PermissionOverwrite)
        if isinstance(getattr(discord.PermissionOverwrite, p), property)
    }
    assert "view_channel" in names
    assert "read_messages" in names




def test_bot_identity_accepts_avatar_without_nick(monkeypatch, tmp_path):
    import discli.commands.bot as bot

    avatar = tmp_path / "a.png"
    avatar.write_bytes(b"\x89PNG\r\n\x1a\n")
    ran = []
    monkeypatch.setattr(bot, "run_rest", lambda ctx, action: ran.append(True))
    result = CliRunner().invoke(main, ["--token", "t", "bot", "identity", "set", "--avatar", str(avatar)])
    assert result.exit_code == 0, result.output
    assert ran == [True]
