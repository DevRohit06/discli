"""Regression tests for the permission and command-conflict audit (second pass)."""

import ast
from pathlib import Path

import pytest
from click.testing import CliRunner

from discli import security
from discli.cli import main
from discli.commands.schedule import run_action
from discli.commands.serve import SERVE_ACTION_COMMANDS
from discli.security import (
    DESTRUCTIVE_COMMANDS,
    invocation_allowed,
    is_command_allowed,
    privileged_grants,
)


def _stored_profile(monkeypatch, name):
    monkeypatch.setattr(security, "_load_permissions", lambda: {"active_profile": name})




def test_override_cannot_widen_stored_chat_profile(monkeypatch):
    _stored_profile(monkeypatch, "chat")
    assert invocation_allowed("member ban", "full") is False
    assert invocation_allowed("message send", "full") is True


def test_override_narrows_stored_full_profile(monkeypatch):
    _stored_profile(monkeypatch, "full")
    assert invocation_allowed("member ban", "readonly") is False
    assert invocation_allowed("member ban", None) is True




@pytest.mark.parametrize("path", ["message delete", "message bulk-delete", "message bulk-send"])
def test_chat_profile_denies_message_deletion(path):
    assert is_command_allowed(path, profile_override="chat") is False


def test_chat_profile_keeps_message_send_and_reply():
    assert is_command_allowed("message send", profile_override="chat") is True
    assert is_command_allowed("message reply", profile_override="chat") is True


def test_chat_profile_denies_dashboard_delete():
    assert is_command_allowed("interact dashboard delete", profile_override="chat") is False




def test_new_destructive_commands_are_listed():
    assert "interact dashboard delete" in DESTRUCTIVE_COMMANDS
    assert "audit clear" in DESTRUCTIVE_COMMANDS


def test_audit_clear_needs_confirmation(monkeypatch, tmp_path):
    log = tmp_path / "audit.log"
    log.write_text('{"command": "x"}\n')
    monkeypatch.setattr(security, "AUDIT_LOG_PATH", log)
    monkeypatch.setattr(security, "_load_permissions", lambda: {})
    result = CliRunner().invoke(main, ["--token", "t", "audit", "clear"], input="n\n")
    assert result.exit_code != 0
    assert log.exists()
    # The refused attempt is recorded, and nothing was removed.
    assert log.read_text().startswith('{"command": "x"}\n')
    assert "pending-confirmation" in log.read_text()


def test_audit_clear_with_yes_clears_and_records_itself(monkeypatch, tmp_path):
    import json

    log = tmp_path / "audit.log"
    log.write_text('{"command": "x"}\n')
    monkeypatch.setattr(security, "AUDIT_LOG_PATH", log)
    monkeypatch.setattr(security, "_load_permissions", lambda: {})
    result = CliRunner().invoke(main, ["--token", "t", "--yes", "audit", "clear"])
    assert result.exit_code == 0, result.output
    entries = [json.loads(line) for line in log.read_text().splitlines()]
    assert [e["command"] for e in entries] == ["audit clear"]


def test_confirmed_destructive_action_is_audited(monkeypatch, tmp_path):
    import json

    log = tmp_path / "audit.log"
    monkeypatch.setattr(security, "AUDIT_LOG_PATH", log)
    monkeypatch.setattr(security, "_load_permissions", lambda: {})
    import click

    ctx = click.Context(click.Command("kick"), obj={"yes": True, "profile": None})
    with ctx:
        security.confirm_destructive("member kick", "someone")
    entries = [json.loads(line) for line in log.read_text().splitlines()]
    assert entries[0]["command"] == "member kick"




def test_config_show_json_masks_token(monkeypatch):
    import discli.commands.config_cmd as cfg

    monkeypatch.setattr(cfg, "load_config", lambda *a, **k: {"token": "ABCDEFGHIJKLMNOP"})
    monkeypatch.setattr(security, "_load_permissions", lambda: {})
    result = CliRunner().invoke(main, ["--token", "t", "--json", "config", "show"])
    assert result.exit_code == 0, result.output
    assert "ABCDEFGHIJKLMNOP" not in result.output
    assert "ABCDEFGH..." in result.output




def test_run_action_refuses_yes():
    ok, detail = run_action(["message", "delete", "1", "2", "--yes"])
    assert ok is False
    assert "--yes" in detail




class _Perms:
    def __init__(self, **flags):
        self.__dict__.update(flags)


def test_privileged_grants_lists_admin_rights():
    assert privileged_grants(_Perms(administrator=True, manage_roles=True)) == ["administrator", "manage_roles"]


def test_privileged_grants_empty_for_plain_role():
    assert privileged_grants(_Perms(send_messages=True)) == []




def _serve_action_keys():
    src = (Path(__file__).resolve().parents[1] / "src/discli/commands/serve.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") == "_actions":
            return {k.value for k in node.value.keys}
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "_actions" for t in node.targets):
            return {k.value for k in node.value.keys}
    raise AssertionError("_actions dict not found")


def test_every_serve_action_has_a_permission_mapping():
    missing = _serve_action_keys() - set(SERVE_ACTION_COMMANDS)
    assert not missing, f"serve actions with no permission mapping: {sorted(missing)}"


def test_serve_destructive_actions_are_mapped_to_destructive_commands():
    for action in ("delete", "message_bulk_delete", "webhook_delete", "dashboard_delete"):
        assert SERVE_ACTION_COMMANDS[action] in DESTRUCTIVE_COMMANDS, action
