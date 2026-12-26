"""Typed schema of the tables an injector reads and returns.

A :class:`ColumnSpec` says, for one column, its unit, its kind (``integer``, ``number``, ``text``, ``date``), whether
missing values are allowed and its bounds. A schema is a ``dict`` column name -> :class:`ColumnSpec`.
:func:`check_frame` lists the breaches of a table to its schema (empty list: the table conforms). Port of
``contrat.py`` of ceq-tunisie (``Colonne``, ``verifier``), with English names.

A schema lists the columns a consumer READS: a column read by the model must be declared, so that a missing column is
an error and not a silent default value.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

KINDS = ("integer", "number", "text", "date")


@dataclass(frozen=True)
class ColumnSpec:
    """Expected shape of one column."""

    unit: str
    """Free vocabulary of the injector (``currency_per_year``, ``identifier``, ``weight``, ``code``…)."""
    kind: str = "number"
    """``integer`` | ``number`` | ``text`` | ``date``. An integer column satisfies ``number``."""
    missing: bool = False
    """Are missing values allowed?"""
    min: float | None = None
    max: float | None = None
    label: str = ""

    def __post_init__(self):
        if self.kind not in KINDS:
            raise ValueError(f"unknown kind {self.kind!r} (expected: {KINDS})")
        if self.min is not None and self.max is not None and self.min > self.max:
            raise ValueError(f"min {self.min} above max {self.max}")


Schema = dict[str, ColumnSpec]


def kind_of(series: pd.Series) -> str:
    """Kind of a pandas column, in the vocabulary of :data:`KINDS` (``"bool"`` and other dtypes are returned as is)."""
    dtype = series.dtype
    if isinstance(dtype, pd.CategoricalDtype) or dtype.kind == "O" or str(dtype) == "string":
        return "text"
    if dtype.kind == "M":
        return "date"
    if dtype.kind in "iu":
        return "integer"
    if dtype.kind == "f":
        return "number"
    return str(dtype)


def check_frame(frame: pd.DataFrame, schema: Schema, name: str) -> list[str]:
    """Breaches of ``frame`` to ``schema`` (empty list: conforms). Extra columns are allowed."""
    problems = []
    for column, spec in schema.items():
        if column not in frame.columns:
            problems.append(f"{name}: required column missing: {column}")
            continue
        series = frame[column]
        kind = kind_of(series)
        if not (kind == spec.kind or (spec.kind == "number" and kind == "integer")):
            problems.append(f"{name}.{column}: dtype {series.dtype} ({kind}), expected {spec.kind}")
        n_missing = int(series.isna().sum())
        if n_missing and not spec.missing:
            problems.append(f"{name}.{column}: {n_missing} missing values, none allowed")
        if kind in ("integer", "number") and n_missing < len(series):
            low, high = float(series.min()), float(series.max())
            if spec.min is not None and low < spec.min:
                problems.append(f"{name}.{column}: minimum {low} below the bound {spec.min} (unit {spec.unit})")
            if spec.max is not None and high > spec.max:
                problems.append(f"{name}.{column}: maximum {high} above the bound {spec.max} (unit {spec.unit})")
    return problems


def observed_schema(frame: pd.DataFrame, schema: Schema) -> dict:
    """Observed shape of the schema columns (dtype, missing count), for the record of an injection."""
    return {
        column: {"unit": spec.unit, "dtype": str(frame[column].dtype), "missing": int(frame[column].isna().sum())}
        for column, spec in schema.items()
        if column in frame.columns
    }


def require_columns(frame: pd.DataFrame, columns, where: str) -> None:
    """To call before any computation that reads columns: ``KeyError`` if one is missing (no default value)."""
    absent = [c for c in columns if c not in frame.columns]
    if absent:
        raise KeyError(f"{where}: required columns missing {absent}, no default value")


# Common part of every expenditure table (``expenditures``): household × item, in the nomenclature of the survey.
HOUSEHOLD_ID = ColumnSpec("identifier", "number", label="household identifier, as in the entity table")
EXPENDITURES: Schema = {
    "household_id": HOUSEHOLD_ID,
    "item": ColumnSpec("code", "text", label="item code in the ORIGINAL nomenclature of the survey"),
    "amount": ColumnSpec(
        "currency_per_year", "number", min=0, label="annualised amount, in the currency of the survey"
    ),
}
"""Minimal schema of ``expenditures``. Optional columns (``quantity``, ``quantity_unit``, ``acquisition``) are
declared by the injector when the survey has them. An injector whose survey records negative amounts (refunds)
overrides ``amount`` in its own schema and says why in its record."""
