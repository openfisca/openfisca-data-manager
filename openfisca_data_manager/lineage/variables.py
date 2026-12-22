"""Graph of the variables of a preparation, derived from the code (decorator :func:`variable`, :class:`VariableGraph`).

A preparation step is written as plain functions, one per variable: the function computes the variable that bears
its name from the variables named by its parameters (Hamilton / OpenFisca style). The dependencies are never declared
by hand: they are read from the signatures. A dependency that no function computes is an **input** of the graph (a
raw variable provided to the computation).

The graph computes (:meth:`VariableGraph.compute`, topological order with a cache), prunes
(:meth:`VariableGraph.upstream`, :meth:`VariableGraph.downstream`), reads (:meth:`VariableGraph.layers`,
:meth:`VariableGraph.transitive_reduction`, :meth:`VariableGraph.to_mermaid`, :meth:`VariableGraph.describe`) and
debugs against an oracle (:meth:`VariableGraph.explain`, :meth:`VariableGraph.first_divergences`). It reorders no
computation: each function keeps its own order of operations (important in single precision, where addition is not
associative).

The column lineage (:class:`~openfisca_data_manager.lineage.Lineage`) checks its declared inputs against this graph
(:meth:`Lineage.check_steps <openfisca_data_manager.lineage.Lineage.check_steps>`).

Port of the "graph" part of ``socle.lignage`` (socle-socio-fiscal), as used by the survey preparations of
openfisca-ceq-afrique-ouest (``data/_graphe.py``: ``Graphe``, ``variable``). Standard library only.
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass

VARIABLE_MARK = "__lineage_variable__"
"""Attribute set by :func:`variable` on the decorated function."""


def variable(function):
    """Decorator: the function computes the variable that bears its name, from the variables named by its parameters.

    Parameters with a default value are constants, not dependencies. A dependency that no function computes is an
    input of the graph.
    """
    setattr(function, VARIABLE_MARK, True)
    return function


def is_variable(function) -> bool:
    """Whether ``function`` is marked by :func:`variable`."""
    return bool(getattr(function, VARIABLE_MARK, False))


@dataclass(frozen=True)
class VariableNode:
    name: str
    dependencies: tuple[str, ...]
    step: str
    """``"module:function"``."""
    line: int
    """First line of the function in its module."""


class VariableGraph:
    """Graph of the variables computed by the functions marked :func:`variable` in the given modules (or functions).

    ``sources``: modules (all their marked functions defined in the module itself are taken) or functions. A variable
    defined twice and a cycle are refused at construction.
    """

    def __init__(self, *sources):
        self.nodes: dict[str, VariableNode] = {}
        self.functions: dict[str, object] = {}
        for source in sources:
            if inspect.ismodule(source):
                members = [f for f in vars(source).values() if is_variable(f) and f.__module__ == source.__name__]
            else:
                members = [source]
            for f in members:
                name = f.__name__
                if name in self.nodes:
                    raise ValueError(f"variable {name} defined twice")
                dependencies = tuple(
                    p.name
                    for p in inspect.signature(f).parameters.values()
                    if p.default is inspect.Parameter.empty and p.kind in (p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY)
                )
                line = inspect.getsourcelines(f)[1]
                self.nodes[name] = VariableNode(name, dependencies, f"{f.__module__}:{f.__qualname__}", line)
                self.functions[name] = f
        self.order()  # refuses cycles at construction

    def inputs(self) -> list[str]:
        """Variables read but computed by no function (in the order of first reading)."""
        seen = {}
        for n in self.nodes.values():
            for d in n.dependencies:
                if d not in self.nodes:
                    seen.setdefault(d, None)
        return list(seen)

    def inputs_of(self, name: str, without=()) -> list[str]:
        """Inputs of the graph on which ``name`` depends (its upstream slice), in the order of :meth:`inputs`.
        ``without``: see :meth:`upstream`."""
        upstream = self.upstream([name], without)
        return [e for e in self.inputs() if e in upstream]

    def dependents(self, name: str) -> list[str]:
        """Computed variables that read ``name`` directly."""
        return [n.name for n in self.nodes.values() if name in n.dependencies]

    def order(self, targets=None) -> list[str]:
        """Computed variables needed by the ``targets`` (all by default), each after its dependencies.

        Deterministic order: depth first, in the order of the parameters then of the definitions.
        """
        targets = list(self.nodes) if targets is None else list(targets)
        state, out = {}, []

        def visit(name, path):
            if name not in self.nodes or state.get(name) == "done":
                return
            if state.get(name) == "running":
                raise ValueError("cycle: " + " -> ".join([*path, name]))
            state[name] = "running"
            for d in self.nodes[name].dependencies:
                visit(d, [*path, name])
            state[name] = "done"
            out.append(name)

        for t in targets:
            if t not in self.nodes and t not in self.inputs():
                raise KeyError(f"unknown variable: {t}")
            visit(t, [])
        return out

    def compute(self, targets, inputs, cache=None) -> dict:
        """Compute the ``targets``.

        ``inputs``: object indexable by name (dict, DataFrame…) that provides the inputs of the graph. ``cache``:
        values already known, computed or imposed (e.g. a value taken from the oracle to isolate a step); it is filled
        in place and returned: it holds every intermediate variable.
        """
        cache = {} if cache is None else cache
        for name in self.order(targets):
            if name in cache:
                continue
            arguments = []
            for d in self.nodes[name].dependencies:
                if d in cache:
                    arguments.append(cache[d])
                elif d in self.nodes:  # pragma: no cover - guaranteed by the order
                    raise RuntimeError(f"{d} not computed before {name}")
                else:
                    try:
                        cache[d] = inputs[d]
                    except KeyError:
                        raise KeyError(f"input {d} (read by {name}) not provided") from None
                    arguments.append(cache[d])
            cache[name] = self.functions[name](*arguments)
        for t in targets:
            if t not in cache:
                cache[t] = inputs[t]
        return cache

    def upstream(self, targets, without=()) -> set[str]:
        """Everything the ``targets`` depend on, **targets and inputs included**: the slice to read to understand a
        target.

        ``without``: variables left out of the VIEW with everything they alone bring (e.g. a technical node that fixes
        the order of the rows); the computation and the declared lineage keep everything. Unlike
        :meth:`LineageGraph.upstream <openfisca_data_manager.lineage.LineageGraph.upstream>` (one node, itself
        excluded), this takes several names and keeps them.
        """
        seen, stack = set(), list(targets)
        while stack:
            name = stack.pop()
            if name in seen or name in without:
                continue
            seen.add(name)
            if name in self.nodes:
                stack.extend(self.nodes[name].dependencies)
        return seen

    def downstream(self, names) -> set[str]:
        """Everything that depends on the ``names`` (them included): what a change can touch."""
        seen, stack = set(), list(names)
        while stack:
            name = stack.pop()
            if name not in seen:
                seen.add(name)
                stack.extend(self.dependents(name))
        return seen

    def layers(self) -> dict[str, int]:
        """``{variable: rank}``: 0 for an input, otherwise 1 + the highest rank of its dependencies."""
        rank = dict.fromkeys(self.inputs(), 0)
        for name in self.order():
            rank[name] = 1 + max((rank[d] for d in self.nodes[name].dependencies), default=-1)
        return rank

    def edges(self, targets=None, without=()) -> list[tuple[str, str]]:
        """``(dependency, variable)`` edges of the slice of the ``targets`` (all by default)."""
        keep = self.upstream(targets if targets is not None else list(self.nodes), without)
        return [(d, n.name) for n in self.nodes.values() if n.name in keep for d in n.dependencies if d in keep]

    def transitive_reduction(self, targets=None, without=()) -> list[tuple[str, str]]:
        """Edges without those implied by another path (``a -> c`` dropped if ``a -> b -> c``): compact view. Every
        reading of an input is kept (what a function reads in the raw data is not hidden)."""
        keep = []
        for d, name in self.edges(targets, without):
            if d not in self.nodes:
                keep.append((d, name))
                continue
            others = [e for e in self.nodes[name].dependencies if e != d]
            if not any(d in self.upstream([e], without) for e in others):
                keep.append((d, name))
        return keep

    def contract_chains(self, edges, keep=()) -> list[tuple[str, tuple[str, ...], str]]:
        """``(source, intermediates, destination)`` edges where each chain of computed variables with a single
        incoming and a single outgoing edge is folded (``a -> b -> c -> d`` becomes ``(a, (b, c), d)``). Inputs and
        the variables ``keep`` (e.g. the targets) are never folded."""
        outgoing, incoming = {}, {}
        for d, n in edges:
            outgoing.setdefault(d, []).append(n)
            incoming.setdefault(n, []).append(d)

        def foldable(n):
            return (
                n in self.nodes and n not in keep and len(incoming.get(n, [])) == 1 and len(outgoing.get(n, [])) == 1
            )

        out = []
        for d, n in edges:
            if foldable(d):
                continue  # inner edge of a chain: emitted from the start of the chain
            middle = []
            while foldable(n):
                middle.append(n)
                n = outgoing[n][0]
            out.append((d, tuple(middle), n))
        return out

    def to_mermaid(self, targets=None, compact=True, without=(), contract=False, keep=()) -> str:
        """Mermaid diagram of the graph (of the slice of the ``targets``).

        Transitively reduced if ``compact``, without the variables ``without`` (see :meth:`upstream`); chains folded
        into the label of the edges if ``contract`` (see :meth:`contract_chains`; the ``targets`` and the variables
        ``keep``, e.g. the produced columns, stay visible). Inputs are drawn as parallelograms.
        """
        edges = self.transitive_reduction(targets, without) if compact else self.edges(targets, without)
        lines = ["flowchart LR"]
        for e in sorted({d for d, _ in edges} - set(self.nodes)):
            lines.append(f"  {e}[/{e}/]")
        if contract:
            chains = self.contract_chains(edges, keep=set(targets or ()) | set(keep))
            lines += [f"  {d} -->|{', '.join(middle)}| {n}" if middle else f"  {d} --> {n}" for d, middle, n in chains]
        else:
            lines += [f"  {d} --> {n}" for d, n in edges]
        return "\n".join(lines) + "\n"

    def describe(self, name: str, without=()) -> str:
        """Short text on a variable: step, dependencies, dependents, raw inputs of its slice (without ``without``,
        reported: see :meth:`upstream`)."""
        if name not in self.nodes:
            return f"{name}: input; read by {', '.join(self.dependents(name))}"
        n = self.nodes[name]
        raw = sorted(self.upstream([name], without) - set(self.nodes))
        left_out = [s for s in without if s in self.upstream([name]) and s != name]
        return (
            f"{name} ({n.step}, line {n.line})\n"
            f"  depends on: {', '.join(n.dependencies) or '-'}\n"
            f"  read by: {', '.join(self.dependents(name)) or '-'}\n"
            f"  raw inputs: {', '.join(raw) or '-'}"
            + (f"\n  out of view: {', '.join(left_out)} (and what they alone bring)" if left_out else "")
        )

    def explain(self, values, name: str, row, without=()) -> str:
        """Provenance of ``name`` for one row: each variable of its slice (inputs then computed, in the order of
        computation) with its value at the label ``row``.

        ``values``: cache returned by :meth:`compute`. Values not indexed by row (whole tables, scalars) are reported
        without being shown. ``without``: see :meth:`upstream`.
        """
        slice_ = self.upstream([name], without)
        names = [e for e in self.inputs() if e in slice_] + [n for n in self.order([name]) if n in slice_]
        rank = self.layers()
        lines = []
        for n in names:
            value = values.get(n, "(not computed)")
            index = getattr(value, "index", None)
            if index is not None and getattr(value, "ndim", 2) == 1 and row in index:
                value = value[row]
                value = value.item() if hasattr(value, "item") else value  # numpy scalar
            elif index is not None:
                value = f"(table {type(value).__name__})"
            kind = "input" if n not in self.nodes else f"<- {', '.join(self.nodes[n].dependencies)}"
            lines.append(f"{'  ' * rank[n]}{n} = {value!r}  [{kind}]")
        return "\n".join(lines)

    def first_divergences(self, values, oracle, equal) -> list[str]:
        """Variables that differ from the ``oracle`` while no compared variable of their upstream differs: where the
        gap is born.

        ``values`` and ``oracle``: ``{name: value}``; only the variables present on both sides are compared;
        ``equal(a, b)`` says whether two values agree.
        """
        compared = [n for n in list(self.inputs()) + self.order() if n in values and n in oracle]
        diverging = {n for n in compared if not equal(values[n], oracle[n])}
        return [n for n in compared if n in diverging and not (self.upstream([n]) - {n}) & diverging]
