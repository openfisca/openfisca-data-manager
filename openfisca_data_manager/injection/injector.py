"""Base class of an injector: one (country, survey, year) triple, from the files of the producer to the model inputs.

An injector reads the files of a survey AS DISTRIBUTED by its producer (read only, under a root folder given by the
caller) and returns, without any pivot format, the inputs of the model of ONE country:

1. one table per entity of the country model (names of the entities and variables of ``openfisca-<country>``), with
   identifiers, roles and the ORIGINAL weights (calibration is not the business of the injector);
2. ``expenditures``: household × item in the ORIGINAL nomenclature of the survey (:data:`~.schema.EXPENDITURES`);
3. the status of each income variable: ``observed`` (source column), ``derived`` (formula) or ``to_rebuild``
   (the survey does not have it; rebuilding it belongs to the study, downstream of the injector);
4. a record: SHA-256 of the inputs, version, observed schema, quirks of the survey.

The mechanics live here; the code of each survey lives in the study repository (or a ``openfisca-<country>-data``
package), in a subpackage that declares its injector through the entry point group :data:`ENTRY_POINT_GROUP`, under the
name ``"<country>:<survey>:<year>"``. This package carries NO survey code.

A subclass sets the class attributes, :meth:`Injector.input_files`, :meth:`Injector.output_schemas` and
:meth:`Injector.read`. :meth:`Injector.run` checks the inputs, reads, checks the contract and fills the record.
"""

from __future__ import annotations

import hashlib
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from importlib.metadata import entry_points
from pathlib import Path

import pandas as pd

from openfisca_data_manager.injection.schema import EXPENDITURES, Schema, check_frame, observed_schema

ENTRY_POINT_GROUP = "openfisca_data_manager.injectors"
INCOME_STATUSES = {
    "observed": "copy of a survey column (source: the column)",
    "derived": "deterministic computation from survey columns (source: the formula)",
    "to_rebuild": "absent from the survey: rebuilt by the study, downstream of the injector",
}


class ContractError(ValueError):
    """The output of an injector breaches its contract."""


class MissingInputError(FileNotFoundError):
    """An input file of the injector is absent: no silent fallback."""


@dataclass(frozen=True)
class Income:
    """Status of one income variable of the model in this survey."""

    variable: str
    status: str
    source: str = ""
    """Source column (``observed``), formula (``derived``), or empty (``to_rebuild``)."""
    note: str = ""

    def __post_init__(self):
        if self.status not in INCOME_STATUSES:
            raise ValueError(f"{self.variable}: unknown status {self.status!r} (expected: {sorted(INCOME_STATUSES)})")
        if self.status in ("observed", "derived") and not self.source:
            raise ValueError(f"{self.variable}: a {self.status} income cites its source")
        if self.status == "to_rebuild" and self.source:
            raise ValueError(f"{self.variable}: an income to rebuild has no source in the survey")


@dataclass
class Injection:
    """What :meth:`Injector.read` returns, completed by :meth:`Injector.run` (``record``)."""

    entities: dict[str, pd.DataFrame]
    expenditures: pd.DataFrame
    incomes: list[Income] = field(default_factory=list)
    quirks: list[str] = field(default_factory=list)
    """Oddities of the survey met while reading (implausible ages, duplicate identifiers kept…), one line each."""
    record: dict = field(default_factory=dict)

    def tables(self) -> dict[str, pd.DataFrame]:
        return {**self.entities, "expenditures": self.expenditures}


