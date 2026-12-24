"""Model-free checks on survey VALUES (the metadata checks are in :mod:`openfisca_data_manager.microdata.core`).

- values: empty and constant columns, codes outside the declared categories, non-integer values in a categorical
  variable, sentinels (an isolated 9…9 or −1/−9/−99 peak that no category documents);
- keys and merges: declared keys (unique, not missing), declared child → parent links (orphans, of which with a
  missing key; parents without children; match rate; incompatible types), and, when nothing is declared,
  candidate keys and links.

Nothing is fixed: each finding is a row ``{step, severity, check, file, column, finding, detail}``. Steps follow
the preparation plan: E0 inventory, E1 reading and values, E2 keys and merges. Thresholds were tuned on EHCVM 2021
(Senegal, Côte d'Ivoire, Mali) and the Tunisian ENBCV 2021 (tbs-explorer, 2026-12-22); see
``docs/microdata-surveys.md``.
"""

from __future__ import annotations

import collections
import itertools
import re
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

COLUMNS = ("step", "severity", "check", "file", "column", "finding", "detail")
SENTINEL_MIN = 10
"""Minimum occurrences of a sentinel candidate."""
SENTINEL_SHARE = 0.001
"""Minimum share of filled values of a sentinel candidate."""
SURVEY_SOLUTIONS_MISSING = -999_999_999
"""Missing value written by Survey Solutions (CAPI) in numeric and roster-member columns. No survey quantity takes
this value: it is reported whatever its count, even once (a member number left at -999999999 attaches an owner or
a parent to nobody, silently)."""
SENTINEL_RATIO = 5
"""Isolated peak: the neighbouring value is at most half the extreme (99 after 31), or the extreme is at least
this many times more frequent than it."""
CATEGORICAL_MIN = 0.5
"""A column with categories whose values fall outside them for more than this share is a quantity with a few
labeled special codes (« 99 = don't know », GPS), not a categorical variable: neither "outside categories" nor
"non-integer"."""
CANDIDATES_MAX = 500
"""Column combinations tried per candidate key size (2 or 3 columns)."""
CANDIDATE_LINK_MIN = 50.0
"""Below this match rate (%), a candidate link is discarded: same names, different meaning."""
READERS = {"stata", "spss", "sas", "sas_xport", "csv"}


@dataclass(frozen=True)
class Link:
    child: str
    parent: str
    key: tuple[tuple[str, str], ...]  # (child column, parent column)


def finding(step, severity, check, file, column, text, detail="") -> dict:
    return dict(zip(COLUMNS, (step, severity, check, file, column, text, detail), strict=True))


def read_values(path: Path, family: str, encoding: str = "") -> tuple[pd.DataFrame, dict[str, dict]]:
    """Raw values (codes, not labels) and declared categories per column (value -> label)."""
    path = Path(path)
    if family == "csv":
        return pd.read_csv(path, low_memory=False), {}
    import pyreadstat

    reader = {
        "stata": pyreadstat.read_dta,
        "sas": pyreadstat.read_sas7bdat,
        "sas_xport": pyreadstat.read_xport,
        "spss": pyreadstat.read_por if path.suffix.lower() == ".por" else pyreadstat.read_sav,
    }[family]
    options = {"encoding": encoding} if encoding and encoding not in ("utf-8", "declared") else {}
    try:
        df, meta = reader(str(path), apply_value_formats=False, **options)
    except Exception:  # noqa: BLE001 — the inventory's encoding may not be a pyreadstat name
        df, meta = reader(str(path), apply_value_formats=False)
    return numeric_objects(df), dict(meta.variable_value_labels or {})


def numeric_objects(df: pd.DataFrame) -> pd.DataFrame:
    """Convert to numbers (in place) the `object` columns whose non-missing values are all numbers.

    pyreadstat (1.2.9) reads a Stata integer column (byte/int/long) holding missing values as `object` (Python ints
    and NaN): the value checks would take it for text and miss its sentinels and codes outside the categories.
    """
    for column in df.columns:
        values = df[column]
        if values.dtype != object:
            continue
        present = values.dropna()
        if present.size and pd.api.types.infer_dtype(present, skipna=True) in (
            "integer",
            "floating",
            "mixed-integer-float",
        ):
            df[column] = pd.to_numeric(values)
    return df


