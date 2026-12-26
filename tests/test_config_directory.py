"""Config directory renaming: openfisca-data-manager first, openfisca-survey-manager as a fallback."""

import warnings

import pytest

from openfisca_data_manager.config.directory import (
    CONFIG_DIR_ENV_VAR,
    FROM_DEFAULT,
    FROM_ENV,
    FROM_LEGACY,
    FROM_NEW,
    reset_warnings,
    resolve_config_directory,
    user_config_directory,
    warn_about,
)
from openfisca_data_manager.scripts.migrate_config_dir import main, migrate_config_directory


@pytest.fixture
def env(tmp_path):
    reset_warnings()
    yield {"XDG_CONFIG_HOME": str(tmp_path / "xdg"), "HOME": str(tmp_path / "home")}
    reset_warnings()


def _make(env, name, content="[data]\n"):
    directory = tmp_xdg(env) / name
    directory.mkdir(parents=True)
    (directory / "config.ini").write_text(content)
    return directory


def tmp_xdg(env):
    from pathlib import Path

    return Path(env["XDG_CONFIG_HOME"])


def test_nothing_exists_gives_new_directory_created_without_warning(env):
    resolution = resolve_config_directory(environ=env)
    assert resolution.origin == FROM_DEFAULT
    assert resolution.path == tmp_xdg(env) / "openfisca-data-manager"
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        path = user_config_directory(environ=env)
    assert path.is_dir()


def test_home_dot_config_when_xdg_unset(tmp_path):
    resolution = resolve_config_directory(environ={"HOME": str(tmp_path)})
    assert resolution.path == tmp_path / ".config" / "openfisca-data-manager"


def test_only_legacy_gives_deprecation_warning_with_command(env):
    legacy = _make(env, "openfisca-survey-manager")
    resolution = resolve_config_directory(environ=env)
    assert resolution.origin == FROM_LEGACY
    assert resolution.path == legacy
    with pytest.warns(DeprecationWarning, match="migrate-config-directory --apply"):
        warn_about(resolution)
    with warnings.catch_warnings():  # once only
        warnings.simplefilter("error")
        warn_about(resolution)
    assert not (tmp_xdg(env) / "openfisca-data-manager").exists()


def test_new_wins_over_legacy_with_single_warning(env):
    new = _make(env, "openfisca-data-manager")
    legacy = _make(env, "openfisca-survey-manager")
    resolution = resolve_config_directory(environ=env)
    assert resolution.origin == FROM_NEW
    assert resolution.path == new
    assert resolution.legacy_path == legacy
    with pytest.warns(UserWarning, match="legacy"):
        warn_about(resolution)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        warn_about(resolution)


def test_new_symlink_to_legacy_no_warning(env):
    legacy = _make(env, "openfisca-survey-manager")
    new = tmp_xdg(env) / "openfisca-data-manager"
    new.symlink_to(legacy, target_is_directory=True)
    resolution = resolve_config_directory(environ=env)
    assert resolution.origin == FROM_NEW
    assert resolution.path == new
    assert resolution.legacy_path is None
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        warn_about(resolution)


def test_legacy_symlink_to_new_no_warning(env):
    new = _make(env, "openfisca-data-manager")
    (tmp_xdg(env) / "openfisca-survey-manager").symlink_to(new, target_is_directory=True)
    resolution = resolve_config_directory(environ=env)
    assert resolution.origin == FROM_NEW and resolution.legacy_path is None
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        warn_about(resolution)


def test_only_new_no_warning(env):
    _make(env, "openfisca-data-manager")
    resolution = resolve_config_directory(environ=env)
    assert resolution.origin == FROM_NEW and resolution.legacy_path is None
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        warn_about(resolution)


def test_env_var_wins(env, tmp_path):
    _make(env, "openfisca-data-manager")
    explicit = tmp_path / "lab-config"
    resolution = resolve_config_directory(environ={**env, CONFIG_DIR_ENV_VAR: str(explicit)})
    assert resolution.origin == FROM_ENV and resolution.path == explicit
    assert (
        resolve_config_directory(environ={**env, CONFIG_DIR_ENV_VAR: str(explicit)}, use_env_var=False).origin
        == FROM_NEW
    )


def test_base_replaces_config_home(tmp_path):
    (tmp_path / "taxipp" / ".config" / "openfisca-survey-manager").mkdir(parents=True)
    resolution = resolve_config_directory(base=tmp_path / "taxipp" / ".config", environ={})
    assert resolution.origin == FROM_LEGACY


# Migration command


def test_migration_is_dry_run_by_default(env):
    legacy = _make(env, "openfisca-survey-manager")
    result = migrate_config_directory(source=legacy, target=tmp_xdg(env) / "openfisca-data-manager")
    assert not result.applied
    assert not (tmp_xdg(env) / "openfisca-data-manager").exists()
    assert (legacy / "config.ini").exists()


def test_migration_copies_and_keeps_legacy(env):
    legacy = _make(
        env,
        "openfisca-survey-manager",
        f"[collections]\ncollections_directory = {tmp_xdg(env)}/openfisca-survey-manager\n",
    )
    (legacy / "collections").mkdir()
    (legacy / "collections" / "erfs.json").write_text("{}")
    target = tmp_xdg(env) / "openfisca-data-manager"
    result = migrate_config_directory(source=legacy, target=target, apply=True)
    assert result.applied
    assert (target / "config.ini").read_text() == (legacy / "config.ini").read_text()
    assert (target / "collections" / "erfs.json").exists()
    assert not target.is_symlink()
    assert (legacy / "collections" / "erfs.json").exists()
    assert [str(p) for p in result.legacy_references] == ["config.ini"]
    assert resolve_config_directory(environ=env).origin == FROM_NEW


def test_migration_symlink(env):
    legacy = _make(env, "openfisca-survey-manager")
    target = tmp_xdg(env) / "openfisca-data-manager"
    migrate_config_directory(source=legacy, target=target, mode="symlink", apply=True)
    assert target.is_symlink()
    assert (target / "config.ini").exists()
    assert (legacy / "config.ini").exists()


def test_migration_never_overwrites_target(env):
    legacy = _make(env, "openfisca-survey-manager")
    target = _make(env, "openfisca-data-manager", "mine")
    with pytest.raises(FileExistsError):
        migrate_config_directory(source=legacy, target=target, apply=True)
    assert (target / "config.ini").read_text() == "mine"


def test_migration_cli_defaults_to_xdg(env, monkeypatch, capsys):
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    _make(env, "openfisca-survey-manager")
    assert main([]) == 0
    assert "Dry run" in capsys.readouterr().out
    assert not (tmp_xdg(env) / "openfisca-data-manager").exists()
    assert main(["--apply"]) == 0
    assert (tmp_xdg(env) / "openfisca-data-manager" / "config.ini").exists()
    assert main(["--apply"]) == 1  # target now exists
