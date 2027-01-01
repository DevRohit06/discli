"""Regression tests for the command-conflict audit: risky combinations that were allowed."""

import pytest

from discli.commands.schedule import parse_action
from discli.security import DEFAULT_PROFILES, is_command_allowed
from discli.utils import MESSAGE_CONTENT_HINT, HAS_SNAPSHOT_FLAG, searchable_forward_text, snapshot_from_raw




def test_scheduled_action_rejects_yes_flag():
    with pytest.raises(Exception, match="cannot use --yes"):
        parse_action("member prune 123 --days 7 --yes")


def test_scheduled_action_rejects_short_yes_flag():
    with pytest.raises(Exception, match="cannot use --yes"):
        parse_action("soundboard delete 1 -y")


def test_scheduled_action_still_accepts_plain_command():
    assert parse_action("message send 123 hello") == ["message", "send", "123", "hello"]




def test_chat_profile_denies_message_forward():
    assert "message forward" in DEFAULT_PROFILES["chat"]["denied"]
    assert is_command_allowed("message forward", profile_override="chat") is False


def test_chat_profile_keeps_plain_messages():
    assert is_command_allowed("message send", profile_override="chat") is True




def _forward_raw(content="", attachments=(), embeds=()):
    return {
        "content": "",
        "attachments": [],
        "embeds": [],
        "message_snapshots": [
            {
                "message": {
                    "content": content,
                    "attachments": list(attachments),
                    "embeds": list(embeds),
                }
            }
        ],
    }


def test_snapshot_reads_copy_from_message_snapshots():
    raw = _forward_raw("hello", attachments=[{"id": 5, "filename": "a.png", "url": "u"}])
    snap = snapshot_from_raw(raw)
    assert snap["content"] == "hello"
    assert snap["attachments"] == [{"id": "5", "filename": "a.png", "url": "u"}]


def test_snapshot_is_none_for_ordinary_message():
    assert snapshot_from_raw({"content": "hi", "attachments": [], "embeds": []}) is None


def test_searchable_text_includes_copied_text_and_filenames():
    snap = snapshot_from_raw(
        _forward_raw("secret plan", attachments=[{"id": 1, "filename": "report.pdf", "url": "u"}])
    )
    text = searchable_forward_text(snap)
    assert "secret plan" in text
    assert "report.pdf" in text
    assert searchable_forward_text(None) == ""


def test_forward_flag_is_bit_14():
    assert HAS_SNAPSHOT_FLAG == 1 << 14


def test_content_hint_mentions_intent():
    assert "Message Content" in MESSAGE_CONTENT_HINT