# --- values (E1) ---


def _sentinel_form(v: float) -> bool:
    if pd.isna(v) or v != int(v):
        return False
    n = int(v)
    if n >= 9:
        return set(str(n)) == {"9"} or (set(str(n)[:-1]) == {"9"} and str(n)[-1] == "8")
    return n == -1 or (n < 0 and set(str(-n)) == {"9"})  # -1, -9, -99, …, -999999999 (Survey Solutions)


def sentinels(s: pd.Series, categories: dict) -> list[tuple[float, int, float]]:
    """(value, occurrences, share) of sentinel-shaped extremes forming an isolated peak, outside the categories."""
    s = s.dropna()
    if s.empty or not pd.api.types.is_numeric_dtype(s) or pd.api.types.is_bool_dtype(s):
        return []
    if len(s) < SENTINEL_MIN:
        s_missing = int((s == SURVEY_SOLUTIONS_MISSING).sum())
        return [(float(SURVEY_SOLUTIONS_MISSING), s_missing, s_missing / len(s))] if s_missing else []
    found = []
    for extreme in dict.fromkeys((s.max(), s.min())):  # once if the column holds a single value
        if not _sentinel_form(extreme) or extreme in categories or float(extreme) in categories:
            continue
        n = int((s == extreme).sum())
        others = s[s != extreme]
        if extreme == SURVEY_SOLUTIONS_MISSING:
            found.append((float(extreme), n, n / len(s)))
            continue
        if n < SENTINEL_MIN or n / len(s) < SENTINEL_SHARE or others.empty:
            continue
        neighbour = others.max() if extreme == s.max() else others.min()
        isolated = abs(neighbour) <= abs(extreme) / 2 if extreme > 0 else neighbour >= 0
        if isolated or n >= SENTINEL_RATIO * int((others == neighbour).sum()):
            found.append((float(extreme), n, n / len(s)))
    return found


def value_checks(name: str, df: pd.DataFrame, categories: dict[str, dict]) -> list[dict]:
    out = []
    empty = [c for c in df.columns if df[c].isna().all()]
    if empty:
        out.append(finding("E1", "warning", "empty", name, " ".join(empty), f"{len(empty)} fully missing columns"))
    constant = [c for c in df.columns if c not in empty and df[c].nunique(dropna=False) == 1]
    if constant and len(df) > 1:
        out.append(finding("E1", "info", "constant", name, " ".join(constant), f"{len(constant)} constant columns"))
    for c in df.columns:
        s, cats = df[c], categories.get(c, {})
        if cats and pd.api.types.is_numeric_dtype(s):
            known = {float(k) for k in cats if isinstance(k, int | float)}
            filled = s.dropna()
            outside = filled[~filled.astype(float).isin(known)]
            distinct = sorted(outside.unique())
            values = ", ".join(f"{v:g}" for v in distinct[:8])
            if len(outside) > CATEGORICAL_MIN * len(filled):
                pass  # a quantity with a few labeled special codes
            elif any(v != int(v) for v in distinct):
                out.append(
                    finding(
                        "E1",
                        "warning",
                        "non_integer_category",
                        name,
                        c,
                        f"{len(outside)} non-integer values in a variable with categories",
                        values,
                    )
                )
            elif len(outside):
                out.append(
                    finding(
                        "E1",
                        "warning",
                        "outside_categories",
                        name,
                        c,
                        f"{len(outside)} values outside the {len(cats)} declared categories",
                        values,
                    )
                )
        for v, n, share in sentinels(s, cats):
            out.append(
                finding(
                    "E1",
                    "warning",
                    "sentinel",
                    name,
                    c,
                    f"{v:g} probable missing-value code",
                    f"{n} occurrences ({share:.1%}), isolated peak, no category documents it",
                )
            )
    return out


