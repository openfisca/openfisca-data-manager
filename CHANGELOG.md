# Changelog

## 7.3.0

* Recovery of an existing Stata preparation (`openfisca_data_manager.lineage.stata`): `trace_do_files` reads do-files
  symbolically, without running Stata, and returns the column lineage of the saved files (status `unverified`, note
  `traced (R2)`, inputs closed up to the sources, row filters in `condition`) with the lines it could not follow
  (`Untraced`: unknown commands, extended macro functions, unresolved macros, undecided program `if`). Commands that
  only create columns through a `gen*()` option are approximated and reported. `Conversion`
  (`openfisca_data_manager.lineage.conversion`) declares an existing conversion as a black box whose outputs serve
  as the oracle (columns read from the output headers, no traced inputs). See `docs/lineage.md`.

## 7.2.0

* Column lineage (`openfisca_data_manager.lineage`), ported from `socle.lignage` (socle-socio-fiscal), column part:
  `Column` (with `phase`, `nature`, `options`, `overrides` added), `Lineage` (checks: duplicates, vocabularies,
  orphans, script traces, targets; `compare` with the oracle per status), versioned JSON file (`format`
  `openfisca-lineage`, version 2) and `read_lineage`, which also reads version 1 (the JSON of `socle.lignage`, French
  keys, with the phase/nature header that ceq-tunisie writes in the note). `build_graph` resolves the references of
  `inputs` across segments (source → files → tables in memory): `upstream`, `downstream`, `sources_of`, and the
  unresolved references, undeclared sources and columns without source. No model needed; the join with a model is
  done by openfisca-policy. See `docs/lineage.md`.

## 7.1.0

* Require Python >= 3.11 (was >= 3.9); test on 3.11, 3.12 and 3.13. Drops the numpy < 2.0 pin that only
  applied below 3.11. The public-policy-labs projects that use this package all run on 3.11 or later.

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
