# Changelog

## 7.0.0 (unreleased)

First release of OpenFisca-Data-Manager, split from OpenFisca-Survey-Manager 6.7.1
(`openfisca_survey_manager.core`, `io`, `configuration` → `openfisca_data_manager.core`, `io`, `config`).

* Port of Survey-Manager 6.6.1–6.7.1:
  - `SurveyCollection.dump`: serialize before writing (``pathlib.Path`` values become strings) and write
    atomically (same-directory temp file + `Path.replace`), for JSON and YAML metadata (6.6.1).
  - `set_table_in_survey` has a public home in `openfisca_data_manager.core.input_data` (6.6.2). OpenFisca-Core
    is optional: used, when installed, to normalize the period.
  - Dependency bounds: pyarrow `< 26` (6.7.1); OpenFisca-Core `< 47` in the `dev` extra (6.7.0).
* OpenFisca-Core is no longer a runtime dependency.
* YAML configuration, `build-collection` and `migrate-survey-manager-config` commands.