# --- keys and merges (E2) ---


def _normalize(name: str) -> str:
    return re.sub(r"[_\W]", "", name.lower())


def _unique_key(df: pd.DataFrame, columns) -> bool:
    return bool(df[list(columns)].notna().all(axis=None)) and not df.duplicated(list(columns)).any()


def _integer_or_text(s: pd.Series) -> bool:
    if pd.api.types.is_numeric_dtype(s):
        v = s.dropna()
        return len(v) > 0 and bool((v == v.round()).all())
    return pd.api.types.is_string_dtype(s) or pd.api.types.is_object_dtype(s)


def check_link(link: Link, tables: dict[str, pd.DataFrame]) -> list[dict]:
    name = f"{link.child} → {link.parent}"
    if link.child not in tables or link.parent not in tables:
        return [finding("E2", "warning", "link", name, "", "file of the link missing or not read")]
    child, parent = tables[link.child], tables[link.parent]
    cc, cp = [c for c, _ in link.key], [p for _, p in link.key]
    missing = [c for c in cc if c not in child.columns] + [c for c in cp if c not in parent.columns]
    if missing:
        return [finding("E2", "error", "link", name, " ".join(missing), "link columns missing")]
    out = []
    for c, p in link.key:
        tc, tp = child[c].dtype, parent[p].dtype
        if pd.api.types.is_numeric_dtype(tc) != pd.api.types.is_numeric_dtype(tp):
            out.append(finding("E2", "error", "link", name, f"{c} / {p}", "incompatible types", f"{tc} / {tp}"))
    if out:
        return out
    k_parent = pd.MultiIndex.from_frame(parent[cp].set_axis(cc, axis=1))
    k_child = pd.MultiIndex.from_frame(child[cc])
    null = child[cc].isna().any(axis=1).to_numpy()
    orphans = int((~k_child.isin(k_parent)).sum())
    childless = int((~k_parent.isin(k_child)).sum())
    detail = f"{orphans} rows of {link.child} without parent out of {len(child)}"
    if null.any():
        detail += f" (of which {int(null.sum())} with a missing key)"
    detail += f" ; {childless} rows of {link.parent} without child out of {len(parent)}"
    attach = "unique parent" if not parent.duplicated(cp).any() else "parent key NOT unique: the merge multiplies rows"
    severity = "error" if orphans or "NOT" in attach else ("warning" if childless else "info")
    rate = 1 - orphans / len(child) if len(child) else 1.0
    out.append(
        finding(
            "E2",
            severity,
            "link",
            name,
            " ".join(f"{c}={p}" if c != p else c for c, p in link.key),
            f"match {rate:.3%} ({attach})",
            detail,
        )
    )
    return out


def key_checks(
    tables: dict[str, pd.DataFrame], keys: dict[str, tuple[str, ...]] | None = None, links: tuple[Link, ...] = ()
) -> list[dict]:
    """Declared keys and links; candidates when nothing is declared."""
    out = []
    for name, key in (keys or {}).items():
        if name not in tables:
            out.append(finding("E2", "warning", "key", name, " ".join(key), "declared file missing or not read"))
            continue
        df = tables[name]
        missing = [c for c in key if c not in df.columns]
        if missing:
            out.append(finding("E2", "error", "key", name, " ".join(missing), "key columns missing from the file"))
            continue
        null = int(df[list(key)].isna().any(axis=1).sum())
        dup = int(df.duplicated(list(key), keep=False).sum())
        if null or dup:
            out.append(
                finding(
                    "E2",
                    "error",
                    "key",
                    name,
                    " ".join(key),
                    "key not unique or missing",
                    f"{dup} duplicated rows, {null} rows with a missing key out of {len(df)}",
                )
            )
        else:
            out.append(finding("E2", "info", "key", name, " ".join(key), f"unique key over {len(df)} rows"))
    for link in links:
        out += check_link(link, tables)
    if not keys and not links:
        out += candidates(tables)
    return out


