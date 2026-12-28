"""Wave 9: enum fields in `server apply` specs are matched case-insensitively.

Regression: the 2026-12-25 live failure on the "أصدقاء" server. A spec with
``"verification_level": "LOW"`` crashed apply with KeyError('LOW'), because
apply upper-cased the value and discord-py 2.7.1 names VerificationLevel
members in lowercase (none/low/medium/high/highest). The KeyError reached the
user only through the generic catch-all: "Something went wrong: 'LOW'".

After the fix, spec strings are stripped, lower-cased, and matched against
the enum's own member map through one shared helper; bad values raise
SpecValidationError (a ValueError) naming the field, the bad value, and the
valid values, and the spec is validated before any Discord API call.
"""

import json
from pathlib import Path
from types import SimpleNamespace

import discord
import pytest
from click.testing import CliRunner

from discli.cli import main
from discli.commands import server_spec as spec_mod
from discli.errors import SpecValidationError

FIXTURES = Path(__file__).with_name("fixtures")


def _coro(value):
    async def _inner():
        return value

    return _inner()


def _client(**attrs):
    class FakeClient:
        def __init__(self, *, intents):
            pass

        async def login(self, token):
            pass

        async def start(self, token):
            raise AssertionError("one-shot commands must not start Gateway")

        async def close(self):
            pass

    for name, value in attrs.items():
        setattr(FakeClient, name, value)
    return FakeClient


def _guild_client(guild):
    return _client(fetch_guild=lambda self, gid: _coro(guild))


def _run(monkeypatch, client, argv):
    monkeypatch.setattr("discli.client.discord.Client", client)
    monkeypatch.setattr("discli.security.audit_log", lambda *a, **k: None)
    return CliRunner().invoke(main, ["--token", "token", *argv])


def _apply_guild(live_verification_level="none"):
    """A fake guild whose verification level differs from the spec's, so the
    server-identity branch of apply actually plans and writes a change."""
    state = {"edited": [], "roles": [], "channels": [], "categories": []}

    class FakeGuild:
        id = 123
        name = "Test"
        description = None
        verification_level = SimpleNamespace(name=live_verification_level)
        default_notifications = SimpleNamespace(name="all_messages")
        explicit_content_filter = SimpleNamespace(name="disabled")

        async def fetch_channels(self):
            return []

        async def fetch_roles(self):
            return []

        async def create_role(self, name, **kwargs):
            state["roles"].append(name)
            return SimpleNamespace(name=name)

        async def create_text_channel(self, name, **kwargs):
            state["channels"].append(name)
            return SimpleNamespace(name=name, overwrites={})

        async def create_voice_channel(self, name, **kwargs):
            state["channels"].append(name)
            return SimpleNamespace(name=name, overwrites={})

        async def create_category(self, name, **kwargs):
            state["categories"].append(name)
            return SimpleNamespace(name=name)

        async def edit(self, **kwargs):
            state["edited"].append(kwargs)

    return FakeGuild(), state


def test_normalize_enum_value_is_case_insensitive():
    assert (
        spec_mod.normalize_enum_value("verification_level", " LOW ", discord.VerificationLevel)
        is discord.VerificationLevel.low
    )
    assert (
        spec_mod.normalize_enum_value(
            "default_message_notifications", "ONLY_MENTIONS", discord.NotificationLevel
        )
        is discord.NotificationLevel.only_mentions
    )
    assert (
        spec_mod.normalize_enum_value("explicit_content_filter", "DISABLED", discord.ContentFilter)
        is discord.ContentFilter.disabled
    )
    # enum members pass through untouched
    assert (
        spec_mod.normalize_enum_value("verification_level", discord.VerificationLevel.high,
                                      discord.VerificationLevel)
        is discord.VerificationLevel.high
    )


def test_normalize_enum_value_rejects_unknown_values():
    with pytest.raises(SpecValidationError) as exc:
        spec_mod.normalize_enum_value("verification_level", "extreme", discord.VerificationLevel)
    message = str(exc.value)
    assert "extreme" in message
    assert "verification_level" in message
    assert "none, low, medium, high, highest" in message
    # It is a ValueError, so callers catch it as bad input.
    assert isinstance(exc.value, ValueError)


def test_validate_spec_collects_every_bad_field():
    spec = {
        "server": {
            "verification_level": "extreme",
            "explicit_content_filter": "banana",
        }
    }
    with pytest.raises(SpecValidationError) as exc:
        spec_mod.validate_spec(spec)
    message = str(exc.value)
    assert "verification_level" in message and "extreme" in message
    assert "explicit_content_filter" in message and "banana" in message
    # untouched fields are not accused
    assert "default_message_notifications" not in message


