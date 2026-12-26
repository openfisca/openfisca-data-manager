"""Resolve default config and package paths (taxipp, france-data, CI, tests)."""

import logging
import os
import sys
import tempfile
from pathlib import Path

from openfisca_data_manager.config.directory import (
    FROM_DEFAULT,
    resolve_config_directory,
    warn_about,
)

log = logging.getLogger(__name__)

default_config_files_directory = None
_resolution = None  # ConfigDirectory behind default_config_files_directory, for the deprecation warnings
openfisca_data_manager_location = Path(__file__).resolve().parent.parent.parent

# Hack for use at the CASD (shared user)
try:
    import taxipp

    taxipp_location = Path(taxipp.__file__).parent.parent
    _taxipp_resolution = resolve_config_directory(base=taxipp_location / ".config", use_env_var=False)
    if _taxipp_resolution.origin != FROM_DEFAULT:
        _resolution = _taxipp_resolution
        default_config_files_directory = _resolution.path
except ImportError:
    taxipp_location = None

# Hack for using with france-data on a CI or locally
try:
    import openfisca_france_data

    france_data_location = Path(openfisca_france_data.__file__).parent.parent
    # Like the former `save_config_path`, the directory is created when none exists.
    _resolution = resolve_config_directory()
    _resolution.path.mkdir(parents=True, exist_ok=True)
    default_config_files_directory = str(_resolution.path)  # a string, like `save_config_path`
except ImportError:
    france_data_location = None

# Minimal generated config directory used when no user config is found.
config_files_templates_directory = (
    openfisca_data_manager_location / "openfisca_data_manager" / "config_files_templates"
)
test_config_files_directory = Path(tempfile.gettempdir()) / "openfisca-data-manager-config"
test_config_files_directory.mkdir(parents=True, exist_ok=True)

with (config_files_templates_directory / "config_template.ini").open() as file:
    config_ini = file.read()

config_ini = config_ini.format(location=openfisca_data_manager_location)
try:
    with (test_config_files_directory / "config.ini").open("w+") as file:
        file.write(config_ini)
except PermissionError:
    log.debug(
        "config.ini can't be written in the test config files directory %s",
        test_config_files_directory,
    )

# GitHub Actions test
is_in_ci = "CI" in os.environ or os.environ.get("GITHUB_ACTIONS", "").lower() == "true"
private_run_with_data = False

if (is_in_ci and default_config_files_directory is None) or ("pytest" in sys.modules):
    if "CI_RUNNER_TAGS" in os.environ:
        private_run_with_data = "data-in" in os.environ["CI_RUNNER_TAGS"]
    if not private_run_with_data:
        default_config_files_directory = test_config_files_directory
        _resolution = None

if default_config_files_directory is None:
    _resolution = resolve_config_directory()
    _resolution.path.mkdir(parents=True, exist_ok=True)
    default_config_files_directory = str(_resolution.path)  # a string, like `save_config_path`
    log.debug("Using default_config_files_directory = %s", default_config_files_directory)

if _resolution is not None:
    warn_about(_resolution)

assert default_config_files_directory is not None
