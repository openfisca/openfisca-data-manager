# OpenFisca Data Manager

Survey and administrative data access tools extracted from OpenFisca Survey Manager.

This package contains the data-management layer: configuration, survey collections, survey tables, readers, writers and data-cleaning helpers.

## Configuration

The target YAML configuration format is specified in [docs/configuration-v1.md](docs/configuration-v1.md).

The configuration directory is `~/.config/openfisca-data-manager` (or `$XDG_CONFIG_HOME/openfisca-data-manager`,
or the directory named by `$OPENFISCA_DATA_MANAGER_CONFIG_DIR`). The legacy `~/.config/openfisca-survey-manager` is
still read as a fallback, with a deprecation warning; `migrate-config-directory` (dry run, then `--apply`) copies it
to the new name, or links it with `--symlink`, without touching the legacy directory.

To migrate existing OpenFisca Survey Manager configuration files, see [docs/migrate-from-survey-manager.md](docs/migrate-from-survey-manager.md).

## Development

```shell
uv sync --extra dev
uv run pytest
uv run ruff check
```
