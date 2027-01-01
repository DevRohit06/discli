"""Failures must read as plain sentences, never as raw codes or tracebacks."""

import asyncio
import socket
from types import SimpleNamespace

import aiohttp
import click
import discord
import pytest
from click.testing import CliRunner

from discli import client
from discli.cli import main
from discli.config import load_config, save_config
from discli.errors import (
    NETWORK_MESSAGE,
    TOKEN_MESSAGE,
    describe_unexpected,
    explain_discord_error,
    is_network_error,
)


def _http_error(status: int, body) -> discord.HTTPException:
    response = SimpleNamespace(status=status, reason="reason")
    return discord.HTTPException(response, body)




@pytest.mark.parametrize(
    "code, fragment",
    [
        (10003, "channel does not exist"),
        (10007, "not in this server"),
        (10008, "message does not exist"),
        (10011, "role does not exist"),
        (50001, "cannot see that channel"),
        (50013, "does not have the permission"),
        (50034, "older than 14 days"),
    ],
)
def test_known_discord_codes_get_plain_sentences(code, fragment):
    message = explain_discord_error(_http_error(400, {"code": code, "message": "raw text"}))
    assert fragment in message
    assert str(code) not in message


def test_validation_error_keeps_the_rejected_field():
    body = {
        "code": 50035,
        "message": "Invalid Form Body",
        "errors": {"embeds": {"0": {"description": {"_errors": [
            {"code": "BASE_TYPE_MAX_LENGTH", "message": "Must be 4096 or fewer in length."}
        ]}}}},
    }
    message = explain_discord_error(_http_error(400, body))
    assert "rejected a value" in message
    assert "embeds.0.description" in message
    assert "\n" not in message
    assert "50035" not in message


def test_unknown_code_falls_back_to_status_wording():
    assert "server problem" in explain_discord_error(_http_error(503, {"code": 0, "message": "x"}))
    assert "rate-limiting" in explain_discord_error(_http_error(429, {"code": 0, "message": "x"}))
    assert "refused" in explain_discord_error(_http_error(403, {"code": 0, "message": "x"}))




@pytest.mark.parametrize(
    "exc",
    [
        aiohttp.ClientConnectionError("down"),
        asyncio.TimeoutError(),
        TimeoutError("slow"),
        ConnectionResetError("reset"),
        socket.gaierror("no such host"),
    ],
)
def test_network_failures_are_recognised(exc):
    assert is_network_error(exc)


def test_ordinary_errors_are_not_network_failures():
    assert not is_network_error(ValueError("bad value"))
    assert not is_network_error(KeyError("missing"))


def test_unexpected_message_has_no_traceback_text_and_names_the_debug_switch():
    message = describe_unexpected(RuntimeError("boom"))
    assert "boom" in message
    assert "DISCLI_DEBUG=1" in message
    assert "Traceback" not in message




def _raising(exc: BaseException):
    async def operation():
        raise exc

    return operation()


def test_run_turns_discord_not_found_into_click_exception():
    with pytest.raises(click.ClickException) as info:
        client._run(None, _raising(discord.NotFound(SimpleNamespace(status=404, reason="x"), {"code": 10003, "message": ""})))
    assert "channel does not exist" in info.value.message


def test_run_reports_login_failure_as_token_problem():
    with pytest.raises(click.ClickException) as info:
        client._run(None, _raising(discord.LoginFailure("bad")))
    assert info.value.message == TOKEN_MESSAGE


def test_run_reports_network_failure_plainly():
    with pytest.raises(click.ClickException) as info:
        client._run(None, _raising(aiohttp.ClientConnectionError("nope")))
    assert info.value.message == NETWORK_MESSAGE


def test_run_wraps_unknown_errors(monkeypatch):
    monkeypatch.delenv("DISCLI_DEBUG", raising=False)
    with pytest.raises(click.ClickException) as info:
        client._run(None, _raising(RuntimeError("kaboom")))
    assert "kaboom" in info.value.message


def test_debug_switch_keeps_the_original_exception(monkeypatch):
    monkeypatch.setenv("DISCLI_DEBUG", "1")
    with pytest.raises(RuntimeError, match="kaboom"):
        client._run(None, _raising(RuntimeError("kaboom")))




def _invoke(args):
    return CliRunner().invoke(main, args, catch_exceptions=True)


def test_cli_network_failure_prints_one_line(monkeypatch):
    async def unreachable(token, action):
        raise aiohttp.ClientConnectionError("cannot connect to discord.com")

    monkeypatch.setattr(client, "run_rest_action", unreachable)
    result = _invoke(["--token", "x", "server", "list"])
    assert result.exit_code == 1
    assert "Could not reach Discord" in result.output
    assert "Traceback" not in result.output


def test_cli_catches_bugs_in_commands(monkeypatch):
    monkeypatch.delenv("DISCLI_DEBUG", raising=False)

    async def buggy(token, action):
        raise RuntimeError("internal failure")

    monkeypatch.setattr(client, "run_rest_action", buggy)
    result = _invoke(["--token", "x", "server", "list"])
    assert result.exit_code == 1
    assert "internal failure" in result.output
    assert "Traceback" not in result.output


def test_cli_explains_yes_placed_after_the_command():
    result = _invoke(["--token", "x", "member", "kick", "1", "2", "--yes"])
    assert result.exit_code == 1
    assert "--yes must come before the command name" in result.output
    assert "No such option" not in result.output


def test_cli_explains_json_placed_after_the_command():
    result = _invoke(["--token", "x", "server", "list", "--json"])
    assert result.exit_code == 1
    assert "--json must come before the command name" in result.output




def test_corrupt_config_is_ignored_on_read(tmp_path, capsys):
    path = tmp_path / "config.json"
    path.write_text('{"token": "abc",', encoding="utf-8")
    assert load_config(path) == {}
    assert "not valid JSON" in capsys.readouterr().err


def test_corrupt_config_is_not_overwritten_on_save(tmp_path):
    path = tmp_path / "config.json"
    path.write_text('{"token": "abc",', encoding="utf-8")
    with pytest.raises(click.ClickException, match="not valid JSON"):
        save_config({"token": "new"}, path)
    assert path.read_text(encoding="utf-8") == '{"token": "abc",'


def test_valid_config_still_round_trips(tmp_path):
    path = tmp_path / "config.json"
    save_config({"token": "abc"}, path)
    save_config({"profile": "chat"}, path)
    assert load_config(path) == {"token": "abc", "profile": "chat"}
