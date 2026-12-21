"""Graph of a lineage: references of ``inputs`` resolved across segments, upstream and downstream.

A reference ``prefix:name`` is resolved, in this order, against all the columns of the lineage:

1. ``file:name`` → the column ``(file, name)``;
2. ``file.NN:name`` → the same column, state after step ``NN`` (the coarse graph ignores ``NN``);
3. a pseudo input (``parameter:``, ``choice:``, ``option:`` and their French forms) → a setting node (leaf);
4. ``file:*`` → all the columns of ``file``;
5. ``file.NN:name`` whose column is not declared → an **intermediate** node (a column that exists only between
   steps, e.g. renamed or dropped later; the lineage declares the last step that writes a column);
   ``file:name`` of a known file whose column is absent → **unresolved**;
6. any other prefix → a source node (leaf); :attr:`Lineage.sources` lists the expected ones, an undeclared prefix
   is reported only when ``sources`` is not empty.

A reference without ``:`` designates a column by its name alone: resolved if exactly one file has it.

Node identifiers: ``s:<prefix>:<name>`` (source), ``c:<file>:<name>`` (column), ``i:<file>.<NN>:<name>``
(intermediate), ``r:<prefix>:<name>`` (setting),
``t:<model>:<variable>`` (target in a model). The model side (variables, formulas) is joined by openfisca-policy.
"""

from __future__ import annotations

import re
from collections import defaultdict, deque
from dataclasses import dataclass, field

from openfisca_data_manager.lineage.columns import Column, Lineage

SETTING_PREFIXES = {"parameter", "parametre", "choice", "choix", "option"}
_NO_SOURCE_PHASES = {"structure", "computed", "calcul", "ageing", "hors_base"}
_NO_SOURCE_NATURES = {"structure", "switch", "commutateur", "constant", "constante"}
_STEP_SUFFIX = re.compile(r"^(?P<file>.+)\.(?P<step>\d+)$")


@dataclass(frozen=True)
class Edge:
    source: str
    target: str
    reference: str = ""
    """The reference as written in ``inputs`` (keeps the ``.NN`` step suffix), empty for target edges."""


@dataclass
class LineageGraph:
    lineage: Lineage
    nodes: dict[str, dict] = field(default_factory=dict)
    edges: list[Edge] = field(default_factory=list)
    unresolved: list[tuple[str, str]] = field(default_factory=list)
    """``(column key, reference)`` that could not be resolved."""
    undeclared_sources: list[tuple[str, str]] = field(default_factory=list)
    ambiguous: list[tuple[str, str]] = field(default_factory=list)

    def __post_init__(self):
        self._up: dict[str, list[str]] = defaultdict(list)
        self._down: dict[str, list[str]] = defaultdict(list)

    def _edge(self, edge: Edge):
        self.edges.append(edge)
        self._up[edge.target].append(edge.source)
        self._down[edge.source].append(edge.target)

    def upstream(self, node: str) -> set[str]:
        return _walk(node, self._up)

    def downstream(self, node: str) -> set[str]:
        return _walk(node, self._down)

    def sources_of(self, node: str) -> set[str]:
        """Source nodes upstream of ``node``."""
        return {n for n in self.upstream(node) if n.startswith("s:")}

    def without_source(self) -> list[str]:
        """Columns that feed a target but have no path to a source or to an intermediate column (only settings or
        nothing upstream). Structure, switch, constant and ageing columns are left out: no source by design."""
        out = []
        for c in self.lineage.columns:
            node = column_node(c)
            if not c.targets or c.phase in _NO_SOURCE_PHASES or c.nature in _NO_SOURCE_NATURES:
                continue
            if not any(n.startswith(("s:", "i:")) for n in self.upstream(node)):
                out.append(node)
        return out


def column_node(column: Column) -> str:
    return f"c:{column.file}:{column.name}"


def _walk(node: str, adjacency: dict[str, list[str]]) -> set[str]:
    seen: set[str] = set()
    queue = deque([node])
    while queue:
        for nxt in adjacency.get(queue.popleft(), ()):
            if nxt not in seen:
                seen.add(nxt)
                queue.append(nxt)
    seen.discard(node)
    return seen


def build_graph(lineage: Lineage) -> LineageGraph:
    graph = LineageGraph(lineage)
    by_file: dict[str, dict[str, Column]] = defaultdict(dict)
    by_name: dict[str, list[Column]] = defaultdict(list)
    for c in lineage.columns:
        by_file[c.file][c.name] = c
        by_name[c.name].append(c)
        graph.nodes[column_node(c)] = {"kind": "column", "column": c}
    declared_sources = set(lineage.sources)

    def node(kind: str, ident: str):
        graph.nodes.setdefault(ident, {"kind": kind})
        return ident

    for c in lineage.columns:
        target = column_node(c)
        for reference in c.inputs:
            for source in _resolve(reference, by_file, by_name, graph, c, declared_sources, node):
                if source != target:
                    graph._edge(Edge(source, target, reference))
        for t in c.targets:
            graph._edge(Edge(target, node("target", f"t:{t}")))
    return graph


def _resolve(reference, by_file, by_name, graph, column, declared_sources, node) -> list[str]:
    if ":" not in reference:
        matches = by_name.get(reference, [])
        if len(matches) == 1:
            return [column_node(matches[0])]
        (graph.ambiguous if matches else graph.unresolved).append((column.key, reference))
        return []
    prefix, _, name = reference.partition(":")
    file = prefix
    if file not in by_file and (m := _STEP_SUFFIX.match(prefix)) and m["file"] in by_file:
        file = m["file"]
    if file in by_file:
        if name == "*":
            return [column_node(c) for c in by_file[file].values()]
        if name in by_file[file]:
            return [column_node(by_file[file][name])]
        if file != prefix:
            return [node("intermediate", f"i:{reference}")]
        graph.unresolved.append((column.key, reference))
        return []
    if prefix in SETTING_PREFIXES:
        return [node("setting", f"r:{reference}")]
    if declared_sources and prefix not in declared_sources:
        graph.undeclared_sources.append((column.key, reference))
    return [node("source", f"s:{reference}")]