def test_validate_spec_accepts_uppercase_values():
    spec = {
        "server": {
            "verification_level": " HIGH ",
            "default_message_notifications": "ALL_MESSAGES",
            "explicit_content_filter": "ALL_MEMBERS",
        }
    }
    spec_mod.validate_spec(spec)  # no raise


def test_uppercase_verification_level_applies(monkeypatch, tmp_path):
    guild, state = _apply_guild(live_verification_level="none")
    path = tmp_path / "s.json"
    path.write_text(json.dumps({
        "version": 1,
        "server": {"name": "Test", "verification_level": "LOW"},
    }), encoding="utf-8")

    result = _run(monkeypatch, _guild_client(guild), ["server", "apply", "123", str(path)])
    assert result.exit_code == 0, result.output
    assert state["edited"], "the server block was not applied"
    assert state["edited"][0]["verification_level"] is discord.VerificationLevel.low


def test_case_only_difference_is_not_a_change(monkeypatch, tmp_path):
    """Live server exports "low"; spec says "LOW". No diff, no write, no crash."""
    guild, state = _apply_guild(live_verification_level="low")
    path = tmp_path / "s.json"
    path.write_text(json.dumps({
        "version": 1,
        "server": {"name": "Test", "verification_level": "LOW"},
    }), encoding="utf-8")

    result = _run(monkeypatch, _guild_client(guild), ["server", "apply", "123", str(path)])
    assert result.exit_code == 0, result.output
    assert state["edited"] == []


def test_reconstructed_live_spec_applies_cleanly(monkeypatch):
    """The observed live command: 2 roles, 3 categories, 5 channels, and a
    server block whose verification level is the uppercase string 'LOW'."""
    guild, state = _apply_guild(live_verification_level="none")
    fixture = FIXTURES / "friends_server_spec.json"

    result = _run(monkeypatch, _guild_client(guild),
                  ["server", "apply", "123", str(fixture)])
    assert result.exit_code == 0, result.output
    assert state["roles"] == ["moderator", "vip"]
    assert state["categories"] == ["General", "Voice", "Staff"]
    assert len(state["channels"]) == 5
    assert state["edited"][0]["verification_level"] is discord.VerificationLevel.low


def test_invalid_enum_value_names_field_value_and_valid_list(monkeypatch, tmp_path):
    guild, state = _apply_guild()
    path = tmp_path / "s.json"
    path.write_text(json.dumps({
        "version": 1,
        "server": {
            "verification_level": "extreme",
            "explicit_content_filter": "banana",
        },
    }), encoding="utf-8")

    result = _run(monkeypatch, _guild_client(guild), ["server", "apply", "123", str(path)])
    assert result.exit_code == 1, result.output
    assert "Invalid value 'extreme' for field 'verification_level'" in result.output
    assert "none, low, medium, high, highest" in result.output
    assert "Invalid value 'banana' for field 'explicit_content_filter'" in result.output
    assert "disabled, no_role, all_members" in result.output
    assert state["edited"] == [], "a bad spec must not write anything"


def test_enum_errors_do_not_reach_the_catch_all(monkeypatch, tmp_path):
    """Before the fix, this spec produced the generic 'Something went wrong'
    message with no hint which value was bad."""
    guild, _ = _apply_guild()
    path = tmp_path / "s.json"
    path.write_text(json.dumps({
        "version": 1,
        "server": {"verification_level": "LOWEST"},
    }), encoding="utf-8")

    result = _run(monkeypatch, _guild_client(guild), ["server", "apply", "123", str(path)])
    assert result.exit_code == 1, result.output
    assert "Something went wrong" not in result.output
    assert "verification_level" in result.output
    assert "Valid values: none, low, medium, high, highest" in result.output


def test_dry_run_of_bad_spec_fails_before_any_write(monkeypatch, tmp_path):
    guild, state = _apply_guild()
    path = tmp_path / "s.json"
    path.write_text(json.dumps({
        "version": 1,
        "server": {"verification_level": "extreme"},
    }), encoding="utf-8")

    result = _run(monkeypatch, _guild_client(guild),
                  ["server", "apply", "123", str(path), "--dry-run"])
    assert result.exit_code == 1, result.output
    assert "Invalid value 'extreme'" in result.output
    assert state["edited"] == []
