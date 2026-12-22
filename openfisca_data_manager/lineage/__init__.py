"""Column lineage of prepared data: declaration, file format and graph across segments (no model needed), and graph
of the variables computed by a preparation (decorator ``variable``, ``VariableGraph``).

The join with a model (columns → variables → aggregates) is done by openfisca-policy.
"""

from openfisca_data_manager.lineage.columns import (
    FORMAT,
    MARKDOWN_LABELS,
    MARKDOWN_LABELS_FR,
    NATURES,
    PHASES,
    STATUSES,
    VERSION,
    Column,
    Lineage,
    read_lineage,
)
from openfisca_data_manager.lineage.graph import Edge, LineageGraph, build_graph, column_node
from openfisca_data_manager.lineage.variables import VariableGraph, VariableNode, is_variable, variable

__all__ = [
    "FORMAT",
    "MARKDOWN_LABELS",
    "MARKDOWN_LABELS_FR",
    "NATURES",
    "PHASES",
    "STATUSES",
    "VERSION",
    "Column",
    "Edge",
    "Lineage",
    "LineageGraph",
    "VariableGraph",
    "VariableNode",
    "build_graph",
    "column_node",
    "is_variable",
    "read_lineage",
    "variable",
]
