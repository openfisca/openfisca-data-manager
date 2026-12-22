"""Column lineage of the data prepared for a microsimulation model.

A preparation reads external data (survey, administrative file…), transforms it and produces tables whose columns feed
variables of a model. Each produced column is declared once (:class:`Column`):

- where it comes from: the ``step`` of the code that computes it and the ``inputs`` it reads (references, see
  :mod:`openfisca_data_manager.lineage.graph`);
- where it goes: the model variables it feeds (``targets``, ``"model:variable"``, empty if no model reads it);
- what it is in the chain of the base year (``phase``) and how it is obtained (``nature``), from vocabularies declared
  by the lineage;
- its verification ``status`` against a reference output (oracle);
- optionally, the trace of a starting script that the preparation ports (``reference`` = ``script:line``, with the
  text ``reason`` expected at that line, so that the trace cannot drift silently).

Port of ``socle.lignage`` (socle-socio-fiscal), column part, with ``phase``, ``nature``, ``options`` and
``overrides`` added. The file format is versioned (:data:`FORMAT`, :data:`VERSION`); :func:`read_lineage` also reads
version 1, the JSON written by ``socle.lignage`` (French keys), so that sealed datasets stay readable.

Standard library only (pandas is imported by :meth:`Lineage.compare` when called).
"""

from __future__ import annotations

import gzip
import importlib
import inspect
import json
import re
from dataclasses import dataclass, field, fields
from pathlib import Path

from openfisca_data_manager.lineage.variables import VariableGraph, is_variable

FORMAT = "openfisca-lineage"
VERSION = 2

STATUSES = {
    "verified": "strictly equal to the oracle",
    "rounded": "equal to the oracle up to rounding noise",
    "conditional": "equal to the oracle conditionally on values taken from the oracle",
    "unverified": "no comparison possible",
}

PHASES = {
    "structure": "identifiers and roles of the entities (not a variable)",
    "observed": "copy or recode of what the survey observes",
    "imputed": "what the survey does not observe: imputation, assumption, calibration",
    "net_to_gross": "inputs of the net to gross step",
    "computed": "switch read by the model formulas",
    "ageing": "specific to ageing: neutral in the base year",
}
"""Default vocabulary of ``phase``, in the order of the chain of the base year. A lineage may declare its own."""

NATURES = {
    "structure": "structure of the scenario",
    "observed": "copy of a survey column",
    "derived": "deterministic computation from observed columns and parameters",
    "imputed": "attribution of what the survey does not observe",
    "constant": "same value for all, set by decision",
    "calibrated": "adjusted to match an external reference",
    "switch": "value of an option, copied on each row",
}
"""Default vocabulary of ``nature``. A lineage may declare its own."""

NATURES_WITH_NOTE = {"constant", "imputed", "calibrated", "constante", "imputee", "calee"}
"""Natures that must say why in their ``note`` (default and ceq-tunisie vocabularies)."""

MARKDOWN_LABELS = {
    "statuses": "Statuses",
    "colon": ": ",
    "header": ("column", "status", "inputs", "step", "targets", "starting script", "detail"),
    "relative_tolerance": "relative tolerance",
    "absolute_tolerance": "absolute tolerance",
    "not_read": "(not read)",
}
"""Labels of :meth:`Lineage.to_markdown` (English)."""

MARKDOWN_LABELS_FR = {
    "statuses": "Statuts",
    "colon": " : ",
    "header": ("colonne", "statut", "entrées", "étape", "cibles", "script de départ", "précision"),
    "relative_tolerance": "tolérance relative",
    "absolute_tolerance": "tolérance absolue",
    "not_read": "(non lue)",
}
"""Labels of :meth:`Lineage.to_markdown` in French (the ``LIGNAGE.md`` of the ported survey preparations)."""

# Version 1 (socle.lignage) → version 2
_STATUS_V1 = {
    "verifiee": "verified",
    "arrondi": "rounded",
    "conditionnelle": "conditional",
    "non_verifiee": "unverified",
}
_KEYS_V1 = {
    "fichier": "file",
    "nom": "name",
    "etape": "step",
    "statut": "status",
    "reference": "reference",
    "motif": "reason",
    "entrees": "inputs",
    "cibles": "targets",
    "tolerance": "tolerance",
    "condition": "condition",
    "note": "note",
    "tolerance_absolue": "absolute_tolerance",
}
_HEADER_V1 = re.compile(r"^\[(?P<header>[^\]]*)\]\s*")


