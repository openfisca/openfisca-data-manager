"""Survey microdata acquisition and quality checks: inventory, richness, verify, diagnose, consolidate.

A survey is often distributed in several formats (Stata, SPSS, SAS, CSV) carrying the same data but NOT the same
metadata: a CSV loses the value labels, a SAS transport file loses the categories, an old format is only readable
by some libraries. This module answers, without modifying anything in the folder:

- ``inventory``: which data files exist, archives included (nested archives too), and what each carries (rows,
  variables, labels, categories, which reader/encoding opens it)?
- ``richness``: per BATCH (one container x one format), how many variables have a label and categories; which
  batch is the richest; does the study dictionary (DDI) carry more?
- ``verify``: is every file of the dictionary present, with the right row count and the same variables?
- ``diagnose``: structural anomalies independent of the dictionary, to fix BEFORE ``build-collection``: columns
  differing only by case (with a diagnostic: identical/different values), non-UTF-8 metadata (fallback encoding
  used), C1 control characters (0x80-0x9f) in labels/categories/text values (candidate Windows/DOS code page:
  cp1252, cp850, cp437), unreadable files. Kept separate from ``verify``: the question is not conformance to a
  study dictionary (which may not exist) but raw readability of the file.
- ``discover``: for a study in a NADA catalog (World Bank, national statistics institutes), identity, access
  type, documents and metadata downloadable without an account.

Selection rule (:func:`recommend`): among the COMPLETE batches (every file of the dictionary present, readable
and conformant; with no dictionary, every batch), the one with the most labeled variables plus variables with
categories; ties broken by :data:`PREFERENCE`. The dictionary is flagged as the metadata reference if it carries
more labels or categories than the chosen batch, or question texts.

Readers: ``pyreadstat`` (Stata from format 104, SPSS, SAS) with encoding fallback (:data:`ENCODINGS`); ``pandas``
for CSV. Dependencies live in the ``microdata`` extra. An unreadable file is reported with its error, never
silently dropped.

Limits: a batch is judged on its metadata, not on its values (two formats are not compared cell by cell); formats
only available behind a login are invisible to ``discover``; a CSV's companion dictionary is only recognised as
``<name>_dictionary.csv`` (NADA export convention).

Session cookies for the NADA catalog (login-gated downloads) are deliberately OUT of this module: reading a
browser's cookie store does not belong in a public OpenFisca package. See ``wb-microdata-cookie`` (a standalone
script kept outside any repository) and :data:`COOKIE_FILE` for the expected file format.
"""

from __future__ import annotations

import argparse
import collections
import contextlib
import csv
import json
import re
import sys
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from openfisca_data_manager.processing.encodage_c1 import INDECIDABLE, decider

FAMILIES = {
    ".dta": "stata",
    ".sav": "spss",
    ".zsav": "spss",
    ".por": "spss",
    ".sas7bdat": "sas",
    ".xpt": "sas_xport",
    ".ssp": "sas_xport",
    ".csv": "csv",
}
"""Extension -> format family. Unknown extensions are probed by their header (:func:`family`)."""
PREFERENCE = ("stata", "spss", "sas", "sas_xport", "csv")
"""Tie-break order at equal richness: formats with embedded labels and categories first."""
ENCODINGS = (None, "latin1", "cp1252", "cp850")
"""Encodings tried in order (``None``: the one declared by the file)."""
C1_SAMPLE_SIZE = 500
"""Rows sampled from text columns to look for C1 characters in VALUES (on top of labels and categories, always
read in full via metadata); cheap, not an exhaustive scan."""
DICTIONARY_SUFFIX = "_dictionary"
EXTRACTED = "(extracted)"
"""Name of the batch for files dropped as-is in the folder, outside any archive."""


@dataclass
class Variable:
    name: str
    label: str = ""
    categories: dict[str, str] = field(default_factory=dict)  # value (text) -> label
    question: str = ""
    raw: dict = field(default_factory=dict)  # original dictionary record, as published


@dataclass
class DataFile:
    batch: str
    path: str
    name: str
    family: str
    version: str = ""
    reader: str = ""
    encoding: str = ""
    rows: int | None = None
    variables: list[Variable] = field(default_factory=list)
    error: str = ""
    case_issues: list[dict] = field(default_factory=list)  # columns differing only by case
    c1: dict | None = None  # C1 control characters (0x80-0x9f): wrong code page

    @property
    def key(self) -> str:
        return self.name.lower()

    def summary(self) -> dict:
        v = self.variables
        return {
            "batch": self.batch,
            "path": self.path,
            "name": self.name,
            "family": self.family,
            "version": self.version,
            "reader": self.reader,
            "encoding": self.encoding,
            "rows": self.rows,
            "variables": len(v),
            "labeled": sum(_is_labeled(x) for x in v),
            "with_categories": sum(bool(x.categories) for x in v),
            "categories": sum(len(x.categories) for x in v),
            "error": self.error,
        }


def _is_labeled(v: Variable) -> bool:
    """A label equal to the variable name is not a label."""
    return bool(v.label.strip()) and v.label.strip().lower() != v.name.lower()


# --- reading a single file ---


def family(path: Path) -> str:
    """Format family of a file, ``""`` if it is not a recognised data file."""
    known = FAMILIES.get(path.suffix.lower(), "")
    if known == "csv" and path.stem.lower().endswith(DICTIONARY_SUFFIX):
        return ""
    if known:
        return known
    try:
        with path.open("rb") as f:
            header = f.read(40)
    except OSError:
        return ""
    return "sas_xport" if header.startswith(b"HEADER RECORD*******LIBRARY HEADER") else ""


