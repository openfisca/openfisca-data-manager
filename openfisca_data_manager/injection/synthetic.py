"""Synthetic sample of the input files of an injector, for tests without data (CI).

The sample has the file names and the column names of the survey, a few rows, and values that respect the declared
kinds and bounds. It is built from :meth:`Injector.input_schemas`, which may itself come from the published dictionary
(:func:`schema_from_variables`). It carries no information from the survey: values are drawn from a seeded generator.

Identifier columns (unit ``"identifier"``) are numbered ``1..k`` and cycled, so that two files sharing an identifier
column join: give ``k`` per column in ``distinct`` (default: as many as rows).
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from openfisca_data_manager.injection.schema import ColumnSpec, Schema

WRITERS = (".csv", ".parquet", ".sav", ".dta")


def _number(spec: ColumnSpec, rng, n: int, integer: bool) -> np.ndarray:
    low = spec.min if spec.min is not None else 0.0
    high = spec.max if spec.max is not None else low + 1000.0
    if integer:
        return rng.integers(int(np.ceil(low)), int(np.floor(high)) + 1, size=n)
    return np.round(rng.uniform(low, high, size=n), 2)


def synthetic_frame(
    schema: Schema, rows: int = 10, seed: int = 0, distinct: dict[str, int] | None = None
) -> pd.DataFrame:
    """A table of ``rows`` rows that conforms to ``schema`` (no missing values, even where they are allowed)."""
    rng = np.random.default_rng(seed)
    distinct = distinct or {}
    data = {}
    for column, spec in schema.items():
        if spec.unit == "identifier":
            k = distinct.get(column, rows)
            first = int(spec.min) if spec.min is not None else 1
            values = first + (np.arange(rows) % k)
            data[column] = values.astype(float) if spec.kind == "number" else values
        elif spec.kind == "integer":
            data[column] = _number(spec, rng, rows, integer=True)
        elif spec.kind == "number":
            data[column] = _number(spec, rng, rows, integer=False)
        elif spec.kind == "text":
            data[column] = [f"{column}_{i % 3}" for i in range(rows)]
        else:  # date
            data[column] = pd.Timestamp("2000-01-01") + pd.to_timedelta(rng.integers(0, 3650, size=rows), unit="D")
    return pd.DataFrame(data)


def write_frame(frame: pd.DataFrame, path: Path) -> None:
    """Write ``frame`` in the format given by the extension of ``path`` (:data:`WRITERS`)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    suffix = path.suffix.lower()
    if suffix == ".csv":
        frame.to_csv(path, index=False)
    elif suffix == ".parquet":
        frame.to_parquet(path, index=False)
    elif suffix in (".sav", ".dta"):
        try:
            import pyreadstat
        except ImportError as error:  # pragma: no cover - depends on the extra installed
            raise ImportError(
                f"{path.name}: writing {suffix} needs pyreadstat (extra 'sas' or 'microdata')"
            ) from error
        (pyreadstat.write_sav if suffix == ".sav" else pyreadstat.write_dta)(frame, str(path))
    else:
        raise ValueError(f"{path.name}: no writer for {suffix!r} (expected one of {WRITERS})")


def write_synthetic_sample(
    injector,
    root: Path | str | None = None,
    rows: int | dict[str, int] = 10,
    seed: int = 0,
    distinct: dict[str, int] | None = None,
) -> Path:
    """Write a synthetic sample of every input file of ``injector`` under ``root`` (default: ``injector.root``).

    ``rows`` is a number of rows, or logical file name -> number of rows. Every input file must have a schema in
    :meth:`Injector.input_schemas`. Returns the root. Never call it on a folder of real data: it refuses to overwrite.
    """
    root = Path(root) if root is not None else injector.root
    schemas = injector.input_schemas()
    files = injector.input_files()
    without = sorted(set(files) - set(schemas))
    if without:
        raise ValueError(f"{injector.key}: input files without schema in input_schemas(): {without}")
    for i, (name, rel) in enumerate(files.items()):
        path = root / rel
        if path.exists():
            raise FileExistsError(f"{path}: exists; a synthetic sample is never written over a file")
        n = rows.get(name, 10) if isinstance(rows, dict) else rows
        write_frame(synthetic_frame(schemas[name], n, seed + i, distinct), path)
    return root


def schema_from_variables(
    variables, units: dict[str, str] | None = None, kinds: dict[str, str] | None = None
) -> Schema:
    """Schema of an input file from the variables of a published dictionary (:class:`~.microdata.core.Variable`).

    A variable with numeric categories becomes an ``integer`` code bounded by its categories; any other one a
    ``number`` with missing values allowed. ``units`` and ``kinds`` override, by variable name.
    """
    units = units or {}
    kinds = kinds or {}
    schema = {}
    for v in variables:
        codes = []
        for value in getattr(v, "categories", {}) or {}:
            try:
                codes.append(float(value))
            except (TypeError, ValueError):
                codes = []
                break
        if codes:
            spec = ColumnSpec(
                units.get(v.name, "code"), kinds.get(v.name, "integer"), True, min(codes), max(codes), v.label
            )
        else:
            spec = ColumnSpec(units.get(v.name, ""), kinds.get(v.name, "number"), True, label=v.label)
        schema[v.name] = spec
    return schema
