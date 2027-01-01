import json
import os
from pathlib import Path

import click

DEFAULT_CONFIG_PATH = Path.home() / ".discli" / "config.json"


def _warn(message: str) -> None:
    click.echo(f"Warning: {message}", err=True)


def _corrupt_config_message(path: Path, exc: json.JSONDecodeError) -> str:
    return (
        f"{path} is not valid JSON (line {exc.lineno}, column {exc.colno}). "
        "Fix the file or delete it, then run the command again."
    )


def load_config(path: Path = DEFAULT_CONFIG_PATH) -> dict:
    """Read the config file. A damaged file is ignored with a warning.

    Failing here would block every command, even though environment variables
    and --token still work while the file is broken.
    """
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        if isinstance(exc, json.JSONDecodeError):
            _warn(_corrupt_config_message(path, exc) + " Ignoring it for this run.")
        else:
            _warn(f"could not read {path}: {exc.strerror or exc}. Ignoring it for this run.")
        return {}
    if not isinstance(data, dict):
        _warn(f"{path} must contain a JSON object. Ignoring it for this run.")
        return {}
    return data


def fallback_token(config: dict) -> str | None:
    """Token to use when neither --token nor DISCORD_BOT_TOKEN is set.

    The stored token wins over DISCORD_TOKEN, a generic name other tools also set.
    """
    return config.get("token") or os.environ.get("DISCORD_TOKEN") or None


def save_config(data: dict, path: Path = DEFAULT_CONFIG_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        try:
            path.parent.chmod(0o700)
        except OSError as exc:
            _warn(f"could not set permissions on {path.parent}: {exc}")

    if path.exists():
        # Refuse to write over a damaged file: that would silently drop its other settings.
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            if isinstance(exc, json.JSONDecodeError):
                raise click.ClickException(_corrupt_config_message(path, exc)) from exc
            raise click.ClickException(f"Could not read {path}: {exc.strerror or exc}") from exc
        if not isinstance(existing, dict):
            raise click.ClickException(f"{path} must contain a JSON object. Fix or delete it first.")
    else:
        existing = {}
    existing.update(data)
    content = json.dumps(existing, indent=2) + "\n"

    if os.name == "nt":
        path.write_text(content, encoding="utf-8")
        return

    # The mode argument is ignored for existing files. fchmod() after O_TRUNC tightens it while the
    # file is still empty, so the secret never sits on disk at the looser mode.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.fchmod(fd, 0o600)
    except OSError as exc:
        # A loose mode still beats no token: keep going, but warn.
        _warn(f"could not set permissions on {path}: {exc}")

    try:
        handle = os.fdopen(fd, "w", encoding="utf-8")
    except BaseException:
        # Once fdopen() owns the descriptor, closing it here would double-close, and a concurrent thread
        # could reuse the number.
        os.close(fd)
        raise
    with handle:
        handle.write(content)