def stata_version(path: Path) -> str:
    with path.open("rb") as f:
        header = f.read(64)
    m = re.search(rb"<release>(\d+)</release>", header)
    return m.group(1).decode() if m else str(header[0]) if header else ""


def _pyreadstat(path: Path, fam: str):
    import pyreadstat

    reader = {
        "stata": pyreadstat.read_dta,
        "sas": pyreadstat.read_sas7bdat,
        "sas_xport": pyreadstat.read_xport,
        "spss": pyreadstat.read_por if path.suffix.lower() == ".por" else pyreadstat.read_sav,
    }[fam]
    last = None
    for encoding in ENCODINGS:
        try:
            _, meta = reader(str(path), metadataonly=True, **({"encoding": encoding} if encoding else {}))
            rows = meta.number_rows
            if rows is None:  # some formats do not declare the row count
                data, _ = reader(
                    str(path), usecols=meta.column_names[:1], **({"encoding": encoding} if encoding else {})
                )
                rows = len(data)
            return meta, rows, encoding or (meta.file_encoding or "declared")
        except Exception as e:  # noqa: BLE001 — try the next encoding, the last error is reported
            last = e
    raise last


def _read_csv(path: Path) -> tuple[int, list[Variable]]:
    with path.open(encoding="utf-8-sig", errors="replace", newline="") as f:
        reader = csv.reader(f)
        names = next(reader, [])
        rows = sum(1 for _ in reader)
    variables = {n: Variable(n) for n in names}
    companion = path.with_name(path.stem + DICTIONARY_SUFFIX + path.suffix)
    if companion.exists():  # NADA export: "info" (label) and "value" (category) rows
        with companion.open(encoding="utf-8-sig", errors="replace", newline="") as f:
            for r in csv.DictReader(f):
                v = variables.get(r.get("name", ""))
                if v is None:
                    continue
                if (r.get("row_type") or "").lower() == "info":
                    v.label = r.get("label") or ""
                elif r.get("value_label"):
                    v.categories[_value(r.get("value"))] = r["value_label"]
    return rows, list(variables.values())


def _value(x) -> str:
    """A category value as text, integers without a decimal (``1.0`` -> ``"1"``) to compare two sources."""
    try:
        y = float(x)
    except (TypeError, ValueError):
        return str(x).strip()
    return str(int(y)) if y == int(y) else str(y)


def _diff_values(a, b) -> str:
    """Text comparison of two columns of the same length: identical, or fill rate and equality on common rows."""
    if a.equals(b):
        return "identical"
    both = a.notna() & b.notna()
    return (
        f"rows {len(a)} ; filled {int(a.notna().sum())}/{int(b.notna().sum())} ; both {int(both.sum())} ; "
        f"equal on both {int((a[both] == b[both]).sum()) if both.any() else 0}"
    )


def case_collisions(path: Path, fam: str, meta) -> list[dict]:
    """Columns of a Stata/SPSS/SAS file differing only by case (e.g. EHCVM Mali 2018, ``s07b_me_mli2018``:
    ``s07bq03a`` / ``s07Bq03a``), with their value diagnostic: ``identical``, or fill rate on each side and
    equality on common rows. Changes nothing; only re-reads the columns involved (not the whole file) to compare
    values, labels being already in ``meta``."""
    groups: dict[str, list[str]] = {}
    for n in meta.column_names:
        groups.setdefault(n.lower(), []).append(n)
    pairs = [(key, names) for key, names in groups.items() if len(names) >= 2]
    if not pairs:
        return []
    import pyreadstat

    reader_fn = {
        "stata": pyreadstat.read_dta,
        "sas": pyreadstat.read_sas7bdat,
        "sas_xport": pyreadstat.read_xport,
        "spss": pyreadstat.read_por if path.suffix.lower() == ".por" else pyreadstat.read_sav,
    }[fam]
    all_columns = [n for _, names in pairs for n in names]
    df = last = None
    for encoding in ENCODINGS:
        try:
            df, _ = reader_fn(
                str(path),
                usecols=all_columns,
                apply_value_formats=False,
                **({"encoding": encoding} if encoding else {}),
            )
            break
        except Exception as e:  # noqa: BLE001 — try the next encoding
            last = e
    if df is None:
        return [{"columns": " ".join(names), "diagnostic": f"unreadable for comparison: {last}"} for _, names in pairs]
    labels = meta.column_names_to_labels or {}
    rows = []
    for _, names in pairs:
        for i in range(1, len(names)):
            diag = _diff_values(df[names[0]], df[names[i]])
            rows.append(
                {
                    "columns": f"{names[0]} {names[i]}",
                    "diagnostic": diag + f" ; labels « {labels.get(names[0], '')} » / « {labels.get(names[i], '')} »",
                }
            )
    return rows


