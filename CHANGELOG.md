# Changelog

## 7.8.1

* No more "both exist" warning when `openfisca-data-manager` and `openfisca-survey-manager` designate the same
  directory (one is a symbolic link to the other, as `migrate-config-directory --symlink` creates): the legacy
  directory is then not reported (`legacy_path` is `None`).

## 7.8.0

* The user config directory is now `openfisca-data-manager`: `$OPENFISCA_DATA_MANAGER_CONFIG_DIR` if set, else
  `$XDG_CONFIG_HOME/openfisca-data-manager` (`~/.config/openfisca-data-manager`), else the legacy
  `openfisca-survey-manager` directory as a fallback, with a `DeprecationWarning` (also logged) that gives the
  migration command; when both exist the new one wins and a warning, emitted once, names the legacy one. With
  neither, the new directory is created (the legacy one used to be). Same order under `<taxipp>/.config` at the
  CASD. New module `openfisca_data_manager.config.directory` (`resolve_config_directory`, `user_config_directory`).
* New command `migrate-config-directory`: copies the legacy directory to the new one (`--symlink` for a symbolic
  link instead), dry run unless `--apply`; never moves, modifies or deletes the legacy directory and never
  overwrites an existing target; reports files that still name `openfisca-survey-manager`.
* `migrate-survey-manager-config` defaults follow `$XDG_CONFIG_HOME` read at call time.

## 7.7.0

* New `openfisca_data_manager.injection`: mechanics of the survey injectors, one (country, survey, year) triple from
  the files of the producer to the inputs of the country model, without pivot format (`docs/injection.md`). Base
  class `Injector` (input files, input and output schemas, `read`, `run` which raises `MissingInputError` or
  `ContractError` and fills a record with the SHA-256 of the inputs), typed schema `ColumnSpec` / `check_frame`
  (port of `contrat.py` of ceq-tunisie), minimal `EXPENDITURES` schema (household × item in the original
  nomenclature), income statuses (`observed`, `derived`, `to_rebuild`), seeded synthetic sample of the input files
  for tests without data (`write_synthetic_sample`, `schema_from_variables` from a published dictionary), and
  registry by entry point (`openfisca_data_manager.injectors`, key `country:survey:year`). No survey code.

## 7.6.3

* `microdata.checks.sentinels` reports the Survey Solutions missing value `-999999999`
  (`SURVEY_SOLUTIONS_MISSING`) whatever its count, even once and in short columns: no survey quantity takes this
  value, and a roster member number left at it attaches an owner or a parent to nobody, silently. Negative all-9
  codes of any length (`-9`, `-99`, …, `-999999999`) are now sentinel-shaped (the list stopped at `-99999`). A
  column holding a single value is reported once, not as both its maximum and minimum. EHCVM 2018 Senegal: 62
  columns with `-999999999` reported (none before), among them 4 member numbers (`s01q23`, `s01q30`,
  `s10q15__0`, `s18q02__0`, 5 rows) that a preparation must blank; EHCVM 2021 Senegal unchanged.

## 7.6.2

* Stata, « non-unique value labels » path (raw read + `categorical_strategy`): observed codes WITHOUT a label are
  kept (as text, e.g. `"7"`, with `unique_labels`; as an extra category with `codes`). They used to become missing
  values, silently: on ENBCV 2015 (Tunisia) `donnees_Individus`, 1 354 values of `v070` and 9 isolated values were
  lost; on ENBCV 2005 `budg06.v_128`, 10 values.
* Value labels are now found through the variable -> label-set list of the file, not by assuming that the set is
  named after the variable (pyreadstat names it `<var>0`; several variables may share a set): such variables were
  left unlabelled on this path.
* Guard: every reading step that relabels values (categorical strategy, pyreadstat value labels, category
  homogenization, encoding repair) compares the non-missing counts of each column before and after and raises
  `SurveyIOError` if a value was lost (`Table._non_missing_counts`, `Table._check_no_values_lost`). The pyreadstat
  fallback now reads raw codes then applies the labels (`pyreadstat.set_value_labels`) under this guard.

## 7.6.1

* `microdata.checks.read_values` (and so `check_files` / `microdata check`) converts to numbers the `object` columns
  whose non-missing values are all numbers (new helper `numeric_objects`). pyreadstat 1.2.9 reads a Stata integer
  column holding missing values as `object`; the value checks took it for text and missed its sentinels and codes
  outside the categories (seen on EHCVM 2021 Senegal, `s04q45`/`s04q47` with 9999).

## 7.6.0

* New `openfisca_data_manager.lineage.variables` (exported by `openfisca_data_manager.lineage`): graph of the
  variables computed by a preparation, derived from the code. Decorator `variable` (one function = one variable,
  its parameters name the variables read, parameters with a default are constants; `is_variable`), class
  `VariableGraph(*modules_or_functions)` (`nodes`, `inputs`, `inputs_of`, `dependents`, `order`; `compute` in
  topological order with a cache that can impose values; `upstream`/`downstream` slices, which — unlike
  `LineageGraph.upstream` — take several names and include them; `layers`, `edges`, `transitive_reduction`,
  `contract_chains`, `to_mermaid`, `describe`, `explain`, `first_divergences`). Duplicates and cycles are refused at
  construction.
* `Lineage.check_steps()`: each `step` exists; for a step marked `variable`, the names of its declared inputs are
  exactly the inputs of its upstream slice in the graph of its module; otherwise each declared input name appears in
  the source code of the step. `Lineage.to_markdown(title, labels=None)`: Markdown rendering (`LINEAGE.md`), labels
  `MARKDOWN_LABELS` (English, default) or `MARKDOWN_LABELS_FR`; an `absolute_tolerance` column is labelled absolute.
