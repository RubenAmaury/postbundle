"""The user's config: `config.toml` in the config directory."""

import os
import tomllib
from pathlib import Path


class ConfigError(Exception):
    """The config file is there but cannot be used."""


def config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / "postbundle"


def config_file() -> Path:
    return config_dir() / "config.toml"


def read_accounts(path: Path) -> set[str]:
    """Every account in the config, as `network:name` (a `[accounts.<network>.<name>]` table)."""
    try:
        config = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return set()
    except (OSError, ValueError) as error:
        raise ConfigError(f"cannot read {path}: {error}") from error
    networks = config.get("accounts", {})
    if not isinstance(networks, dict) or not all(isinstance(n, dict) for n in networks.values()):
        raise ConfigError(f"{path}: write each account as a table, [accounts.<network>.<name>]")
    return {f"{network}:{name}" for network, names in networks.items() for name in names}