def diagnose_c1(path: Path, fam: str, meta) -> dict | None:
    """C1 control characters (0x80-0x9f) in variable labels, categories and a sample of text column values
    (:data:`C1_SAMPLE_SIZE` rows, cheap): signature of a Windows or DOS file decoded wrongly as latin1. The page is
    decided by :func:`openfisca_data_manager.processing.encodage_c1.decider` (several pages tried and compared,
    scored for plausibility; "undecidable" if none dominates clearly) — the same rule as the collection-build
    repair. ``None`` if no C1; otherwise the decision and one row per value."""
    values: dict[str, list[str]] = {"(variable labels)": [lab for lab in (meta.column_labels or []) if lab]}
    for n, categories in (meta.variable_value_labels or {}).items():
        values[f"{n} (categories)"] = [lab for lab in categories.values() if isinstance(lab, str)]
    types = getattr(meta, "readstat_variable_types", None) or {}
    text_columns = [n for n in meta.column_names if types.get(n) == "string"]
    if text_columns:
        import pyreadstat

        reader_fn = {
            "stata": pyreadstat.read_dta,
            "sas": pyreadstat.read_sas7bdat,
            "sas_xport": pyreadstat.read_xport,
            "spss": pyreadstat.read_por if path.suffix.lower() == ".por" else pyreadstat.read_sav,
        }[fam]
        try:
            sample, _ = reader_fn(str(path), usecols=text_columns, apply_value_formats=False, row_limit=C1_SAMPLE_SIZE)
            for n in text_columns:
                values[n] = [v for v in sample[n].dropna().unique().tolist() if isinstance(v, str)]
        except Exception:  # noqa: BLE001 — the sample is a bonus, not a precondition for reading
            pass
    decision = decider(values, table=path.stem)
    if decision is None:
        return None
    example = next(iter(decision.remplacements.items()), None)
    return {
        "page": decision.page,
        "reason": decision.motif,
        "columns": " ".join(sorted({x["colonne"] for x in decision.lignes})),
        "values": len(decision.lignes),
        "repairable": len(decision.remplacements),
        "undecidable": sum(x["retenu"].startswith(INDECIDABLE) for x in decision.lignes),
        "example_before": example[0][1] if example else "",
        "example_after": example[1] if example else "",
        "rows": decision.lignes,
    }


def read_file(path: Path, batch: str = EXTRACTED, logical: str | None = None) -> DataFile | None:
    """Metadata of a data file; ``None`` if the file is not one."""
    fam = family(path)
    if not fam:
        return None
    f = DataFile(batch=batch, path=logical or str(path), name=path.stem, family=fam)
    try:
        if fam == "csv":
            f.reader, f.encoding = "csv", "utf-8"
            f.rows, f.variables = _read_csv(path)
        else:
            if fam == "stata":
                f.version = stata_version(path)
            meta, f.rows, f.encoding = _pyreadstat(path, fam)
            f.reader = "pyreadstat"
            categories = meta.variable_value_labels or {}
            f.variables = [
                Variable(n, lab or "", {_value(k): str(x) for k, x in categories.get(n, {}).items()})
                for n, lab in zip(meta.column_names, meta.column_labels or [""] * len(meta.column_names), strict=False)
            ]
            # case and C1 detection must not make the file unreadable
            with contextlib.suppress(Exception):
                f.case_issues = case_collisions(path, fam, meta)
            with contextlib.suppress(Exception):
                f.c1 = diagnose_c1(path, fam, meta)
    except Exception as e:  # noqa: BLE001 — an unreadable file is reported, not skipped
        f.error = f"{type(e).__name__}: {str(e)[:120]}"
    return f


# --- walking a folder, archives included ---


def walk(folder: Path, archives: bool = True):
    """``(batch, logical path, real path)`` of each file in the folder; ``.zip`` archives are opened in a
    temporary folder, archives they contain too. Batch: the top-level archive, or :data:`EXTRACTED`."""
    folder = Path(folder)
    with tempfile.TemporaryDirectory(prefix="microdata-") as tmp:
        counter = [0]

        def open_archive(archive: Path, batch: str, logical: str):
            counter[0] += 1
            target = Path(tmp) / str(counter[0])
            try:
                with zipfile.ZipFile(archive) as z:
                    z.extractall(target)
            except (zipfile.BadZipFile, OSError, NotImplementedError):
                return
            for p in sorted(x for x in target.rglob("*") if x.is_file()):
                rel = f"{logical}!/{p.relative_to(target).as_posix()}"
                if p.suffix.lower() == ".zip":
                    yield from open_archive(p, batch, rel)
                else:
                    yield batch, rel, p

        for p in sorted(x for x in folder.rglob("*") if x.is_file()):
            rel = p.relative_to(folder).as_posix()
            if p.suffix.lower() == ".zip":
                if archives:
                    yield from open_archive(p, rel, rel)
            else:
                yield EXTRACTED, rel, p


def inventory(folder: Path, archives: bool = True) -> list[DataFile]:
    files = []
    for batch, logical, real in walk(folder, archives):
        f = read_file(real, batch, logical)
        if f is not None:
            f.batch = f"{batch} [{f.family}]"
            files.append(f)
    return files


# --- study dictionary (DDI) ---


@dataclass
class Dictionary:
    source: str
    identifier: str
    title: str
    files: dict[str, dict]  # key (lowercase name) -> {name, rows, variables: [Variable], raw}
    study: dict = field(default_factory=dict)  # study and document description, as published
    groups: list = field(default_factory=list)  # variable groups, as published

    def variables(self) -> list[Variable]:
        return [v for f in self.files.values() for v in f["variables"]]


def _text(x) -> str:
    return x if isinstance(x, str) else ""


