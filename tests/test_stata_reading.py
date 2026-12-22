"""Reading Stata files: mixed-type categoricals and pyreadstat fallback."""

from pathlib import Path

import pandas as pd
import pytest

from openfisca_data_manager.core import table as table_module
from openfisca_data_manager.core.survey import Survey
from openfisca_data_manager.core.table import Table
from openfisca_data_manager.exceptions import SurveyIOError

pyreadstat = pytest.importorskip("pyreadstat")


def _make_table(tmp_path: Path) -> Table:
    survey = Survey(name="test_survey", parquet_file_path=str(tmp_path / "parquet"))
    survey.store_format = "parquet"
    return Table(survey=survey, name="food", source_format="stata")


def _write_partially_labelled_dta(path: Path) -> None:
    """Variable `product` is labelled for codes 1, 2, 3 but code 28 has no label."""
    df = pd.DataFrame({"product": [1.0, 2.0, 28.0, 3.0, None], "amount": [10.0, 20.0, 30.0, 40.0, 50.0]})
    pyreadstat.write_dta(
        df,
        str(path),
        variable_value_labels={"product": {1: "1. Rice", 2: "2. Maize", 3: "3. Millet"}},
    )


def test_mixed_categories_written_to_parquet(tmp_path: Path):
    dta = tmp_path / "food.dta"
    _write_partially_labelled_dta(dta)
    # pandas yields a categorical mixing str labels and the int code 28
    raw = pd.read_stata(dta)
    assert {type(c) for c in raw["product"].cat.categories} != {str}

    table = _make_table(tmp_path)
    table.fill_store(str(dta))
    result = pd.read_parquet(table.parquet_file)
    assert list(result["product"].astype(object).where(result["product"].notna(), None)) == [
        "1. Rice",
        "2. Maize",
        "28",
        "3. Millet",
        None,
    ]
    assert list(result["amount"]) == [10.0, 20.0, 30.0, 40.0, 50.0]


def test_homogeneous_categories_unchanged():
    df = pd.DataFrame(
        {
            "labels": pd.Categorical(["a", "b", "a"]),
            "codes": pd.Categorical([1, 2, 1]),
            "x": [1, 2, 3],
        }
    )
    expected = df.copy()
    Table._homogenize_categorical_categories(df)
    pd.testing.assert_frame_equal(df, expected)


def test_unlabelled_code_clashing_with_label():
    df = pd.DataFrame({"v": pd.Categorical(["28", 28, "a"], categories=["28", 28, "a"])})
    Table._homogenize_categorical_categories(df)
    assert list(df["v"].cat.categories) == ["28", "28 (code)", "a"]
    assert list(df["v"]) == ["28", "28 (code)", "a"]


def test_fallback_to_pyreadstat_on_header_error(tmp_path: Path, monkeypatch, caplog):
    dta = tmp_path / "food.dta"
    _write_partially_labelled_dta(dta)

    def failing_read_stata(*args, **kwargs):
        raise ValueError()  # as pandas' _get_time_stamp on very old (format 104) files

    monkeypatch.setitem(table_module.reader_by_source_format, "stata", failing_read_stata)
    table = _make_table(tmp_path)
    with caplog.at_level("WARNING"):
        table.fill_store(str(dta))
    assert "falling back to pyreadstat" in caplog.text
    result = pd.read_parquet(table.parquet_file)
    assert len(result) == 5
    assert list(result["product"].astype(object)[:4]) == ["1. Rice", "2. Maize", "28", "3. Millet"]


def test_fallback_codes_strategy_keeps_codes(tmp_path: Path, monkeypatch):
    dta = tmp_path / "food.dta"
    _write_partially_labelled_dta(dta)

    def failing_read_stata(*args, **kwargs):
        raise ValueError("bad header")

    monkeypatch.setitem(table_module.reader_by_source_format, "stata", failing_read_stata)
    table = _make_table(tmp_path)
    df = table.read_source(str(dta), categorical_strategy="codes")
    assert list(df["product"][:4]) == [1.0, 2.0, 28.0, 3.0]