* Ported from openfisca-ceq-afrique-ouest (`data/_graphe.py`, `data/_controles_lignage.py`, themselves from
  `socle.lignage`), used by its survey preparations (ENV 2015 CIV, EMOP 2011 MLI). Same computations, slices,
  Mermaid and (with `MARKDOWN_LABELS_FR`) Markdown output, checked by a parity test outside the repository; the
  messages of `check_steps`, `describe` and `explain` are now in English. Docs: `docs/lineage.md`.

## 7.5.0

* New `openfisca_data_manager.microdata.checks` and subcommand `microdata check`: model-free checks on survey
  VALUES, complementing the metadata checks of `inventory`/`diagnose` — empty and constant columns, codes outside
  the declared categories, non-integer values in a categorical variable, sentinels (isolated 9…9 or −1/−99 peak
  undocumented by any category); declared keys (`--key`) and child → parent links (`--link`: orphans, of which
  with a missing key, parents without children, match rate, incompatible types); candidate keys (1 to 3 columns)
  and links when nothing is declared. Writes `checks.csv` with `--output`; `--max-bytes` skips large files
  (reported). Ported from tbs-explorer (`tbs_explorer/brutes.py`, preparation plan tranche 4) after tuning on
  EHCVM 2021 (Senegal, Côte d'Ivoire, Mali) and ENBCV 2021 (Tunisia). Docs: rule 5ter of `docs/microdata-surveys.md`.

## 7.4.0

* New `openfisca_data_manager.microdata` subpackage (console script `microdata`, extra `microdata`): ported
  from `socle-microdonnees` (branch `benjello/microdonnees`), which drops the module per the decision of
  2026-12-21 that microdata acquisition has no place in the generic socio-fiscal core. Subcommands: `discover`
  (NADA catalog study identity/access/documents), `download` (reads an existing cookie file, never creates it),
  `inventory`, `richness`, `verify`, `diagnose` (column-case collisions, non-UTF-8 metadata, C1 mojibake, reusing
  the existing `processing/encodage_c1.py`, not duplicating it), `consolidate`, and the new `prepare-collection`
  (creates `collection/` with lowercase `.dta` symlinks to the retained batch so `build-collection` does not pick
  up documentation CSVs or uppercase `.DTA` files, and prints — without writing — the `raw_data.ini` section to
  add). Reading the Firefox cookie store (the World Bank catalog session) is deliberately NOT in this package: it
  lives in a standalone script, `wb-microdata-cookie`, kept outside every repository. Docs: `docs/microdata-surveys.md`.
  Agent: `agents/collecteur-microdonnees.md` (with `agents/package.json`, `pi.subagents.agents: ["."]`, so that
  a repository declaring `[agents] sources = ["…/openfisca-data-manager/agents"]` in its `socle.toml` loads it in pi). Verified on `~/data/mali/ehcvm/2021`
  (read-only): `richness` and `diagnose` give results identical to `socle.microdonnees` (49 files, 1916
  variables, 1819 labeled, 941 with categories, same single C1 diagnostic on `calorie_conversion_wa_2021.dta`).

* Stata: lowercasing column names (`processing.cleaning.clean_data_frame`,
  `processing.harmonization.harmonize_data_frame_columns`) no longer silently produces duplicate
  column labels when two source columns only differ by case (observed on EHCVM Mali 2018,
  `s07b_me_mli2018`: `s07bq03a` / `s07Bq03a`). If the two columns are strictly identical (values and
  missing values), only the first (file order) is kept. Otherwise both are kept: the first gets the
  lowercase name, the next ones get `<name>__2`, `<name>__3`, ... A `log.warning` reports the file/table,
  the original names, the retained name(s) and the diagnostic (identical, or filled/equal row counts).
  New shared helper: `processing.column_names.lowercase_columns_resolving_case_collisions`. No place in
  the collection metadata currently records this renaming beyond the log and the final column list
  (`Survey.tables[name]["variables"]`); a dedicated metadata field would need a separate change.
* Stata/SPSS/SAS: text and categorical values carrying C1 control characters (0x80-0x9f), the signature of a
  Windows (cp1252) or DOS (cp850/cp437) codepage wrongly decoded as latin1, are repaired after reading
  (`processing.encodage_c1.decider`, pandas wrapper `processing.mojibake.repair_c1_mojibake`). Each such value is
  decoded with every candidate page (cp1252, cp850, cp437, mac_roman) and the decodings are compared and scored
  (expected French letters/typography vs symbols, case consistent with neighbouring letters, decoded word already
  present among the clean values of the column or file). One page per file, retained only if it beats the next
  distinct one by at least 2 points; values no page explains do not weigh in, and values implausible under the
  retained page stay raw. Otherwise "page de code indécidable": nothing is changed. A per-table CSV report
  (`<parquet dir>/<table>.encodage_c1.csv`: raw value, decoding and score per page, retained page, close clean
  words) is written next to the parquet file. Examples: `'Viande de b\x9cuf'` -> `'Viande de bœuf'` (cp1252),
  `'ADJAM\x90 EST'` -> `'ADJAMÉ EST'` (cp850), `'Mise \x85 niveau'` -> `'Mise à niveau'` (cp850, ENBCV 2005);
  `'AUTRES  PAR\x9cNTE'` is left raw (never `'PARœNTE'`).
* Stata: `pandas.read_stata` failing with `UnicodeDecodeError` (non-UTF-8 variable/value labels, observed
  on Mali 2018 `s01`/`s06` and ENBCV 2015) now falls back to `pyreadstat.read_dta`, itself already
  retrying with `encoding="latin1"` on failure (same fallback path as the existing header-`ValueError`
  case), with a warning.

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