def read_dictionary_json(path: Path) -> Dictionary:
    """JSON export of a NADA study (``metadata/export/<id>/json``)."""
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    study = (d.get("study_desc") or {}).get("title_statement") or {}
    by_id, files = {}, {}
    for f in d.get("data_files") or []:
        name = Path(_text(f.get("file_name"))).stem
        entry = {
            "name": name,
            "rows": _as_int(f.get("case_count")),
            "expected": _as_int(f.get("var_count")),
            "variables": [],
            "raw": f,
        }
        files[name.lower()] = by_id[f.get("file_id")] = entry
    for v in d.get("variables") or []:
        f = by_id.get(v.get("file_id") or v.get("fid"))
        if f is not None:
            f["variables"].append(
                Variable(
                    _text(v.get("name")),
                    _text(v.get("labl")),
                    {
                        _value(c.get("value")): _text(c.get("labl"))
                        for c in v.get("var_catgry") or []
                        if _text(c.get("labl"))
                    },
                    _text(
                        (v.get("var_qstn") or {}).get("qstn_qstnlit")
                        if isinstance(v.get("var_qstn"), dict)
                        else v.get("var_qstn_qstnlit")
                    ),
                    v,
                )
            )
    return Dictionary(
        str(path),
        _text(study.get("idno")),
        _text(study.get("title")),
        files,
        {k: d[k] for k in ("schematype", "type", "doc_desc", "study_desc", "tags") if k in d},
        d.get("variable_groups") or [],
    )


def _as_int(x):
    try:
        return int(x)
    except (TypeError, ValueError):
        return None


def find_dictionary(folder: Path) -> Dictionary | None:
    """First study JSON export found in the folder (keys ``data_files`` and ``variables``)."""
    for p in sorted(Path(folder).rglob("*.json")):
        try:
            head = p.read_text(encoding="utf-8")[:4000]
        except (OSError, UnicodeDecodeError):
            continue
        if '"schematype"' in head or '"study_desc"' in head:
            try:
                dic = read_dictionary_json(p)
            except (ValueError, AttributeError):
                continue
            if dic.files:
                return dic
    return None


# --- richness, verification, recommendation ---

ALIASES: dict[str, str] = {}
"""Dictionary file name (lowercase) -> real name (lowercase), when they differ (``--alias`` option)."""


def compare_to_dictionary(files: list[DataFile], dic: Dictionary) -> list[dict]:
    """One row per (batch, dictionary file): present, rows and variables conformant, variable names missing from
    one side or the other."""
    rows = []
    for batch in sorted({f.batch for f in files}):
        in_batch = {f.key: f for f in files if f.batch == batch}
        for key, expected in dic.files.items():
            f = in_batch.get(ALIASES.get(key, key))
            expected_names = {v.name.lower() for v in expected["variables"]}
            row = {
                "batch": batch,
                "file": expected["name"],
                "present": f is not None,
                "readable": bool(f and not f.error),
                "rows_expected": expected["rows"],
                "rows": f.rows if f else None,
                "variables_expected": expected["expected"],
                "variables": len(f.variables) if f else None,
                "missing": "",
                "extra": "",
            }
            if f and not f.error:
                names = {v.name.lower() for v in f.variables}
                if expected_names:
                    row["missing"] = " ".join(sorted(expected_names - names))
                    row["extra"] = " ".join(sorted(names - expected_names))
            row["conformant"] = bool(
                row["readable"]
                and row["rows"] == expected["rows"]
                and row["variables"] == expected["expected"]
                and not row["missing"]
                and not row["extra"]
            )
            rows.append(row)
        outside = sorted(set(in_batch) - {ALIASES.get(c, c) for c in dic.files})
        for key in outside:
            rows.append(
                {
                    "batch": batch,
                    "file": in_batch[key].name,
                    "present": True,
                    "readable": not in_batch[key].error,
                    "rows_expected": None,
                    "rows": in_batch[key].rows,
                    "variables_expected": None,
                    "variables": len(in_batch[key].variables),
                    "missing": "",
                    "extra": "outside dictionary",
                    "conformant": False,
                }
            )
    return rows


def richness(files: list[DataFile], dic: Dictionary | None = None) -> list[dict]:
    """One row per batch, then one for the dictionary: files, variables, labeled, with categories."""
    conformance = {}
    if dic is not None:
        for row in compare_to_dictionary(files, dic):
            if row["rows_expected"] is not None or row["variables_expected"] is not None:
                c = conformance.setdefault(row["batch"], [0, 0])
                c[0] += 1
                c[1] += row["conformant"]
    batches = []
    for batch in sorted({f.batch for f in files}):
        in_batch = [f for f in files if f.batch == batch]
        v = [x for f in in_batch for x in f.variables]
        expected, conformant = conformance.get(batch, (None, None))
        batches.append(
            {
                "batch": batch,
                "family": in_batch[0].family,
                "files": len(in_batch),
                "unreadable": sum(bool(f.error) for f in in_batch),
                "variables": len(v),
                "labeled": sum(_is_labeled(x) for x in v),
                "with_categories": sum(bool(x.categories) for x in v),
                "categories": sum(len(x.categories) for x in v),
                "questions": 0,
                "dictionary_files": expected,
                "conformant": conformant,
                "complete": expected is None or expected == conformant,
            }
        )
    if dic is not None:
        v = dic.variables()
        batches.append(
            {
                "batch": "DICTIONARY",
                "family": "ddi",
                "files": len(dic.files),
                "unreadable": 0,
                "variables": len(v),
                "labeled": sum(_is_labeled(x) for x in v),
                "with_categories": sum(bool(x.categories) for x in v),
                "categories": sum(len(x.categories) for x in v),
                "questions": sum(bool(x.question) for x in v),
                "dictionary_files": None,
                "conformant": None,
                "complete": True,
            }
        )
    return batches


