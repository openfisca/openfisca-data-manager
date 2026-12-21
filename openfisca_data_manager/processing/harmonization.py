"""Column harmonization for survey data (lowercase, ident renaming)."""

from __future__ import annotations

import logging
import re

import pandas as pd

from openfisca_data_manager.processing.column_names import lowercase_columns_resolving_case_collisions

log = logging.getLogger(__name__)

# Column names matching this pattern (e.g. ident01, ident2019) are renamed to "ident"
IDENT_COLUMN_PATTERN = re.compile(r"ident\d{2,4}$", re.IGNORECASE)


def harmonize_data_frame_columns(
    data_frame: pd.DataFrame,
    *,
    lowercase: bool = False,
    rename_ident: bool = True,
    context: str = "",
) -> None:
    """Harmonize column names in place.

    - If lowercase: rename all columns to lowercase, resolving case-only collisions
      (see `processing.column_names.lowercase_columns_resolving_case_collisions`).
    - If rename_ident: rename the first column matching ident pattern (e.g. ident01, ident2019) to "ident".
    """
    if lowercase:
        lowercase_columns_resolving_case_collisions(data_frame, context=context)

    if rename_ident:
        for column_name in data_frame.columns:
            if IDENT_COLUMN_PATTERN.match(str(column_name)) is not None:
                data_frame.rename(columns={column_name: "ident"}, inplace=True)
                log.info("%s column have been replaced by ident", column_name)
                break