def candidates(tables: dict[str, pd.DataFrame]) -> list[dict]:
    """Candidate keys and links, to be confirmed. A key: integer or text columns whose name appears (up to `_` and
    case) in another file, unique and never missing — one column if possible, else the 2- or 3-column combination
    shared by the most files (`CANDIDATES_MAX` combinations at most). The same key unique in several files (the
    household-level sections of a questionnaire): the parent is the file with the most rows, then columns. Every
    other file is attached to one parent only, that of the longest key it carries; a link below
    `CANDIDATE_LINK_MIN` % is discarded."""
    names = {f: {_normalize(c): c for c in df.columns} for f, df in tables.items()}
    by_key: dict[tuple[str, ...], list[tuple[str, tuple[str, ...]]]] = collections.defaultdict(list)
    for f, df in tables.items():
        shared = [
            c
            for c in df.columns
            if any(_normalize(c) in names[g] for g in tables if g != f) and _integer_or_text(df[c])
        ]
        for k in (1, 2, 3):
            combos = list(itertools.islice(itertools.combinations(shared, k), CANDIDATES_MAX))
            unique = [key for key in combos if _unique_key(df, key)]
            if unique:

                def reach(key, f=f):
                    return sum(all(_normalize(c) in names[g] for c in key) for g in tables if g != f)

                for key in unique if k == 1 else [max(unique, key=reach)]:
                    by_key[tuple(sorted(_normalize(c) for c in key))].append((f, key))
                break
    parents, out = {}, []
    for norm, holders in by_key.items():
        f, key = max(holders, key=lambda x: (len(tables[x[0]]), len(tables[x[0]].columns), x[0]))
        parents[norm] = (f, key)
        others = sorted(g for g, _ in holders if g != f)
        detail = (
            f"also unique in {len(others)} other files ({', '.join(others[:5])}{'…' if len(others) > 5 else ''})"
            if others
            else "unique in this file only"
        )
        out.append(
            finding("E2", "info", "candidate_key", f, " ".join(key), "candidate key (unique, never missing)", detail)
        )
    for g in tables:
        reachable = [(norm, pk) for norm, pk in parents.items() if pk[0] != g and all(n in names[g] for n in norm)]
        if not reachable:
            continue
        norm, (f, key) = max(reachable, key=lambda x: (len(x[0]), len(tables[x[1][0]].columns)))
        link = Link(g, f, tuple((names[g][_normalize(c)], c) for c in key))
        for x in check_link(link, tables):
            rate = re.search(r"match ([\d.]+)%", x["finding"])
            if rate and float(rate.group(1)) < CANDIDATE_LINK_MIN:
                x = dict(x, severity="info", finding=f"discarded link ({x['finding']})")
            out.append(dict(x, check="candidate_link"))
    return out


# --- a whole inventory ---


def check_files(
    folder: Path, files, keys=None, links: tuple[Link, ...] = (), max_bytes: int | None = None
) -> tuple[list[dict], dict[str, pd.DataFrame], list[str]]:
    """Value and key checks over the inventoried files (:func:`core.inventory`) that are readable and not inside
    an archive. Returns (findings, tables read, skipped files with the reason)."""
    tables, skipped, out = {}, [], []
    for f in files:
        if f.error or f.family not in READERS:
            continue
        if "!/" in f.path:
            skipped.append(f"{f.name} (inside an archive)")
            continue
        path = Path(folder) / f.path
        if max_bytes is not None and path.stat().st_size > max_bytes:
            skipped.append(f"{f.name} ({path.stat().st_size / 1024**2:.0f} MB > {max_bytes / 1024**2:.0f} MB)")
            continue
        df, categories = read_values(path, f.family, f.encoding)
        tables[f.name] = df
        out += value_checks(f.name, df, categories)
    out += key_checks(tables, keys, links)
    out += [finding("E1", "info", "skipped", s.split(" ")[0], "", "values not read", s) for s in skipped]
    return out, tables, skipped