def recommend(batches: list[dict]) -> dict:
    """Recommended working batch and the dictionary's role (see the rule at the top of the module)."""
    data = [x for x in batches if x["family"] != "ddi"]
    dic = next((x for x in batches if x["family"] == "ddi"), None)
    complete = [x for x in data if x["complete"] and not x["unreadable"]]
    candidates = complete or data
    if not candidates:
        return {"batch": None, "reason": "no readable data file", "dictionary": ""}

    def rank(x):
        order = PREFERENCE.index(x["family"]) if x["family"] in PREFERENCE else len(PREFERENCE)
        return (-(x["labeled"] + x["with_categories"]), order)

    chosen = min(candidates, key=rank)
    reason = (
        f"{chosen['labeled']} labeled variables and {chosen['with_categories']} with categories out of "
        f"{chosen['variables']}"
    )
    if not complete:
        reason += " ; NO batch is complete and conformant"
    more = ""
    if dic is not None:
        gains = [
            f"{dic[k] - chosen[k]} more {label}"
            for k, label in (
                ("labeled", "labels"),
                ("with_categories", "variables with categories"),
                ("categories", "categories"),
            )
            if dic[k] > chosen[k]
        ]
        if dic["questions"]:
            gains.append(f"{dic['questions']} question texts")
        more = ("metadata reference: " + ", ".join(gains)) if gains else "brings nothing more than the batch"
    return {"batch": chosen["batch"], "reason": reason, "dictionary": more}


def consolidate(files: list[DataFile], batch: str, dic: Dictionary | None) -> dict:
    """Richest metadata, variable by variable: the batch's first, completed by the dictionary.

    Label: the file's if it has one, else the dictionary's. Categories: union of both, the file winning on a
    shared value; a value labeled differently on both sides is counted (``conflicts``). Each contribution keeps
    its source (``file``, ``dictionary``, ``both``, ``none``).

    Nothing the producer publishes is lost: the study description (``study``), variable groups (``groups``), the
    dictionary record of each file and variable (``dictionary``: format, range, statistics, categories without a
    label with their frequencies...) are copied as-is next to the consolidated fields. Dictionary variables absent
    from the batch are listed (``missing_from_batch``), with their record."""
    in_batch = {f.key: f for f in files if f.batch == batch and not f.error}
    in_dic = {ALIASES.get(c, c): f for c, f in (dic.files.items() if dic else ())}
    out = {
        "batch": batch,
        "dictionary": dic.identifier if dic else "",
        "dictionary_source": dic.source if dic else "",
        "study": dic.study if dic else {},
        "groups": dic.groups if dic else [],
        "files": {},
    }
    tally = {
        "variables": 0,
        "label_file": 0,
        "label_dictionary": 0,
        "no_label": 0,
        "categories_file": 0,
        "categories_dictionary": 0,
        "categories_both": 0,
        "conflicts": 0,
    }
    for key, f in sorted(in_batch.items()):
        in_file = in_dic.get(key) or {"variables": [], "raw": {}}
        ref = {v.name.lower(): v for v in in_file["variables"]}
        variables = []
        for v in f.variables:
            d = ref.get(v.name.lower(), Variable(v.name))
            if _is_labeled(v):
                label, source = v.label, "file"
            elif _is_labeled(d):
                label, source = d.label, "dictionary"
            else:
                label, source = "", "none"
            categories = {**d.categories, **v.categories}
            conflicts = sum(
                1
                for k in v.categories.keys() & d.categories.keys()
                if v.categories[k].strip().lower() != d.categories[k].strip().lower()
            )
            source_c = (
                "both"
                if v.categories and d.categories
                else "file"
                if v.categories
                else "dictionary"
                if d.categories
                else "none"
            )
            tally["variables"] += 1
            tally[{"file": "label_file", "dictionary": "label_dictionary", "none": "no_label"}[source]] += 1
            if source_c != "none":
                tally["categories_" + source_c] += 1
            tally["conflicts"] += conflicts
            variables.append(
                {
                    "name": v.name,
                    "label": label,
                    "source_label": source,
                    "categories": categories,
                    "source_categories": source_c,
                    "conflicts": conflicts,
                    **({"question": d.question} if d.question else {}),
                    **({"dictionary": d.raw} if d.raw else {}),
                }
            )
        present = {v.name.lower() for v in f.variables}
        out["files"][f.name] = {
            "path": f.path,
            "rows": f.rows,
            "version": f.version,
            "encoding": f.encoding,
            "dictionary": in_file["raw"],
            "variables": variables,
            "missing_from_batch": [
                v.raw or {"name": v.name} for v in in_file["variables"] if v.name.lower() not in present
            ],
        }
    out["files_missing_from_batch"] = [
        f["raw"] or {"file_name": f["name"]} for c, f in in_dic.items() if c not in in_batch
    ]
    out["tally"] = tally
    return out


# --- NADA catalog ---


def discover(url: str, client=None) -> dict:
    """Identity, access and documents of a study in a NADA catalog, without a login."""
    import httpx

    m = re.match(r"(https?://[^/]+)(?:/index\.php)?/catalog/(\d+)", url)
    if not m:
        raise ValueError(f"unrecognised study URL (expected …/catalog/<number>): {url}")
    base, number = m.groups()
    client = client or httpx.Client(follow_redirects=True, timeout=60, headers={"User-Agent": "Mozilla/5.0"})
    study = client.get(f"{base}/metadata/export/{number}/json").json()
    sd = study.get("study_desc") or {}
    access = client.get(f"{base}/catalog/{number}/get-microdata").text
    documents = client.get(f"{base}/catalog/{number}/related-materials").text
    return {
        "url": f"{base}/catalog/{number}",
        "identifier": (sd.get("title_statement") or {}).get("idno"),
        "title": (sd.get("title_statement") or {}).get("title"),
        "collection_dates": [
            (c.get("start"), c.get("end")) for c in (sd.get("study_info") or {}).get("coll_dates") or []
        ],
        "files": len(study.get("data_files") or []),
        "variables": len(study.get("variables") or []),
        **read_access_page(access),
        "metadata": {"json": f"{base}/metadata/export/{number}/json", "ddi": f"{base}/metadata/export/{number}/ddi"},
        "documents": [{**d, "name": _document_name(client, d["url"])} for d in read_documents(documents, base)],
    }