@dataclass(frozen=True)
class Column:
    """A column of a produced table (``file``), or of a table built in memory before the model."""

    file: str
    name: str
    step: str
    status: str
    inputs: tuple[str, ...] = ()
    targets: tuple[str, ...] = ()
    phase: str = ""
    nature: str = ""
    options: tuple[str, ...] = ()
    overrides: bool = False
    reference: str = ""
    reason: str = ""
    tolerance: float | None = None
    absolute_tolerance: bool = False
    condition: str = ""
    note: str = ""

    def __post_init__(self):
        for name in ("inputs", "targets", "options"):
            value = getattr(self, name)
            if not isinstance(value, tuple):
                object.__setattr__(self, name, tuple(value))
        if self.status not in STATUSES:
            raise ValueError(f"{self.name}: unknown status {self.status!r} (expected: {sorted(STATUSES)})")
        if self.status == "rounded" and not self.tolerance:
            raise ValueError(f"{self.name}: status 'rounded' without tolerance")
        if self.absolute_tolerance and not self.tolerance:
            raise ValueError(f"{self.name}: absolute_tolerance without tolerance")
        if self.status == "conditional" and not self.condition:
            raise ValueError(f"{self.name}: status 'conditional' without condition")
        if self.status == "unverified" and not self.note:
            raise ValueError(f"{self.name}: status 'unverified' without note")
        if bool(self.reference) != bool(self.reason):
            raise ValueError(f"{self.name}: reference and reason go together")
        if self.nature in NATURES_WITH_NOTE and not self.note:
            raise ValueError(f"{self.name}: a {self.nature} column says why in its note")

    @property
    def key(self) -> str:
        """``"file:name"``, the reference that designates this column."""
        return f"{self.file}:{self.name}"


