"""pandas.read_stata must fall back to pyreadstat (with a latin1 retry) when variable/value
labels are not valid UTF-8 (observed on Mali 2018 s01/s06, ENBCV 2015)."""

from pathlib import Path

import pandas as pd
import pytest

from openfisca_data_manager.core.survey import Survey
from openfisca_data_manager.core.table import Table

pyreadstat = pytest.importorskip("pyreadstat")


def _write_latin1_labelled_dta(path: Path) -> None:
    df = pd.DataFrame({"v": [1, 2, 3]})
    # A variable label containing a latin1-only byte sequence (e.g. "é" encoded as latin1, not utf-8)
    label_latin1 = "Dépense m\xe9nage"  # 'é' mis-encoded, not valid utf-8 as-is when forced to latin1 bytes
    pyreadstat.write_dta(df, str(path), variable_value_labels={}, column_labels=[label_latin1])


def test_fill_store_falls_back_on_unicode_decode_error(tmp_path: Path, monkeypatch, caplog):
    dta = tmp_path / "s01_me_mli2018.dta"
    _write_latin1_labelled_dta(dta)

    def raise_unicode_decode_error(*args, **kwargs):
        raise UnicodeDecodeError("utf-8", b"\xe9", 0, 1, "invalid continuation byte")

    import openfisca_data_manager.core.table as table_module

    monkeypatch.setitem(table_module.reader_by_source_format, "stata", raise_unicode_decode_error)

    survey = Survey(name="test_survey", parquet_file_path=str(tmp_path / "parquet"))
    survey.store_format = "parquet"
    table = Table(survey=survey, name="s01_me_mli2018", source_format="stata")
    with caplog.at_level("WARNING"):
        table.fill_store(str(dta))

    result = pd.read_parquet(table.parquet_file)
    assert list(result["v"]) == [1, 2, 3]
    assert "falling back to pyreadstat" in caplog.text
