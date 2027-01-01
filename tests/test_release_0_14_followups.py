"""Regression tests for the 0.14.0 review fixes and issues #1, #19, #40, and #41."""

import inspect
import json
import os
from types import SimpleNamespace

import click
import discord
import pytest

from discli import security
from discli.commands import message as message_mod
from discli.commands import server_spec
from discli.commands.doctor import _check_config_permissions
from discli.commands.schedule import run_action
from discli.errors import explain_discord_error
from discli.utils import fetch_forwarded_copy, serialize_mentions


def _embed(**kwargs):
    embed = discord.Embed(title=kwargs.get("title"), description=kwargs.get("description"))
    for name, value in kwargs.get("fields", []):
        embed.add_field(name=name, value=value)
    if "footer" in kwargs:
        embed.set_footer(text=kwargs["footer"])
    if "author" in kwargs:
        embed.set_author(name=kwargs["author"])
    return message_mod._embed_to_dict(embed)


@pytest.mark.parametrize(
    ("embeds", "expected"),
    [
        ([], ""),
        ([{}], ""),
        ([{"title": "T"}], "[T]"),
        ([{"fields": [("a", "1"), ("b", "2")]}], "a: 1 | b: 2"),
        (
            [{"author": "A", "title": "T", "description": "D", "fields": [("a", "1")], "footer": "F"}],
            "A | [T] | D | a: 1 | (F)",
        ),
        ([{"title": "one"}, {}, {"title": "two"}], "[one] [two]"),
    ],
)
def test_format_embeds_plain(embeds, expected):
    assert message_mod._format_embeds_plain([_embed(**e) for e in embeds]) == expected


def test_embed_search_text_covers_every_part():
    text = message_mod._embed_search_text(
        _embed(author="A", title="T", description="D", fields=[("name", "value")], footer="F")
    )
    assert set(text.split()) == {"A", "T", "D", "name", "value", "F"}


def test_embed_only_message_has_no_dangling_colon():
    assert message_mod._author_and_content({"author": "Bot", "content": ""}) == "Bot"
    assert message_mod._author_and_content({"author": "Bot", "content": "hi"}) == "Bot: hi"


def test_serialize_mentions():
    class User:
        id = 444

        def __str__(self):
            return "john"

    assert serialize_mentions(SimpleNamespace(mentions=[User()])) == [{"id": "444", "name": "john"}]
    assert serialize_mentions(SimpleNamespace(mentions=[])) == []


@pytest.mark.asyncio
async def test_forwarded_copy_uses_parsed_snapshots_without_a_request():
    """A request here would drop the whole `listen` event whenever it failed."""
    snapshot = SimpleNamespace(
        content="hello",
        attachments=[SimpleNamespace(id=1, filename="a.png", url="u")],
        embeds=[],
    )
    msg = SimpleNamespace(id=9, flags=SimpleNamespace(value=1 << 14), message_snapshots=[snapshot])
    copied = await fetch_forwarded_copy(None, 1, msg)
    assert copied == {
        "content": "hello",
        "attachments": [{"id": "1", "filename": "a.png", "url": "u"}],
        "embeds": [],
    }


def test_every_server_spec_field_is_a_real_guild_edit_argument():
    """Fakes accept any keyword, so check the names against discord.py itself."""
    accepted = set(inspect.signature(discord.Guild.edit).parameters)
    used = {server_spec.GUILD_EDIT_KWARGS.get(f, f) for f in server_spec.GUILD_FIELDS}
    assert used <= accepted


def test_scheduled_destructive_action_fails_instead_of_prompting(monkeypatch):
    monkeypatch.setattr(click, "confirm", lambda *a, **k: pytest.fail("prompted with nobody there"))
    monkeypatch.setattr(security, "audit_log", lambda *a, **k: None)
    monkeypatch.setattr(security, "_load_permissions", lambda: {"active_profile": "full"})

    ok, detail = run_action(["message", "delete", "1", "2"])

    assert ok is False
    assert "cannot run from a schedule" in detail
    assert security.unattended.get() is False


def test_unmapped_discord_code_keeps_discords_own_message():
    exc = discord.HTTPException(
        SimpleNamespace(status=400, reason="Bad Request"),
        {"code": 30013, "message": "Maximum number of guild channels reached (500)"},
    )
    assert "Maximum number of guild channels reached" in explain_discord_error(exc)


@pytest.mark.skipif(os.name == "nt", reason="POSIX file permissions not applicable on Windows")
@pytest.mark.parametrize(("mode", "ok"), [(0o600, True), (0o644, False), (0o640, False)])
def test_doctor_reports_loose_config_permissions(tmp_path, mode, ok):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"token": "x"}))
    path.chmod(mode)
    check = _check_config_permissions(path)
    assert check.ok is ok
    assert ("chmod 600" in (check.hint or "")) is not ok


def test_doctor_skips_the_permission_check_without_a_config(tmp_path):
    assert _check_config_permissions(tmp_path / "missing.json") is None