@dataclass
class Lineage:
    """Columns of one or several tables, with the vocabularies of ``phase`` and ``nature`` and the source prefixes."""

    columns: list[Column] = field(default_factory=list)
    phases: dict[str, str] = field(default_factory=lambda: dict(PHASES))
    natures: dict[str, str] = field(default_factory=lambda: dict(NATURES))
    sources: tuple[str, ...] = ()
    """Prefixes of the raw sources (``"ENBCV.Individuals"``). Optional: an unknown prefix is taken as a source."""

    def __post_init__(self):
        seen = set()
        for c in self.columns:
            if (c.file, c.name) in seen:
                raise ValueError(f"{c.file}: column {c.name} declared twice")
            seen.add((c.file, c.name))
            if c.phase and c.phase not in self.phases:
                raise ValueError(f"{c.key}: unknown phase {c.phase!r} (expected: {sorted(self.phases)})")
            if c.nature and c.nature not in self.natures:
                raise ValueError(f"{c.key}: unknown nature {c.nature!r} (expected: {sorted(self.natures)})")

    def __add__(self, other: Lineage) -> Lineage:
        """Lineage of several segments (source → files, files → tables in memory…). Vocabularies are merged."""
        return Lineage(
            self.columns + other.columns,
            {**self.phases, **other.phases},
            {**self.natures, **other.natures},
            tuple(dict.fromkeys(self.sources + other.sources)),
        )

    def file(self, file: str) -> dict[str, Column]:
        return {c.name: c for c in self.columns if c.file == file}

    def files(self) -> list[str]:
        return sorted({c.file for c in self.columns})

    # --- checks (return a list of messages, empty if everything is fine) ---

    def orphans(self, file: str, produced_columns) -> list[str]:
        """Produced columns without declaration, and declarations without produced column."""
        declared = set(self.file(file))
        produced = set(produced_columns)
        return [f"{file}: produced column not declared: {c}" for c in sorted(produced - declared)] + [
            f"{file}: declared column not produced: {c}" for c in sorted(declared - produced)
        ]

    def check_references(self, root) -> list[str]:
        """Each ``script:line`` trace exists and its line contains the declared ``reason``."""
        problems = []
        for c in self.columns:
            if not c.reference:
                continue
            path, _, line = c.reference.rpartition(":")
            script = Path(root) / path
            if not script.is_file():
                problems.append(f"{c.key}: missing script {script}")
                continue
            lines = script.read_text(encoding="latin-1").splitlines()
            number = int(line)
            if not (1 <= number <= len(lines)) or c.reason not in lines[number - 1]:
                found = [i + 1 for i, text in enumerate(lines) if c.reason in text]
                problems.append(f"{c.key}: {c.reason!r} absent from {c.reference} (present at lines {found[:5]})")
        return problems

    def check_targets(self, model: str, mapping: dict[str, str]) -> list[str]:
        """Compare the targets declared for ``model`` with the mapping ``{column: variable}`` of the model."""
        declared: dict[str, set] = {}
        for c in self.columns:
            for target in c.targets:
                m, _, variable = target.partition(":")
                if m == model:
                    declared.setdefault(c.name, set()).add(variable)
        problems = []
        for column in sorted(set(declared) | set(mapping)):
            expected = mapping.get(column)
            targets = declared.get(column, set())
            if expected is None:
                problems.append(f"{column}: declared target {sorted(targets)} absent from the mapping")
            elif {expected} != targets:
                problems.append(f"{column}: declared target {sorted(targets)}, mapping {expected}")
        return problems

    def check_steps(self) -> list[str]:
        """Each ``step`` (``"module:function"``) exists, and the declared inputs match its code.

        If the step is a variable of a :class:`~openfisca_data_manager.lineage.VariableGraph` (function marked
        :func:`~openfisca_data_manager.lineage.variable`), the names of its declared inputs (``prefix:name`` →
        ``name``) are exactly the inputs of its upstream slice in the graph of its module. Otherwise each declared
        input name appears in the source code of the step.
        """
        problems = []
        graphs = {}
        for c in self.columns:
            module, _, name = c.step.partition(":")
            try:
                function = getattr(importlib.import_module(module), name)
            except (ImportError, AttributeError):
                problems.append(f"{c.name}: step not found {c.step}")
                continue
            if is_variable(function):
                if module not in graphs:
                    graphs[module] = VariableGraph(importlib.import_module(module))
                expected = set(graphs[module].inputs_of(name))
                declared = {e.split(":", 1)[1] for e in c.inputs if ":" in e}
                if declared != expected:
                    problems.append(
                        f"{c.name}: declared inputs != upstream slice of {c.step} "
                        f"(extra: {sorted(declared - expected)}, missing: {sorted(expected - declared)})"
                    )
                continue
            code = inspect.getsource(function)
            for reference in c.inputs:
                if ":" in reference and reference.split(":", 1)[1] not in code:
                    problems.append(f"{c.name}: {reference.split(':', 1)[1]} absent from the code of {c.step}")
        return problems

    # --- rendering ---

    def to_markdown(self, title: str, labels: dict | None = None) -> str:
        """Markdown rendering (e.g. ``LINEAGE.md``): statuses, then one table per file with the count per status.

        ``labels``: :data:`MARKDOWN_LABELS` (default) or :data:`MARKDOWN_LABELS_FR`, or any dict with the same keys.
        """
        labels = MARKDOWN_LABELS if labels is None else labels
        colon = labels["colon"]
        lines = [
            f"# {title}",
            "",
            f"{labels['statuses']}{colon}" + " ; ".join(f"`{k}` = {v}" for k, v in STATUSES.items()) + ".",
            "",
        ]
        for file in self.files():
            columns = self.file(file).values()
            count = {s: sum(c.status == s for c in columns) for s in STATUSES}
            lines += [
                f"## {file}",
                "",
                ", ".join(f"{s}{colon}{n}" for s, n in count.items() if n) + ".",
                "",
                "| " + " | ".join(labels["header"]) + " |",
                "|" + "---|" * len(labels["header"]),
            ]
            for c in columns:
                tolerance = ""
                if c.tolerance:
                    kind = labels["absolute_tolerance" if c.absolute_tolerance else "relative_tolerance"]
                    tolerance = f"{kind} {c.tolerance:g}"
                detail = "; ".join(p for p in (tolerance, c.condition, c.note) if p)
                lines.append(
                    f"| `{c.name}` | {c.status} | {', '.join(c.inputs)} | `{c.step}` | "
                    f"{', '.join(c.targets) or labels['not_read']} | {c.reference} | {detail} |"
                )
            lines.append("")
        return "\n".join(lines)

    # --- comparison with the oracle ---

    def compare(self, file: str, expected, obtained, keys) -> dict[str, str]:
        """Compare ``obtained`` with ``expected`` (DataFrames matched one to one on ``keys``) per declared status.

        Return ``{column: message}`` for each column that does not hold its status. ``unverified`` columns are not
        compared; ``conditional`` ones are (the test provided the values of the condition).
        """
        import numpy as np

        declared = self.file(file)
        a = expected.set_index(keys)
        o = obtained.set_index(keys)
        if not (a.index.is_unique and o.index.is_unique):
            return {"(keys)": "keys not unique"}
        if not a.index.sort_values().equals(o.index.sort_values()):
            return {
                "(keys)": f"different keys: {len(a.index.difference(o.index))} only expected, "
                f"{len(o.index.difference(a.index))} only obtained"
            }
        o = o.loc[a.index]
        gaps = {}
        for name, c in declared.items():
            if name in keys or c.status == "unverified":
                continue
            if name not in a.columns or name not in o.columns:
                gaps[name] = "absent from the oracle or from the produced table"
                continue
            x, y = a[name], o[name]
            if x.dtype == object or y.dtype == object:
                equal = (x.astype(str) == y.astype(str)) | (x.isna() & y.isna())
            else:
                x, y = x.astype(float), y.astype(float)
                if c.tolerance:
                    rtol, atol = (0, c.tolerance) if c.absolute_tolerance else (c.tolerance, 0)
                    equal = np.isclose(x, y, rtol=rtol, atol=atol) | (x.isna() & y.isna())
                else:
                    equal = (x == y) | (x.isna() & y.isna())
            if not equal.all():
                gaps[name] = f"{int((~equal).sum())} different rows (status {c.status})"
        return gaps

    # --- file ---

    def to_dict(self) -> dict:
        return {
            "format": FORMAT,
            "version": VERSION,
            "statuses": STATUSES,
            "phases": self.phases,
            "natures": self.natures,
            "sources": list(self.sources),
            "columns": [_column_to_dict(c) for c in self.columns],
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n"

    def write(self, path) -> None:
        """Write the JSON file, gzipped (reproducibly) if ``path`` ends with ``.gz``."""
        path = Path(path)
        data = self.to_json().encode()
        path.write_bytes(gzip.compress(data, mtime=0) if path.suffix == ".gz" else data)


def _column_to_dict(c: Column) -> dict:
    """Only the fields that differ from their default, plus the required ones."""
    out = {}
    for f in fields(Column):
        value = getattr(c, f.name)
        if f.name in ("file", "name", "step", "status") or value != f.default:
            out[f.name] = list(value) if isinstance(value, tuple) else value
    return out


def _column_from_v1(d: dict, legacy_note_header: bool) -> Column:
    values = {_KEYS_V1[k]: v for k, v in d.items() if k in _KEYS_V1}
    values["status"] = _STATUS_V1.get(values.get("status"), values.get("status"))
    if legacy_note_header:
        values.update(_parse_note_header(values.get("note", "")))
    return Column(**values)


def _parse_note_header(note: str) -> dict:
    """Version 1 has no ``phase``/``nature`` fields: ceq-tunisie (``lignage_entrees.colonnes_socle``) writes them at
    the head of the note, ``"[phase ; nature ; options : a, b ; remplace la colonne du builder] note"``."""
    match = _HEADER_V1.match(note or "")
    if not match:
        return {}
    parts = [p.strip() for p in match["header"].split(";")]
    if len(parts) < 2 or " " in parts[0] or " " in parts[1]:
        return {}
    out = {"phase": parts[0], "nature": parts[1], "note": note[match.end() :]}
    for part in parts[2:]:
        label, _, rest = part.partition(":")
        if label.strip() == "options":
            out["options"] = tuple(o.strip() for o in rest.split(",") if o.strip())
        elif part.startswith("remplace"):
            out["overrides"] = True
    if not out["note"]:
        out["note"] = note
    return out


def read_lineage(source, *, legacy_note_header: bool = True) -> Lineage:
    """Read a lineage: path (``.json`` or ``.json.gz``), bytes, JSON text or already parsed dict.

    Version 2 (:data:`FORMAT`) and version 1 (``socle.lignage``: ``{"statuts", "colonnes"}``, French keys) are read.
    For version 1, phases and natures are taken from the note header written by ceq-tunisie when present
    (``legacy_note_header``) and their vocabulary is the set of values found.
    """
    data = _load(source)
    if data.get("format") == FORMAT:
        if data.get("version", VERSION) > VERSION:
            raise ValueError(f"lineage version {data['version']} is newer than {VERSION}")
        columns = [
            Column(**{k: tuple(v) if isinstance(v, list) else v for k, v in d.items()}) for d in data["columns"]
        ]
        return Lineage(
            columns,
            data.get("phases") or dict(PHASES),
            data.get("natures") or dict(NATURES),
            tuple(data.get("sources", ())),
        )
    if "colonnes" in data:
        columns = [_column_from_v1(d, legacy_note_header) for d in data["colonnes"]]
        phases = dict(PHASES) | {c.phase: c.phase for c in columns if c.phase and c.phase not in PHASES}
        natures = dict(NATURES) | {c.nature: c.nature for c in columns if c.nature and c.nature not in NATURES}
        return Lineage(columns, phases, natures)
    raise ValueError("not a lineage: neither 'format' nor 'colonnes'")


def _load(source) -> dict:
    if isinstance(source, dict):
        return source
    if isinstance(source, (str, Path)) and not str(source).lstrip().startswith("{"):
        source = Path(source).read_bytes()
    if isinstance(source, bytes):
        if source[:2] == b"\x1f\x8b":
            source = gzip.decompress(source)
        source = source.decode()
    return json.loads(source)
