"""Shared helper to lowercase column names while resolving case-only collisions.

Some source files (observed on EHCVM Mali 2018, table `s07b_me_mli2018`) contain two columns
whose names differ only by case (e.g. `s07bq03a` and `s07Bq03a`). Lowercasing column names
(done both in `processing.cleaning.clean_data_frame` and `processing.harmonization
.harmonize_data_frame_columns`) then creates duplicate labels, which breaks any code that
selects a single column by name (e.g. `io.writers.write_table_to_parquet` does
`data_frame[col].dtype`, which raises `AttributeError` when `data_frame[col]` is itself a
DataFrame because the label is duplicated).
"""

from __future__ import annotations

import logging

import pandas as pd

log = logging.getLogger(__name__)


def _diagnose(first: pd.Series, other: pd.Series) -> tuple[bool, str]:
    """Compare two columns of equal length. Return (identical, human-readable diagnostic)."""
    identical = first.equals(other)
    both_filled = first.notna() & other.notna()
    equal_on_common = (first[both_filled] == other[both_filled]).sum() if both_filled.any() else 0
    diagnostic = (
        f"lignes {len(first)} ; remplis {int(first.notna().sum())}/{int(other.notna().sum())} ; "
        f"les deux remplies {int(both_filled.sum())} ; égales sur les deux {int(equal_on_common)}"
    )
    return identical, diagnostic


def lowercase_columns_resolving_case_collisions(data_frame: pd.DataFrame, *, context: str = "") -> None:
    """Lowercase ``data_frame`` columns in place, resolving case-only collisions.

    - If two (or more) original columns only differ by case and their values (including
      missing values) are strictly identical, only the first one (file order) is kept,
      under the lowercase name; the duplicate is dropped.
    - Otherwise all columns are kept: the first occurrence (file order) gets the lowercase
      name, the following ones get a deterministic, collision-free name
      ``"<lowercase_name>__<n>"`` with n = 2, 3, ... in file order.
    - In both cases a `log.warning` reports the file/table (``context``), the original
      names, the retained name(s) and the diagnostic (identical, or filled/equal counts).

    This must run while column labels are still unique (before any lowercasing), so that
    columns can be selected and dropped unambiguously by their original label.
    """
    prefix = f"{context}: " if context else ""
    groups: dict[str, list[str]] = {}
    for original in data_frame.columns:
        groups.setdefault(str(original).lower(), []).append(original)

    if not any(len(members) > 1 for members in groups.values()):
        data_frame.columns = data_frame.columns.str.lower()
        return

    rename_map: dict[str, str] = {}
    columns_to_drop: list[str] = []
    for lower_name, members in groups.items():
        if len(members) == 1:
            rename_map[members[0]] = lower_name
            continue
        first_original = members[0]
        rename_map[first_original] = lower_name
        first_series = data_frame[first_original]
        for rank, original in enumerate(members[1:], start=2):
            other_series = data_frame[original]
            identical, diagnostic = _diagnose(first_series, other_series)
            if identical:
                columns_to_drop.append(original)
                log.warning(
                    "%scolonnes '%s' et '%s' ne diffèrent que par la casse et sont identiques : "
                    "conservation de '%s' seule, '%s' supprimée (%s)",
                    prefix,
                    first_original,
                    original,
                    lower_name,
                    original,
                    diagnostic,
                )
            else:
                retained_name = f"{lower_name}__{rank}"
                rename_map[original] = retained_name
                log.warning(
                    "%scolonnes '%s' et '%s' ne diffèrent que par la casse mais ont des valeurs "
                    "différentes : '%s' -> '%s', '%s' -> '%s' (%s)",
                    prefix,
                    first_original,
                    original,
                    first_original,
                    lower_name,
                    original,
                    retained_name,
                    diagnostic,
                )

    if columns_to_drop:
        data_frame.drop(columns=columns_to_drop, inplace=True)
    data_frame.rename(columns=rename_map, inplace=True)
