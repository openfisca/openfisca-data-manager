# Survey microdata: fetch, pick the format, check it

A survey is often published in several formats carrying the same data but not the same metadata. Which format to
work with is decided by measurement, not by habit.

## Rules

1. **Download every format offered**, plus the study dictionary (JSON and DDI exports). Which one is richest is
   only known after comparison.
2. **Keep the original archives** in `archives/`, with their checksum; extract only the retained batch.
3. **Pick the richest batch**: among the complete batches conformant to the dictionary, the one with the most
   labeled variables and variables with categories (`microdata richness`).
4. **Consolidate**: labels and categories from the file first, completed by the dictionary, each contribution
   keeping its source (`microdata consolidate` -> `documentation/microdonnees/metadata.json`). This file is the
   metadata reference for everything downstream (builder, lineage, explorer).
5. **Verify against the dictionary**: files, rows, variable names (`microdata verify`). A gap is recorded, not
   fixed.
5bis. **Diagnose BEFORE `build-collection`** (`microdata diagnose`, independent of the dictionary): columns
   differing only by case (e.g. EHCVM Mali 2018 `s07b_me_mli2018`: `s07bq03a` / `s07Bq03a`, non-identical values),
   non-UTF-8 metadata (fallback encoding used), unreadable files. Output in
   `documentation/microdonnees/diagnostic.csv`; a case gap with different values on each side is reported to the
   user, not resolved automatically. C1 characters (0x80-0x9f): the code page (cp1252, cp850, cp437, mac_roman)
   is decided by comparing decodings (`openfisca_data_manager/processing/encodage_c1.py`, the SAME module used to
   repair encoding at collection build time — not duplicated); a value no page explains is "undecidable", never
   repaired silently; per-value detail in `documentation/microdonnees/encodage_c1.csv`.
6. **Say what is missing**: variables without a label, codes without categories. When codes are labeled neither
   in the files nor in the dictionary, the questionnaire is the only reference: note it in the provenance.
7. **Prepare the collection** (`microdata prepare-collection <survey_dir>`): creates `collection/` with lowercase
   `.dta` symlinks to the retained batch's files sitting at the root of the survey folder, so that
   `build-collection` does not pick up the documentation CSVs or uppercase `.DTA` files. Prints the
   `raw_data.ini` section to add (it does not write it: the calling session does).
8. **Access**: an account, a license or terms to accept are a human's job. The agent asks the user to log in to
   the catalog in Firefox (and to accept the terms themselves), then copies the session with the STANDALONE
   script `wb-microdata-cookie` (kept outside this repository and outside every OpenFisca package deliberately:
   reading a browser's cookie store has no place in a public package) into
   `~/.config/wb-microdata-cookie.txt` (permissions 600, values never shown), and downloads with
   `microdata download <url> <dest>` (reads that file if present; never creates or overwrites it). Session not
   recognised: ask once more, then hand back the steps. An access form for a "public use" study is only submitted
   by the agent on the user's explicit order (named studies, dictated purpose), recorded in `PROVENANCE.txt`; a
   license examined by the producer is never filled in by the agent.

## Layout

```
<root>/<country>/<survey>/<year>/
  archives/                      original archives, never modified
  <files of the retained batch>
  collection/                    lowercase .dta symlinks to the retained batch (microdata prepare-collection)
  documentation/                 dictionary (JSON, DDI), questionnaires, documents
  documentation/microdonnees/    inventory.csv, richness.csv, conformance.csv, metadata.json
  PROVENANCE.txt                 URL, date, who accepted the terms, checksums
```

## Package boundary (decision of 2026-12-21)

The microdata module moved out of the generic socio-fiscal core (`socle-socio-fiscal`) into
`openfisca-data-manager` (`openfisca_data_manager/microdata/`, console script `microdata`), EXCEPT reading
Firefox cookies (the World Bank catalog session), which stays out of any public OpenFisca package: it lives in
the standalone script `wb-microdata-cookie` (`~/.local/bin/wb-microdata-cookie`, outside every repository). The
`encodage_c1.py` module (code-page decision) already existed identically in both `openfisca_data_manager` and the
socle; this package reuses the existing copy (`openfisca_data_manager/processing/encodage_c1.py`), it is not
duplicated.

## Findings behind the rule (Côte d'Ivoire, 2026-12-21)

- EHCVM 2021-2022: Stata carries 1,252 variables with categories, the CSV and the dictionary 1,217; the
  dictionary brings 2 labels Stata lacks; 153 variables out of 2,004 have no label anywhere.
- 1988-1989 survey: Stata in format 104 (readable by `pyreadstat`, not by every reader); the SAS transport file
  carries no categories at all; only 10 variables out of 1,502 have labeled categories, including in the
  dictionary; one file has variable names differing from the dictionary's.

Agent: `collecteur-microdonnees` (`agents/collecteur-microdonnees.md`). Package:
`openfisca_data_manager.microdata`.
