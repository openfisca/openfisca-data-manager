# Changelog

## Unreleased

* Stata: categorical columns whose categories mix value labels (str) and unlabelled codes (int/float) are made
  writable to parquet: the unlabelled codes become their code as text (`28` -> `"28"`, a clash with an existing
  label gets a ` (code)` suffix). Values, order and missing values are kept; homogeneous categoricals are unchanged.
  Fixes `ArrowTypeError: Expected bytes, got a 'int' object` on EHCVM files.
* Stata: when `pandas.read_stata` fails with a `ValueError` other than non-unique value labels (e.g. the header
  time stamp of format-104 files), fall back to `pyreadstat.read_dta` if installed (`sas` extra), with a warning;
  value labels are applied unless the strategy is `codes`/`skip`, latin1 is tried if the default encoding fails.
  Without pyreadstat the original error is raised.
## 7.3.1

* `trace_do_files`: macros computed from the data (`levelsof`, `= _N`, `= var[i]`, stored results `r(…)`, names built
  from them) are reported once at their definition (`macro from data`) instead of at every use; loops over them trace
  their body once; columns named from them are reported (`column name from data`). Macro names in `local`/`global`/
  `tempfile` are expanded (`tempfile part_${Year}`, `local hlt_`x'_ri = …`), which restores the files saved through
  such tempfiles. `rename` with matching wildcards (`rename poor_* poor_*_org`) is traced. Variables named `c`, `e` or
  `r` are no longer dropped, and stored results (`r(mean)`) no longer count as columns. Unknown macros in commands
  without effect on columns (`di`, `tab`) are not reported. On the Tunisian do-files: 340 → 298 untraced lines,
  unresolved macros 190 → 0, 1 656 → 1 756 traced columns (subsidy files), comparison with the port unchanged.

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