def _document_name(client, url: str) -> str:
    """File name announced by the server for a download link (``Content-Disposition`` header)."""
    try:
        header = client.head(url).headers.get("content-disposition", "")
    except Exception:  # noqa: BLE001 — a missing name does not block discovery
        return ""
    m = re.search(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)", header, re.IGNORECASE)
    return m.group(1).strip() if m else ""


def read_access_page(html: str) -> dict:
    """Access type shown by the "Get microdata" page and whether a login is required."""
    text = re.sub(r"<[^>]+>", " ", html)
    m = re.search(r"Get Microdata\s*\(([^)]+)\)", text, re.IGNORECASE)
    return {
        "access": m.group(1).strip() if m else "",
        "login_required": bool(re.search(r"Login to access", text, re.IGNORECASE)),
    }


def read_documents(html: str, base: str) -> list[dict]:
    """``…/download/<n>`` links of the documents page, with the file name carried by the link."""
    seen, documents = set(), []
    for m in re.finditer(r'href="([^"]*/catalog/\d+/download/\d+[^"]*)"[^>]*?(?:title="([^"]*)")?', html):
        link = m.group(1) if m.group(1).startswith("http") else base + m.group(1)
        link = re.sub(r"(?<!:)//+", "/", link)
        if link not in seen:
            seen.add(link)
            documents.append({"url": link, "title": m.group(2) or ""})
    return documents


# --- catalog session cookie: read-only, file format only ---

COOKIE_FILE = Path("~/.config/wb-microdata-cookie.txt")
"""One line in the HTTP ``Cookie`` header format (``name=value; name=value``), permissions 600. Produced by the
standalone script ``wb-microdata-cookie`` (reads the user's Firefox session; kept outside any repository: reading
a browser's cookie store has no place in a public OpenFisca package). This module only reads it."""


def read_cookie_header(path: Path = COOKIE_FILE) -> str:
    """Content of the cookie file, as a ``Cookie:`` header value. Raises ``FileNotFoundError`` with the command
    to run if the file is missing; never creates it."""
    path = path.expanduser()
    if not path.exists():
        raise FileNotFoundError(
            f"{path} not found: run wb-microdata-cookie (after logging in to the catalog in Firefox)"
        )
    return path.read_text(encoding="utf-8").strip()


def session_open(url: str, cookie_file: Path = COOKIE_FILE, client=None) -> bool:
    """Is ``url`` (e.g. ``…/catalog/<n>/get-microdata``) served to a logged-in user?"""
    import httpx

    header = read_cookie_header(cookie_file)
    client = client or httpx.Client(follow_redirects=True, timeout=60, headers={"User-Agent": "Mozilla/5.0"})
    html = client.get(url, headers={"Cookie": header}).text
    return bool(re.search(r"logout", html, re.IGNORECASE)) and not read_access_page(html)["login_required"]


def download(url: str, dest: Path, cookie_file: Path | None = COOKIE_FILE, client=None) -> Path:
    """Downloads ``url`` to ``dest`` (a directory: the server-announced file name is used), sending the
    ``Cookie`` header read from ``cookie_file`` if given. Does not create or alter the cookie file."""
    import httpx

    headers = {"User-Agent": "Mozilla/5.0"}
    if cookie_file is not None:
        cookie_file = Path(cookie_file).expanduser()
        if cookie_file.exists():
            headers["Cookie"] = read_cookie_header(cookie_file)
    client = client or httpx.Client(follow_redirects=True, timeout=120, headers=headers)
    with client.stream("GET", url) as r:
        r.raise_for_status()
        dest = Path(dest)
        if dest.is_dir():
            name = _document_name(client, url) or url.rsplit("/", 1)[-1] or "download"
            dest = dest / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("wb") as f:
            for chunk in r.iter_bytes():
                f.write(chunk)
    return dest


# --- collection/ folder (prepare-collection) ---


def prepare_collection(survey_dir: Path, output: Path | None = None) -> dict:
    """Creates ``<survey_dir>/collection/`` with lowercase ``.dta`` symlinks to the retained batch's files sitting
    at the root of ``survey_dir`` (``archives/``, ``documentation/`` and ``collection/`` itself excluded), so that
    ``build-collection`` picks up neither the documentation CSVs nor uppercase ``.DTA`` files (see
    ``~/data/<country>/<survey>/<year>/collection`` for the expected shape). Returns the ``raw_data.ini`` section
    to add (the CLI prints it; this function never writes it)."""
    survey_dir = Path(survey_dir).expanduser().resolve()
    excluded_dirs = {"archives", "documentation", "collection"}
    sources = sorted(
        p
        for p in survey_dir.iterdir()
        if p.is_file() and p.suffix.lower() == ".dta" and p.parent.name not in excluded_dirs
    )
    collection_dir = survey_dir / "collection"
    collection_dir.mkdir(exist_ok=True)
    created = []
    for p in sources:
        link = collection_dir / p.name.lower()
        if link.exists() or link.is_symlink():
            link.unlink()
        link.symlink_to(Path("..") / p.name)
        created.append(link.name)
    survey, year, country = survey_dir.parent.name, survey_dir.name, survey_dir.parent.parent.name
    section = f"[{survey}_{country}]\n{year} = {collection_dir}/\n"
    result = {"collection_dir": str(collection_dir), "files": created, "section": section}
    if output is not None:
        output = Path(output)
        output.mkdir(parents=True, exist_ok=True)
        (output / "prepare_collection.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8"
        )
    return result


