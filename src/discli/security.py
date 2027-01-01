"""Security features for discli."""

import contextvars
import json
import time
from datetime import datetime, timezone
from pathlib import Path

import click

DISCLI_DIR = Path.home() / ".discli"
AUDIT_LOG_PATH = DISCLI_DIR / "audit.log"
PERMISSIONS_PATH = DISCLI_DIR / "permissions.json"

# Commands that need confirmation before they run
DESTRUCTIVE_COMMANDS = {
    "member kick",
    "member ban",
    "member unban",
    "member timeout",
    "member bulk-ban",
    "member prune",
    "soundboard delete",
    "sticker delete",
    "channel delete",
    "message delete",
    "role delete",
    "webhook delete",
    "event delete",
    "message bulk-delete",
    "emoji delete",
    "invite delete",
    "schedule remove",
    "automod delete",
    "server apply --prune",
    "interact dashboard delete",
    "audit clear",
}

# Permissions that let a role take over a server. Roles with them are refused for non-expiring
# invites and restricted profiles.
PRIVILEGED_PERMISSIONS = (
    "administrator",
    "manage_guild",
    "manage_roles",
    "manage_channels",
    "manage_webhooks",
    "ban_members",
    "kick_members",
    "moderate_members",
)

DEFAULT_PROFILES = {
    "full": {
        "description": "Full access to all commands",
        "allowed": ["*"],
        "denied": [],
    },
    # Patterns match by prefix. A bare group name grants every present and future subcommand, so
    # subcommands are spelled out (`config set` overwrites the stored token).
    "chat": {
        "description": "Messages, reactions, threads, typing, interactions only",
        "allowed": [
            # Message subcommands spelled out: a bare "message" prefix would also grant delete and bulk-send.
            "message send", "message reply", "message edit", "message get", "message list",
            "message history", "message search", "message search-server", "message pins",
            "message pin", "message unpin",
            "reaction", "thread", "typing", "dm", "listen", "serve", "interact",
            "config show", "server list", "server info",
        ],
        # forward copies content across channels: a bot that can read a private channel must not post it publicly.
        "denied": ["member kick", "member ban", "member unban", "channel delete", "role delete", "role create", "channel create", "voice", "message forward",
                   "interact dashboard delete"],
    },
    "readonly": {
        "description": "Read-only: list, info, get, search, listen",
        "allowed": ["message list", "message get", "message search", "message history", "message pins", "channel list", "channel info", "server list", "server info", "server audit-log", "role list", "member list", "member info", "reaction list", "thread list", "invite list", "invite info", "emoji list", "sticker list", "member search", "soundboard list", "server widget show", "server widget settings", "event subscribers", "bot whoami", "automod list", "server export", "server diff", "server onboarding show", "schedule list", "listen", "config show", "voice status", "voice where", "voice members"],
        "denied": ["*"],
    },
    # An allowlist, not "*". Voice and interact stay in scope. "*" also granted channel and role
    # deletion, server settings, webhooks, and `permission set`, which would let the profile promote itself to full.
    "moderation": {
        "description": "Moderation, voice, and interactions. No structural or security changes.",
        "allowed": [
            "audit show", "config show", "doctor", "listen", "serve",
            "server list", "server info", "server audit-log",
            "server export", "server diff", "server onboarding show",
            "channel list", "channel info",
            "role list", "member list", "member info",
            "emoji list", "sticker list", "soundboard list", "server widget show", "server widget settings", "event list", "event subscribers", "bot whoami", "permission show", "schedule list",
            "invite list", "invite info",
            "message list", "message get", "message history",
            "message search", "message search-server", "message pins",
            "reaction list", "reaction users",
            "member kick", "member ban", "member unban", "member timeout", "member nick",
            "member bulk-ban", "member prune", "member search",
            "soundboard upload", "soundboard play", "soundboard delete",
            "role assign", "role remove",
            "sticker delete",
            "message delete", "message bulk-delete", "message pin", "message unpin",
            "reaction remove", "reaction add",
            "invite delete",
            # Slowmode and permission overwrites are the standard raid response. Creating or deleting channels is not.
            "channel edit", "channel set-permissions",
            "thread",
            # AutoMod is a moderation tool end to end
            "automod",
            "voice", "interact",
            "message send", "message reply", "message edit", "dm send", "dm list", "typing",
        ],
        "denied": [],
    },
}


def _load_permissions() -> dict:
    """Read permissions.json, treating any unreadable state as "unset"."""
    if not PERMISSIONS_PATH.exists():
        return {}
    try:
        return json.loads(PERMISSIONS_PATH.read_text())
    except (OSError, json.JSONDecodeError):
        return {}


def get_profiles() -> dict:
    """Every selectable profile: the built-ins plus any custom ones.

    A custom profile sharing a built-in's name overrides it, which is the
    behaviour get_active_profile() has always had.
    """
    profiles = dict(DEFAULT_PROFILES)
    profiles.update(_load_permissions().get("profiles", {}))
    return profiles


def get_active_profile_name() -> str:
    """Name of the profile currently in force.

    get_active_profile() returns the profile *body*; callers that need the
    label used to re-implement this read, and the copies drifted over
    whether a custom profile counts.
    """
    return _load_permissions().get("active_profile", "full")


def get_active_profile() -> dict:
    """Load the active permission profile."""
    return get_profiles().get(get_active_profile_name(), DEFAULT_PROFILES["full"])


def set_active_profile(profile_name: str) -> None:
    """Set the active permission profile."""
    DISCLI_DIR.mkdir(parents=True, exist_ok=True)
    data = {}
    if PERMISSIONS_PATH.exists():
        try:
            data = json.loads(PERMISSIONS_PATH.read_text())
        except json.JSONDecodeError:
            data = {}
    data["active_profile"] = profile_name
    if "profiles" not in data:
        data["profiles"] = {}
    PERMISSIONS_PATH.write_text(json.dumps(data, indent=2))


