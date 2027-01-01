"""Turn Discord, network, and internal failures into messages a person can act on.

Discord reports failures as an HTTP status plus a JSON body with a numeric
``code`` (see https://docs.discord.com/developers/topics/opcodes-and-status-codes).
discord.py exposes that as ``discord.HTTPException.code`` and ``.text``. The
functions here map those values to plain sentences so the CLI never prints a
raw code, a Python class name, or a traceback by default.

Set the environment variable ``DISCLI_DEBUG=1`` to get the original traceback
when debugging a bug.
"""

from __future__ import annotations

import asyncio
import os
import socket

import aiohttp
import discord

DEBUG_ENV = "DISCLI_DEBUG"

# Discord JSON error codes that have a clear user-facing meaning.
DISCORD_ERROR_MESSAGES: dict[int, str] = {
    # Unknown resources (the ID or name is wrong, or the item was deleted).
    10003: "That channel does not exist. Check the channel name or ID.",
    10004: "That server does not exist, or the bot is not in it. Run `discli server list` to see the servers it can access.",
    10006: "That invite does not exist or has expired.",
    10007: "That member is not in this server. Check the name or ID.",
    10008: "That message does not exist. It may have been deleted, or the ID is wrong.",
    10009: "That permission overwrite does not exist on this channel.",
    10011: "That role does not exist. Check the role name or ID.",
    10013: "That user does not exist. Check the user ID.",
    10014: "That emoji does not exist. Check the emoji name or ID.",
    10015: "That webhook does not exist. Check the webhook ID.",
    10026: "That user is not banned from this server.",
    10060: "That sticker does not exist. Check the sticker name or ID.",
    10070: "That scheduled event does not exist. Check the event ID.",
    10097: "That soundboard sound does not exist. Check the sound name or ID.",
    # Authentication and access.
    40001: "Discord rejected the bot token. Update it with `discli config set token YOUR_TOKEN`.",
    50014: "Discord rejected the bot token. Update it with `discli config set token YOUR_TOKEN`.",
    50001: (
        "The bot cannot see that channel or server. Make sure the bot is a member of the server "
        "and has View Channel access to the channel."
    ),
    50003: "This action cannot be done in a direct message channel.",
    50007: "Discord will not let the bot DM that user. The user may have DMs from server members turned off.",
    50005: "The bot can only edit its own messages.",
    50006: "Discord does not accept an empty message. Add some content or an attachment.",
    50013: (
        "The bot does not have the permission for this action. Give it the permission in the server or "
        "channel settings, and make sure its role is above the role it is changing."
    ),
    50034: "Discord cannot bulk-delete messages older than 14 days. Delete older messages one at a time.",
    50035: "Discord rejected a value in the request.",
    40032: "That member is not connected to a voice channel.",
    40060: "This interaction was already answered.",
    40333: "Discord is blocking the request (Cloudflare). Try again later.",
}

NETWORK_MESSAGE = (
    "Could not reach Discord. Check your internet connection, proxy, or firewall, then try again."
)

TOKEN_MESSAGE = (
    "The bot token is missing or invalid. Set it with `discli config set token YOUR_TOKEN`, "
    "or pass --token."
)


class SpecValidationError(ValueError):
    """A spec file carries a value discli cannot turn into an API parameter.

    It is a ValueError, so callers can catch it as bad input. The CLI loop
    (``client._run``) re-raises it as a ClickException, so the specific
    message — which field, which value, what is valid — reaches the user
    instead of the generic "Something went wrong" catch-all.
    """


_STATUS_MESSAGES: dict[int, str] = {
    400: "Discord rejected the request as invalid.",
    401: "Discord rejected the bot token. Update it with `discli config set token YOUR_TOKEN`.",
    403: "Discord refused this action. The bot may lack the permission it needs.",
    404: "Discord could not find that item. Check the name or ID.",
    429: "Discord is rate-limiting the bot. Wait a few seconds and try again.",
}


def _one_line(text: str) -> str:
    """Join Discord's multi-line validation details into one readable line."""
    return "; ".join(part.strip() for part in text.splitlines() if part.strip())


def explain_discord_error(exc: discord.HTTPException) -> str:
    """Return a plain-language sentence for a Discord REST error."""
    code = getattr(exc, "code", 0) or 0
    status = getattr(exc, "status", 0) or 0
    message = DISCORD_ERROR_MESSAGES.get(code)

    if message is None:
        if status >= 500:
            message = f"Discord had a server problem (HTTP {status}). Try again in a minute."
        else:
            message = _STATUS_MESSAGES.get(status, "Discord returned an error for this request.")

    # Validation errors name the exact field that was rejected. Keep that detail.
    detail = _one_line(getattr(exc, "text", "") or "")
    # So does any coded error without a sentence above ("Maximum number of ... reached"):
    # the status wording alone would hide the cause.
    unmapped = bool(code) and code not in DISCORD_ERROR_MESSAGES
    if detail and (unmapped or (code == 50035 and detail != "Invalid Form Body")):
        message = f"{message} Details: {detail}"
    return message


def is_network_error(exc: BaseException) -> bool:
    """True when the failure means Discord could not be reached at all."""
    return isinstance(
        exc,
        (aiohttp.ClientError, asyncio.TimeoutError, ConnectionError, TimeoutError, socket.gaierror),
    )


def describe_unexpected(exc: BaseException) -> str:
    """Message for an error nobody planned for. It avoids a traceback but keeps the cause."""
    reason = str(exc).strip() or type(exc).__name__
    return (
        f"Something went wrong: {reason}. Run the command again. If it keeps failing, "
        f"set {DEBUG_ENV}=1 to see the full details and report the problem."
    )


def debug_enabled() -> bool:
    return os.environ.get(DEBUG_ENV, "").strip().lower() in {"1", "true", "yes"}


def friendly_message(exc: BaseException) -> str:
    """One readable sentence for any exception, for messages shown to people or agents."""
    if isinstance(exc, discord.LoginFailure):
        return TOKEN_MESSAGE
    if isinstance(exc, discord.HTTPException):
        return explain_discord_error(exc)
    if is_network_error(exc):
        return NETWORK_MESSAGE
    text = str(exc).strip()
    return text or type(exc).__name__
