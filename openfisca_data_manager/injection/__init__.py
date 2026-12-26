"""Injectors: one (country, survey, year) triple, from the files of the producer to the inputs of the country model.

No pivot format between countries: what is common is the shape of the contract and the tooling. See
:mod:`openfisca_data_manager.injection.injector` and ``docs/injection.md``.
"""

from openfisca_data_manager.injection.injector import (
    ENTRY_POINT_GROUP,
    INCOME_STATUSES,
    ContractError,
    Income,
    Injection,
    Injector,
    MissingInputError,
    available_injectors,
    load_injector,
    sha256,
)
from openfisca_data_manager.injection.schema import (
    EXPENDITURES,
    KINDS,
    ColumnSpec,
    Schema,
    check_frame,
    observed_schema,
    require_columns,
)
from openfisca_data_manager.injection.synthetic import (
    schema_from_variables,
    synthetic_frame,
    write_frame,
    write_synthetic_sample,
)

__all__ = [
    "ENTRY_POINT_GROUP",
    "EXPENDITURES",
    "INCOME_STATUSES",
    "KINDS",
    "ColumnSpec",
    "ContractError",
    "Income",
    "Injection",
    "Injector",
    "MissingInputError",
    "Schema",
    "available_injectors",
    "check_frame",
    "load_injector",
    "observed_schema",
    "require_columns",
    "schema_from_variables",
    "sha256",
    "synthetic_frame",
    "write_frame",
    "write_synthetic_sample",
]
