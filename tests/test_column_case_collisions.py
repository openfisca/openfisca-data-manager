"""Lowercasing columns must resolve case-only collisions (observed on EHCVM Mali 2018,
table s07b_me_mli2018: columns `s07bq03a` and `s07Bq03a`)."""

from pathlib import Path

import pandas as pd
import pytest

from openfisca_data_manager.core.survey import Survey
from openfisca_data_manager.core.table import Table
from openfisca_data_manager.processing.cleaning import clean_data_frame
from openfisca_data_manager.processing.column_names import lowercase_columns_resolving_case_collisions
from openfisca_data_manager.processing.harmonization import harmonize_data_frame_columns

pyreadstat = pytest.importorskip("pyreadstat")


def test_identical_case_collision_keeps_one_column(caplog):
    df = pd.DataFrame({"s07bq03a": [1, 2, None], "s07Bq03a": [1, 2, None], "other": ["a", "b", "c"]})
    with caplog.at_level("WARNING"):
        lowercase_columns_resolving_case_collisions(df, context="s07b_me_mli2018")
    assert list(df.columns) == ["s07bq03a", "other"]
    assert df["s07bq03a"].tolist()[:2] == [1, 2]
    assert pd.isna(df["s07bq03a"].tolist()[2])
    assert "identiques" in caplog.text


def test_different_case_collision_keeps_both_columns(caplog):
    df = pd.DataFrame(
        {
            "s07bq03a": [1, 2, 3, None],
            "s07Bq03a": [1, 99, None, None],
            "other": ["a", "b", "c", "d"],
        }
    )
    with caplog.at_level("WARNING"):
        lowercase_columns_resolving_case_collisions(df, context="s07b_me_mli2018")
    assert list(df.columns) == ["s07bq03a", "s07bq03a__2", "other"]
    assert df["s07bq03a"].tolist()[:3] == [1, 2, 3]
    assert pd.isna(df["s07bq03a"].tolist()[3])
    assert df["s07bq03a__2"].tolist()[:2] == [1, 99]
    assert pd.isna(df["s07bq03a__2"].tolist()[2])
    assert pd.isna(df["s07bq03a__2"].tolist()[3])
    assert "différentes" in caplog.text


def test_no_collision_is_a_plain_lowercase():
    df = pd.DataFrame({"Foo": [1], "BAR": [2]})
    lowercase_columns_resolving_case_collisions(df, context="t")
    assert list(df.columns) == ["foo", "bar"]


def test_clean_data_frame_resolves_collisions():
    df = pd.DataFrame({"s07bq03a": [1, 2], "s07Bq03a": [9, 9], "x": ["a", "b"]})
    clean_data_frame(df, context="s07b_me_mli2018")
    assert "s07bq03a__2" in df.columns


def test_harmonize_data_frame_columns_resolves_collisions():
    df = pd.DataFrame({"s07bq03a": [1, 2], "s07Bq03a": [9, 9]})
    harmonize_data_frame_columns(df, lowercase=True, rename_ident=False, context="s07b_me_mli2018")
    assert "s07bq03a__2" in df.columns


def test_end_to_end_fill_store_with_case_collision(tmp_path: Path):
    """A real Stata file with a case-only, non-identical collision must be written without error."""
    dta = tmp_path / "s07b_me_mli2018.dta"
    df = pd.DataFrame(
        {
            "s07bq03a": [1.0, 2.0, 3.0, 4.0],
            "s07Bq03a": [1.0, 2.0, None, None],
            "hhid": ["h1", "h2", "h3", "h4"],
        }
    )
    pyreadstat.write_dta(df, str(dta))

    survey = Survey(name="test_survey", parquet_file_path=str(tmp_path / "parquet"))
    survey.store_format = "parquet"
    table = Table(survey=survey, name="s07b_me_mli2018", source_format="stata")
    table.fill_store(str(dta), clean=True)

    result = pd.read_parquet(table.parquet_file)
    assert "s07bq03a" in result.columns
    assert "s07bq03a__2" in result.columns
