"""Locate the user configuration directory of OpenFisca Data Manager.

Order of precedence (first match wins):

1. ``$OPENFISCA_DATA_MANAGER_CONFIG_DIR`` when set (explicit, used as is);
2. ``<config home>/openfisca-data-manager`` when it exists;
3. ``<config home>/openfisca-survey-manager`` (legacy name) when it exists, with a ``DeprecationWarning``
   that gives the migration command;
4. ``<config home>/openfisca-data-manager`` (created on request).

``<config home>`` is ``$XDG_CONFIG_HOME`` when set and non-empty, ``~/.config`` otherwise. When both the new and
the legacy directories exist, the new one wins and a warning (emitted once per process) mentions the legacy one,
unless both designate the same directory (one is a symbolic link to the other): then nothing is reported.
"""

from __future__ import annotations

import logging
import os
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Optional

log = logging.getLogger(__name__)

CONFIG_DIR_NAME = "openfisca-data-manager"
LEGACY_CONFIG_DIR_NAME = "openfisca-survey-manager"
CONFIG_DIR_ENV_VAR = "OPENFISCA_DATA_MANAGER_CONFIG_DIR"
MIGRATION_COMMAND = "migrate-config-directory --apply"

# Origins of a resolved directory.
FROM_ENV = "env"
FROM_NEW = "new"
FROM_LEGACY = "legacy"
FROM_DEFAULT = "default"

_warned: set = set()


@dataclass(frozen=True)
class ConfigDirectory:
    path: Path
    origin: str
    legacy_path: Optional[Path] = None  # set when the legacy directory exists and is NOT the one used

    @property
    def is_legacy(self) -> bool:
        return self.origin == FROM_LEGACY


def config_home(environ: Optional[Mapping[str, str]] = None) -> Path:
    environ = os.environ if environ is None else environ
    xdg = environ.get("XDG_CONFIG_HOME")
    if xdg:
        return Path(xdg).expanduser()
    home = environ.get("HOME")
    return (Path(home) if home else Path.home()) / ".config"


def new_config_directory(environ: Optional[Mapping[str, str]] = None) -> Path:
    return config_home(environ) / CONFIG_DIR_NAME


def legacy_config_directory(environ: Optional[Mapping[str, str]] = None) -> Path:
    return config_home(environ) / LEGACY_CONFIG_DIR_NAME


def resolve_config_directory(
    *,
    base: Optional[Path] = None,
    environ: Optional[Mapping[str, str]] = None,
    use_env_var: bool = True,
) -> ConfigDirectory:
    """Return the config directory to use, without side effects (no creation, no warning).

    ``base`` replaces the config home (e.g. ``<taxipp>/.config`` at the CASD); the environment variable is only
    honoured when ``use_env_var`` is true.
    """
    environ = os.environ if environ is None else environ
    if use_env_var and environ.get(CONFIG_DIR_ENV_VAR):
        return ConfigDirectory(Path(environ[CONFIG_DIR_ENV_VAR]).expanduser(), FROM_ENV)
    home = Path(base) if base is not None else config_home(environ)
    new = home / CONFIG_DIR_NAME
    legacy = home / LEGACY_CONFIG_DIR_NAME
    if new.is_dir():
        distinct_legacy = legacy.is_dir() and not _same_directory(new, legacy)
        return ConfigDirectory(new, FROM_NEW, legacy_path=legacy if distinct_legacy else None)
    if legacy.is_dir():
        return ConfigDirectory(legacy, FROM_LEGACY)
    return ConfigDirectory(new, FROM_DEFAULT)


def _same_directory(first: Path, second: Path) -> bool:
    """True when both paths designate the same directory (e.g. one is a symbolic link to the other)."""
    try:
        return first.samefile(second)
    except OSError:
        return first.resolve() == second.resolve()


def warn_about(resolution: ConfigDirectory) -> None:
    """Emit, once per process and per directory, the warnings attached to a resolution."""
    if resolution.is_legacy:
        key = ("legacy", str(resolution.path))
        if key in _warned:
            return
        _warned.add(key)
        message = (
            f"Reading the OpenFisca Data Manager configuration from the legacy directory {resolution.path}. "
            f"Rename it to {resolution.path.with_name(CONFIG_DIR_NAME)}: run `{MIGRATION_COMMAND}` "
            f"(copies it, the legacy directory is kept), or set {CONFIG_DIR_ENV_VAR}."
        )
        warnings.warn(message, DeprecationWarning, stacklevel=3)
        log.warning(message)
    elif resolution.legacy_path is not None:
        key = ("both", str(resolution.path))
        if key in _warned:
            return
        _warned.add(key)
        message = (
            f"Both {resolution.path} and the legacy {resolution.legacy_path} exist: using {resolution.path}. "
            f"The legacy directory is ignored here (other tools may still read it)."
        )
        warnings.warn(message, UserWarning, stacklevel=3)
        log.warning(message)


def reset_warnings() -> None:
    """Forget emitted warnings (tests)."""
    _warned.clear()


def user_config_directory(
    *, environ: Optional[Mapping[str, str]] = None, create: bool = True, warn: bool = True
) -> Path:
    """Resolve the user config directory, warn if needed, create the new one if nothing exists."""
    resolution = resolve_config_directory(environ=environ)
    if warn:
        warn_about(resolution)
    if create and resolution.origin == FROM_DEFAULT:
        resolution.path.mkdir(parents=True, exist_ok=True)
    return resolution.path