def is_command_allowed(command_path: str, profile_override: str | None = None) -> bool:
    """Check if a command is allowed by the active (or overridden) profile."""
    if profile_override and profile_override in DEFAULT_PROFILES:
        profile = DEFAULT_PROFILES[profile_override]
    else:
        profile = get_active_profile()
    allowed = profile.get("allowed", ["*"])
    denied = profile.get("denied", [])

    for pattern in denied:
        if pattern == "*":
            for a in allowed:
                if a == "*":
                    return True
                if command_path == a or command_path.startswith(a + " "):
                    return True
            return False
        if command_path == pattern or command_path.startswith(pattern + " "):
            return False

    for pattern in allowed:
        if pattern == "*":
            return True
        if command_path == pattern or command_path.startswith(pattern + " "):
            return True

    return False


def invocation_allowed(command_path: str, override: str | None = None) -> bool:
    """Whether this invocation may run the command.

    --profile and DISCLI_PROFILE used to replace the stored profile, so
    `discli --profile full ...` got around any restricted profile. A
    per-invocation profile can now only narrow the stored one: both must allow it.
    """
    if not is_command_allowed(command_path):
        return False
    if override and not is_command_allowed(command_path, profile_override=override):
        return False
    return True


def profile_is_full(ctx) -> bool:
    """True when neither the stored nor the per-invocation profile restricts commands."""
    override = (ctx.obj or {}).get("profile") if ctx is not None else None
    return get_active_profile_name() == "full" and override in (None, "full")


def privileged_grants(perms) -> list[str]:
    """Names of the privileged permissions set on a discord.Permissions value."""
    return [name for name in PRIVILEGED_PERMISSIONS if getattr(perms, name, False)]


# Set while `schedule run` fires an action. Nobody is there to answer a prompt.
unattended: contextvars.ContextVar[bool] = contextvars.ContextVar("discli_unattended", default=False)


def confirm_destructive(command_path: str, details: str = "") -> None:
    """Prompt for confirmation on destructive commands unless --yes is set."""
    if command_path not in DESTRUCTIVE_COMMANDS:
        return

    ctx = click.get_current_context()

    # Deny before prompting. The profile check runs before run_rest(), so a forbidden command is
    # refused before the user is asked to confirm.
    from discli.client import enforce_profile

    enforce_profile(ctx)

    if unattended.get():
        raise click.ClickException(
            f"'{command_path}' needs confirmation, so it cannot run from a schedule. Run it by hand."
        )

    # Log the attempt before anything runs, so every destructive command leaves a trace.
    audit_log(command_path, {"details": details}, result="confirmed" if ctx.obj.get("yes") else "pending-confirmation")

    if ctx.obj.get("yes"):
        return

    msg = f"⚠ Destructive action: {command_path}"
    if details:
        msg += f" ({details})"
    if not click.confirm(msg + ". Continue?", default=False):
        raise click.Abort()


def audit_log(command: str, args: dict, result: str = "ok", user: str = "") -> None:
    """Append an entry to the audit log."""
    DISCLI_DIR.mkdir(parents=True, exist_ok=True)
    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "command": command,
        "args": args,
        "result": result,
        "user": user,
    }
    with open(AUDIT_LOG_PATH, "a") as f:
        f.write(json.dumps(entry) + "\n")


class RateLimiter:
    """Token bucket rate limiter for Discord API calls."""

    def __init__(self, max_calls: int = 5, period: float = 5.0):
        self.max_calls = max_calls
        self.period = period
        self.calls: list[float] = []

    def wait(self) -> None:
        """Wait if rate limit would be exceeded."""
        now = time.time()
        self.calls = [t for t in self.calls if now - t < self.period]
        if len(self.calls) >= self.max_calls:
            sleep_time = self.period - (now - self.calls[0])
            if sleep_time > 0:
                click.echo(f"Rate limited. Waiting {sleep_time:.1f}s...", err=True)
                time.sleep(sleep_time)
        self.calls.append(time.time())


rate_limiter = RateLimiter()


async def check_user_permission(guild, user_id: int, required_permission: str) -> None:
    """Check if the Discord user who triggered the action has the required permission.

    Handles edge cases:
    - Server owner always has all permissions
    - Administrator permission grants all permissions
    - Falls back to fetching member if not in cache
    - Warns instead of failing if member can't be resolved
    """
    member = guild.get_member(user_id)

    if member is None:
        try:
            member = await guild.fetch_member(user_id)
        except Exception:
            # Can't verify — warn but don't block
            click.echo(
                f"Warning: Could not verify permissions for user {user_id}. Proceeding anyway.",
                err=True,
            )
            audit_log("permission_check", {
                "user_id": str(user_id),
                "permission": required_permission,
                "result": "skipped_not_found",
            })
            return

    if guild.owner_id == user_id:
        return

    if member.guild_permissions.administrator:
        return

    perm_map = {
        "kick": "kick_members",
        "ban": "ban_members",
        "manage_channels": "manage_channels",
        "manage_roles": "manage_roles",
        "manage_messages": "manage_messages",
        "moderate_members": "moderate_members",
    }

    perm_attr = perm_map.get(required_permission)
    if perm_attr and not getattr(member.guild_permissions, perm_attr, False):
        audit_log("permission_check", {
            "user_id": str(user_id),
            "user": str(member),
            "permission": required_permission,
            "result": "denied",
        })
        raise click.ClickException(
            f"User {member} does not have '{required_permission}' permission in {guild.name}."
        )