def sha256(path: Path, chunk: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as f:
        for block in iter(lambda: f.read(chunk), b""):
            digest.update(block)
    return digest.hexdigest()


class Injector(ABC):
    """One (country, survey, year) triple. Subclasses set the attributes and the three abstract methods."""

    country: str = ""
    survey: str = ""
    year: int | None = None
    model: str = ""
    """Distribution name of the country model whose entities and variables the output uses (``openfisca-morocco``)."""
    version: str = "0"
    """Version of the injector, bumped when its output changes."""

    def __init__(self, root: Path | str):
        self.root = Path(root)
        """Folder of the files of the producer (``~/data/<country>/<producer>/<survey>-<year>``), read only."""

    @property
    def key(self) -> str:
        return f"{self.country}:{self.survey}:{self.year}"

    @abstractmethod
    def input_files(self) -> dict[str, str]:
        """Logical name -> path relative to :attr:`root` of each file read."""

    @abstractmethod
    def output_schemas(self) -> dict[str, Schema]:
        """Entity name (and ``"expenditures"``) -> schema of the columns returned. Every entity returned is declared.

        The ``expenditures`` schema extends :data:`~.schema.EXPENDITURES`, which is checked in any case."""

    @abstractmethod
    def read(self) -> Injection:
        """Read the input files and return the model inputs. Called by :meth:`run` once the inputs are present."""

    def input_schemas(self) -> dict[str, Schema]:
        """Logical name -> schema of the columns READ in each input file (used to build a synthetic sample)."""
        return {}

    def missing(self) -> list[str]:
        """Logical names of the input files absent under :attr:`root`."""
        return [name for name, rel in self.input_files().items() if not (self.root / rel).is_file()]

    def check(self, injection: Injection) -> list[str]:
        """Breaches of an injection to the contract (empty list: conforms)."""
        schemas = self.output_schemas()
        problems = []
        undeclared = sorted(set(injection.entities) - set(schemas))
        problems += [f"entity {name}: returned but not declared in output_schemas()" for name in undeclared]
        for name, schema in schemas.items():
            if name == "expenditures":
                continue
            if name not in injection.entities:
                problems.append(f"entity {name}: declared but not returned")
                continue
            problems += check_frame(injection.entities[name], schema, name)
        problems += check_frame(
            injection.expenditures, {**EXPENDITURES, **schemas.get("expenditures", {})}, "expenditures"
        )
        households = self._household_ids(injection)
        if households is not None and "household_id" in injection.expenditures.columns:
            orphans = set(injection.expenditures["household_id"].dropna()) - households
            if orphans:
                problems.append(f"expenditures: {len(orphans)} household_id absent from the household entity")
        return problems

    def household_entity(self) -> str | None:
        """Name of the entity whose ``household_id`` the expenditures refer to (``None``: not checked)."""
        return None

    def _household_ids(self, injection: Injection):
        name = self.household_entity()
        if name is None or name not in injection.entities:
            return None
        frame = injection.entities[name]
        return set(frame["household_id"].dropna()) if "household_id" in frame.columns else None

    def run(self) -> Injection:
        """Check the inputs, read, check the contract, fill the record. Raises on any breach."""
        absent = self.missing()
        if absent:
            raise MissingInputError(f"{self.key}: input files absent under {self.root}: {absent}")
        injection = self.read()
        problems = self.check(injection)
        if problems:
            raise ContractError(f"{self.key}: {len(problems)} breach(es) of the contract:\n" + "\n".join(problems))
        schemas = self.output_schemas()
        injection.record = {
            "injector": self.key,
            "class": f"{type(self).__module__}.{type(self).__qualname__}",
            "version": self.version,
            "model": self.model,
            "inputs": {
                name: {"path": rel, "sha256": sha256(self.root / rel)} for name, rel in self.input_files().items()
            },
            "tables": {
                name: {"rows": len(frame), "schema": observed_schema(frame, schemas.get(name, {}))}
                for name, frame in injection.tables().items()
            },
            "incomes": [vars(i) for i in injection.incomes],
            "quirks": list(injection.quirks),
        }
        return injection


def available_injectors() -> dict[str, object]:
    """Key ``"<country>:<survey>:<year>"`` -> entry point, for every installed injector."""
    return {ep.name: ep for ep in entry_points(group=ENTRY_POINT_GROUP)}


def load_injector(key: str) -> type[Injector]:
    """Class of the injector declared under ``key`` (``KeyError`` if none is installed)."""
    found = available_injectors()
    if key not in found:
        raise KeyError(f"no injector {key!r} installed (available: {sorted(found)})")
    cls = found[key].load()
    if not (isinstance(cls, type) and issubclass(cls, Injector)):
        raise TypeError(f"{key}: entry point does not designate an Injector subclass")
    return cls
