"""Repair C1 mojibake in a DataFrame (text and categorical columns) — pandas wrapper around
:mod:`openfisca_data_manager.processing.encodage_c1`, which holds the decision rule (several codepages tried and
compared, scored on plausibility; a single page per file; "indécidable" when no page clearly dominates).
"""

from __future__ import annotations

import csv
import logging
from pathlib import Path

import pandas as pd

from openfisca_data_manager.processing.encodage_c1 import CANDIDATES, INDECIDABLE, a_c1, decider

log = logging.getLogger(__name__)

REPORT_SUFFIX = ".encodage_c1.csv"
REPORT_COLUMNS = (
    ["table", "colonne", "brut"]
    + [f"{k}_{p}" for p in CANDIDATES for k in ("decodage", "note")]
    + ["retenu", "proche", "motif_fichier"]
)


def _text_values(data_frame: pd.DataFrame) -> dict:
    valeurs = {}
    for col in data_frame.columns:
        s = data_frame[col]
        if isinstance(s.dtype, pd.CategoricalDtype):
            valeurs[col] = [c for c in s.cat.categories if isinstance(c, str)]
        elif s.dtype == object:
            valeurs[col] = [v for v in s.dropna().unique().tolist() if isinstance(v, str)]
    return valeurs


def _apply(data_frame: pd.DataFrame, col, mapping: dict[str, str]) -> None:
    s = data_frame[col]
    if isinstance(s.dtype, pd.CategoricalDtype):
        new = [mapping.get(c, c) for c in s.cat.categories]
        if len(set(new)) == len(new):
            data_frame[col] = s.cat.rename_categories(new)
            return
        # a repaired category equals an existing one: merge them
        data_frame[col] = s.astype(object).map(lambda v: mapping.get(v, v)).astype("category")
    else:
        data_frame[col] = s.map(lambda v: mapping.get(v, v) if isinstance(v, str) else v)


def repair_c1_mojibake(
    data_frame: pd.DataFrame, *, context: str = "", report_path: str | Path | None = None
) -> pd.DataFrame:
    """Repair C1 mojibake in place following :func:`encodage_c1.decider`; nothing happens without C1.

    One ``log.warning`` per file: page retained (or "indécidable" and why), columns/values repaired, values left
    raw, one before/after example. When ``report_path`` is given and C1 values exist, the per-value report
    (raw value, decoding and score per codepage, retained page, close clean words) is written there as CSV;
    an existing report is removed when the file has no C1 any more (stale reports are not left behind).
    """
    prefix = f"{context}: " if context else ""
    valeurs = _text_values(data_frame)
    if not any(a_c1(v) for vals in valeurs.values() for v in vals):
        if report_path is not None and Path(report_path).exists():
            Path(report_path).unlink()
        return data_frame
    decision = decider(valeurs, table=context)
    par_colonne: dict = {}
    for (col, brut), repare in decision.remplacements.items():
        par_colonne.setdefault(col, {})[brut] = repare
    for col, mapping in par_colonne.items():
        _apply(data_frame, col, mapping)
    laissees = [x for x in decision.lignes if x["retenu"].startswith(INDECIDABLE)]
    exemple = next(((b, r) for (_, b), r in decision.remplacements.items()), None)
    if report_path is not None:
        Path(report_path).parent.mkdir(parents=True, exist_ok=True)
        with Path(report_path).open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=REPORT_COLUMNS)
            w.writeheader()
            w.writerows(decision.lignes)
    if decision.page == INDECIDABLE:
        log.warning(
            "%spage de code indécidable (%s) : %d valeur(s) à caractères C1 laissées telles quelles%s",
            prefix,
            decision.motif,
            len(laissees),
            f" ; rapport : {report_path}" if report_path else "",
        )
    else:
        log.warning(
            "%scaractères de contrôle C1 réparés avec la page de code %s (%s) : %d colonne(s), %d valeur(s) "
            "distincte(s) ; %d laissée(s) indécidable(s)%s (exemple : %r -> %r)",
            prefix,
            decision.page,
            decision.motif,
            len(par_colonne),
            len(decision.remplacements),
            len(laissees),
            f" ; rapport : {report_path}" if report_path else "",
            exemple[0] if exemple else "",
            exemple[1] if exemple else "",
        )
    return data_frame