# --- command-line interface ---


def _write_csv(path: Path, rows: list[dict]) -> None:
    if not rows:
        return
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def _table(rows: list[dict], columns: list[str]) -> str:
    widths = [max(len(c), *(len(str(x.get(c, ""))) for x in rows)) for c in columns]
    out = ["  ".join(c.ljust(w) for c, w in zip(columns, widths, strict=True))]
    out += ["  ".join(str(x.get(c, "")).ljust(w) for c, w in zip(columns, widths, strict=True)) for x in rows]
    return "\n".join(out)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="microdata", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name, help_ in (
        ("inventory", "data files of the folder, archives included"),
        ("richness", "metadata richness per batch and recommended batch"),
        ("verify", "conformance to the study dictionary"),
        (
            "diagnose",
            "columns differing only by case, non-UTF-8 metadata, unreadable files "
            "(independent of the dictionary; run before build-collection)",
        ),
        ("consolidate", "richest metadata per variable (recommended batch + dictionary)"),
        (
            "check",
            "values (outside categories, sentinels, empty/constant columns) and keys/merges "
            "(declared with --key/--link, else candidates); reads every value",
        ),
    ):
        p = sub.add_parser(name, help=help_)
        p.add_argument("folder", type=Path)
        p.add_argument("--no-archives", action="store_true", help="do not open .zip archives")
        p.add_argument(
            "--exclude",
            action="append",
            default=[],
            metavar="PATTERN",
            help="relative path to skip (fnmatch pattern, e.g. 'documentation/*'); repeatable",
        )
        p.add_argument("--batch", help="batch to consolidate (default: the recommended batch)")
        p.add_argument("--dictionary", type=Path, help="study JSON export (default: searched in the folder)")
        p.add_argument(
            "--alias",
            action="append",
            default=[],
            metavar="DICT=REAL",
            help="dictionary file name = real name, when they differ",
        )
        p.add_argument("--output", type=Path, help="folder to write the CSV detail to (nothing written without)")
        if name == "check":
            p.add_argument(
                "--key", action="append", default=[], metavar="FILE=COL[,COL]", help="declared key; repeatable"
            )
            p.add_argument(
                "--link",
                action="append",
                default=[],
                metavar="CHILD:PARENT:COL[=PARENT_COL][,…]",
                help="declared child -> parent link; repeatable",
            )
            p.add_argument("--max-bytes", type=int, help="do not read the values of larger files (reported)")
    p = sub.add_parser("discover", help="identity, access and documents of a study in a NADA catalog")
    p.add_argument("url")
    p = sub.add_parser(
        "download", help="downloads a URL, sending the Cookie header from an existing cookie file (never creates it)"
    )
    p.add_argument("url")
    p.add_argument("dest", type=Path)
    p.add_argument("--cookie-file", type=Path, default=COOKIE_FILE)
    p.add_argument("--no-cookie", action="store_true", help="do not send a Cookie header")
    p = sub.add_parser(
        "prepare-collection",
        help="creates collection/ (lowercase .dta symlinks) and prints the "
        "raw_data.ini section to add (does not write it)",
    )
    p.add_argument("folder", type=Path)
    p.add_argument("--output", type=Path, help="folder to write prepare_collection.json to")
    a = parser.parse_args(argv)

    if a.command == "download":
        dest = download(a.url, a.dest, cookie_file=None if a.no_cookie else a.cookie_file)
        print(f"written: {dest}")
        return 0

    if a.command == "prepare-collection":
        result = prepare_collection(a.folder, a.output)
        print(f"collection: {result['collection_dir']} ({len(result['files'])} files)")
        print("\nraw_data.ini section to add:\n" + result["section"])
        return 0

    if a.command == "discover":
        print(json.dumps(discover(a.url), ensure_ascii=False, indent=1))
        return 0

    for pair in a.alias:
        dict_name, _, real = pair.partition("=")
        ALIASES[dict_name.lower()] = real.lower()
    from fnmatch import fnmatch

    files = [
        f for f in inventory(a.folder, archives=not a.no_archives) if not any(fnmatch(f.path, m) for m in a.exclude)
    ]
    dic = read_dictionary_json(a.dictionary) if a.dictionary else find_dictionary(a.folder)
    unreadable = [f for f in files if f.error]
    batches = richness(files, dic)
    gaps = compare_to_dictionary(files, dic) if dic is not None else []
    diagnostics = []
    c1_detail = []
    for f in files:
        if f.error:
            diagnostics.append(
                {"type": "unreadable", "batch": f.batch, "file": f.path, "columns": "", "diagnostic": f.error}
            )
        if f.encoding in ("latin1", "cp1252", "cp850"):
            diagnostics.append(
                {
                    "type": "encoding",
                    "batch": f.batch,
                    "file": f.path,
                    "columns": "",
                    "diagnostic": f"non-UTF-8 metadata, read as {f.encoding}",
                }
            )
        for c in f.case_issues:
            diagnostics.append({"type": "case", "batch": f.batch, "file": f.path, **c})
        if f.c1:
            c = f.c1
            diagnostics.append(
                {
                    "type": "c1_mojibake",
                    "batch": f.batch,
                    "file": f.path,
                    "columns": c["columns"],
                    "diagnostic": f"page {c['page']} ({c['reason']}) ; {c['values']} value(s), "
                    f"{c['repairable']} repairable, {c['undecidable']} undecidable"
                    + (
                        f" ; example « {c['example_before']} » -> « {c['example_after']} »"
                        if c["example_before"]
                        else ""
                    ),
                }
            )
            c1_detail.extend({"batch": f.batch, "file": f.path, **x} for x in c["rows"])
    if a.output:  # full detail, whatever the subcommand
        a.output.mkdir(parents=True, exist_ok=True)
        _write_csv(a.output / "inventory.csv", [f.summary() for f in files])
        _write_csv(a.output / "richness.csv", batches)
        _write_csv(a.output / "conformance.csv", gaps)
        _write_csv(a.output / "diagnostic.csv", diagnostics)
        _write_csv(a.output / "encodage_c1.csv", c1_detail)  # one row per C1 value, decoding by page
    if a.command == "check":
        from openfisca_data_manager.microdata import checks

        keys = {}
        for x in a.key:
            file, _, cols = x.partition("=")
            keys[file] = tuple(cols.split(","))
        links = []
        for x in a.link:
            child, parent, cols = x.split(":", 2)
            pairs = tuple((c.partition("=")[0], c.partition("=")[2] or c.partition("=")[0]) for c in cols.split(","))
            links.append(checks.Link(child, parent, pairs))
        findings, _, _ = checks.check_files(a.folder, files, keys, tuple(links), a.max_bytes)
        if a.output:
            _write_csv(a.output / "checks.csv", findings)
        shown = [f for f in findings if f["severity"] != "info"]
        print(_table(shown, ["severity", "check", "file", "column", "finding"]) if shown else "no error nor warning")
        tally = collections.Counter((f["severity"], f["check"]) for f in findings)
        print("\ntotal: " + ", ".join(f"{s} {c} {n}" for (s, c), n in sorted(tally.items())))
        return 0
    if a.command == "inventory":
        per_batch = {}
        for f in files:
            x = per_batch.setdefault(
                f.batch, {"batch": f.batch, "files": 0, "unreadable": 0, "versions": set(), "encodings": set()}
            )
            x["files"] += 1
            x["unreadable"] += bool(f.error)
            x["versions"].add(f.version)
            x["encodings"].add(f.encoding)
        rows = [
            {
                **x,
                "versions": " ".join(sorted(v for v in x["versions"] if v)),
                "encodings": " ".join(sorted(e for e in x["encodings"] if e)),
            }
            for x in per_batch.values()
        ]
        print(
            _table(rows, ["batch", "files", "unreadable", "versions", "encodings"])
            if rows
            else "no recognised data file"
        )
    elif a.command == "richness":
        print(
            _table(
                batches,
                [
                    "batch",
                    "files",
                    "variables",
                    "labeled",
                    "with_categories",
                    "categories",
                    "questions",
                    "conformant",
                    "complete",
                ],
            )
        )
        r = recommend(batches)
        print(f"\nrecommended batch: {r['batch']} ({r['reason']})")
        if r["dictionary"]:
            print(f"dictionary: {r['dictionary']}")
        print(
            "rule: among complete batches, the most (labeled variables + variables with categories); ties: "
            + " > ".join(PREFERENCE)
        )
    elif a.command == "diagnose":
        if diagnostics:
            print(_table(diagnostics, ["type", "batch", "file", "columns", "diagnostic"]))
        else:
            print("no anomaly detected (case, encoding, reading)")
        print(
            f"\ntotal: {len(diagnostics)} (case "
            f"{sum(1 for d in diagnostics if d['type'] == 'case')}, encoding "
            f"{sum(1 for d in diagnostics if d['type'] == 'encoding')}, unreadable "
            f"{sum(1 for d in diagnostics if d['type'] == 'unreadable')})"
        )
    elif a.command == "consolidate":
        batch = a.batch or recommend(batches)["batch"]
        c = consolidate(files, batch, dic)
        print(f"batch: {batch}\n" + "  ".join(f"{k}={v}" for k, v in c["tally"].items()))
        if a.output:
            (a.output / "metadata.json").write_text(json.dumps(c, ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"written: {a.output / 'metadata.json'}")
    else:
        if dic is None:
            print("no study dictionary found (JSON export): --dictionary", file=sys.stderr)
            return 2
        per_batch = {}
        for e in gaps:
            x = per_batch.setdefault(
                e["batch"],
                {"batch": e["batch"], "expected": 0, "present": 0, "conformant": 0, "outside_dictionary": 0},
            )
            if e["extra"] == "outside dictionary":
                x["outside_dictionary"] += 1
                continue
            x["expected"] += 1
            x["present"] += e["present"]
            x["conformant"] += e["conformant"]
        print(f"dictionary: {dic.identifier} ({len(dic.files)} files)")
        print(_table(list(per_batch.values()), ["batch", "expected", "present", "conformant", "outside_dictionary"]))
        for e in gaps:
            if e["extra"] == "outside dictionary":
                print(
                    f"  {e['batch']} / {e['file']}: outside dictionary (different name? --alias DICT_NAME={e['file']})"
                )
            elif not e["present"] and per_batch[e["batch"]]["present"]:
                print(f"  {e['batch']} / {e['file']}: missing")
        for e in [e for e in gaps if e["present"] and not e["conformant"] and e["extra"] != "outside dictionary"][:12]:
            print(
                f"  {e['batch']} / {e['file']}: present={e['present']} rows {e['rows']}/{e['rows_expected']} "
                f"variables {e['variables']}/{e['variables_expected']} missing[{e['missing'][:60]}] "
                f"extra[{e['extra'][:60]}]"
            )
    for f in unreadable[:10]:
        print(f"unreadable: {f.path} ({f.error})", file=sys.stderr)
    return 1 if unreadable else 0
