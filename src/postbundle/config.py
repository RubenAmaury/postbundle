"""Where postbundle keeps things, and the user's config: `config.toml` in the config directory."""

import os
import tomllib
from pathlib import Path
from typing import Any


class ConfigError(Exception):
    """The config file is there but cannot be used."""


def config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / "postbundle"


def config_file() -> Path:
    return config_dir() / "config.toml"


def state_dir() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state"
    return Path(base) / "postbundle"


def read_accounts(path: Path) -> dict[str, dict[str, Any]]:
    """Each account's settings, by `network:name` (a `[accounts.<network>.<name>]` table)."""
    try:
        config = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise ConfigError(f"cannot read {path}: {error}") from error
    networks = config.get("accounts", {})
    if not isinstance(networks, dict) or not all(
        isinstance(names, dict) and all(isinstance(table, dict) for table in names.values())
        for names in networks.values()
    ):
        raise ConfigError(f"{path}: write each account as a table, [accounts.<network>.<name>]")
    return {
        f"{network}:{name}": settings
        for network, names in networks.items()
        for name, settings in names.items()
    }