def test_no_fallback_without_pyreadstat(tmp_path: Path, monkeypatch):
    dta = tmp_path / "food.dta"
    _write_partially_labelled_dta(dta)

    def failing_read_stata(*args, **kwargs):
        raise ValueError("original error")

    monkeypatch.setitem(table_module.reader_by_source_format, "stata", failing_read_stata)
    import builtins

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "pyreadstat":
            raise ImportError
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    table = _make_table(tmp_path)
    with pytest.raises(ValueError, match="original error"):
        table.read_source(str(dta))


def _write_non_unique_labelled_dta(path: Path, writer: str = "pandas") -> None:
    """`v` has NON-UNIQUE labels (codes 1 and 2 share a label) and an UNLABELLED observed code 7.

    pandas.read_stata refuses non-unique labels; the reader then takes the « non-unique labels » path
    (raw read + categorical strategy). Reproduces ENBCV 2015 (Tunisia) donnees_Individus, where the unlabelled
    codes were silently turned into missing values (1 354 values of v070).
    """
    df = pd.DataFrame({"v": [1.0, 2.0, 7.0, 3.0, None, 7.0], "x": [1.0, 2.0, 3.0, 4.0, 5.0, 6.0]})
    labels = {"v": {1: "same", 2: "same", 3: "three"}}
    if writer == "pandas":  # label set named after the variable (``v``), as in the ENBCV files
        df.to_stata(path, write_index=False, value_labels=labels)
    else:  # pyreadstat names the label set ``v0``: labels must be found through the variable -> set list
        pyreadstat.write_dta(df, str(path), variable_value_labels=labels)


@pytest.mark.parametrize("writer", ["pandas", "pyreadstat"])
@pytest.mark.parametrize("strategy", ["unique_labels", "codes", "skip"])
def test_non_unique_labels_keep_unlabelled_codes(tmp_path: Path, strategy, writer):
    dta = tmp_path / "food.dta"
    _write_non_unique_labelled_dta(dta, writer)
    df = _make_table(tmp_path).read_source(str(dta), categorical_strategy=strategy)
    assert df["v"].notna().sum() == 5  # nothing lost: 5 non-missing values in the source
    values = list(df["v"].astype(object).where(df["v"].notna(), None))
    if strategy == "unique_labels":
        assert values == ["same", "same (2)", "7", "three", None, "7"]
    else:
        assert values == [1.0, 2.0, 7.0, 3.0, None, 7.0]


def test_non_unique_labels_written_to_parquet(tmp_path: Path):
    dta = tmp_path / "food.dta"
    _write_non_unique_labelled_dta(dta)
    table = _make_table(tmp_path)
    table.fill_store(str(dta))
    result = pd.read_parquet(table.parquet_file)
    assert result["v"].notna().sum() == 5


def test_pyreadstat_fallback_keeps_unlabelled_codes(tmp_path: Path, monkeypatch):
    dta = tmp_path / "food.dta"
    _write_non_unique_labelled_dta(dta)

    def failing_read_stata(*args, **kwargs):
        raise ValueError("bad header")

    monkeypatch.setitem(table_module.reader_by_source_format, "stata", failing_read_stata)
    df = _make_table(tmp_path).read_source(str(dta))
    assert df["v"].notna().sum() == 5


def test_guard_raises_when_values_are_lost():
    before = pd.DataFrame({"v": [1.0, 7.0, None], "x": ["a", "b", "c"]})
    after = pd.DataFrame({"v": [1.0, None, None], "x": ["a", "b", "c"]})
    with pytest.raises(SurveyIOError, match="v: 2 -> 1"):
        Table._check_no_values_lost(Table._non_missing_counts(before), after, "food.dta", "test step")
    Table._check_no_values_lost(Table._non_missing_counts(before), before, "food.dta", "test step")
