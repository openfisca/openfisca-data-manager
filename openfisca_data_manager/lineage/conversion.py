"""An existing conversion declared as such (recovery mode R1): the preparation is a black box whose outputs serve as
the oracle of a port.

The conversion is never run by this module: ``command`` documents how to run it. Its outputs become a lineage
segment whose columns have no traced inputs (note ``not traced (R1)``); :func:`~openfisca_data_manager.lineage.stata.
trace_do_files` refines it (R2), and :meth:`~openfisca_data_manager.lineage.columns.Lineage.compare` compares a port
with these outputs.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from openfisca_data_manager.lineage.columns import Column, Lineage

__all__ = ["Conversion"]

NOTE = "not traced (R1)"


@dataclass(frozen=True)
class Conversion:
    name: str
    """Short name, used as the ``step`` of the produced columns (``"wb_stata"``)."""
    command: tuple[str, ...] = ()
    """How to run it (``("stata", "-b", "do", "00_Master.do")``); documentation only."""
    sources: dict[str, str] = field(default_factory=dict)
    """Reference prefix → input file (``"ENBCV.Individuals"`` → path)."""
    outputs: dict[str, str] = field(default_factory=dict)
    """Logical file → produced file (``"persons"`` → path)."""

    def output_columns(self) -> dict[str, list[str]]:
        """Column names of each output, read from the file headers (Stata, Parquet or CSV)."""
        return {logical: _columns(Path(path)) for logical, path in self.outputs.items()}

    def lineage(self, columns_by_output: dict[str, list[str]] | None = None) -> Lineage:
        """The outputs as a lineage segment without traced inputs (status ``unverified``)."""
        columns_by_output = self.output_columns() if columns_by_output is None else columns_by_output
        return Lineage(
            [
                Column(file=logical, name=name, step=self.name, status="unverified", note=NOTE)
                for logical, names in columns_by_output.items()
                for name in names
            ],
            sources=tuple(self.sources),
        )


def _columns(path: Path) -> list[str]:
    import pandas as pd

    suffix = path.suffix.lower()
    if suffix == ".dta":
        with pd.read_stata(path, iterator=True) as reader:
            return list(reader.variable_labels())
    if suffix == ".parquet":
        import pyarrow.parquet as pq

        return list(pq.read_schema(path).names)
    if suffix == ".csv":
        return list(pd.read_csv(path, nrows=0).columns)
    raise ValueError(f"{path}: unknown output format (expected .dta, .parquet or .csv)")
