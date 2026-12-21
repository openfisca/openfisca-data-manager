"""C1 mojibake: several codepages are tried and compared, a single page per file, "indécidable" when no page
clearly dominates (observed on EHCVM/EPAM/ENBCV outputs, 21/12/2026)."""

import csv
from pathlib import Path

import pandas as pd
import pytest

from openfisca_data_manager.core.survey import Survey
from openfisca_data_manager.core.table import Table
from openfisca_data_manager.processing.encodage_c1 import INDECIDABLE, decider
from openfisca_data_manager.processing.mojibake import repair_c1_mojibake

pyreadstat = pytest.importorskip("pyreadstat")


def moj(texte: str, page: str) -> str:
    """What a reader produces when it decodes ``page`` bytes as latin1."""
    return texte.encode(page).decode("latin1")


def _table(tmp_path: Path, name: str) -> Table:
    survey = Survey(name="test_survey", parquet_file_path=str(tmp_path / "parquet"))
    survey.store_format = "parquet"
    return Table(survey=survey, name=name, source_format="stata")


@pytest.mark.parametrize(
    ("texte", "page"),
    [
        ("Viande de bœuf", "cp1252"),
        ("Frère, sœur", "cp1252"),
        ("Rivière/Fleuve (a l’année)", "cp1252"),
        ("Artisans (mécanicien, soudeur, menuisier…)", "cp1252"),
        ("ADJAMÉ EST", "cp850"),
    ],
)
def test_obvious_cases(texte, page):
    d = decider({"c": [moj(texte, page), "Riz", "ABIDJAN"]})
    assert d.page in ({page} if page == "cp1252" else {"cp850", "cp437"})   # cp437 == cp850 on French text
    assert d.remplacements == {("c", moj(texte, page)): texte}


def test_enbcv_2005_parente_never_poe():
    d = decider({"v_203": ["AUTRES  PAR\x9cNTE", "SANS   PARENTE", "CONJOINT"]})
    assert d.page == INDECIDABLE and d.remplacements == {}
    (ligne,) = d.lignes
    assert ligne["decodage_cp1252"] == "AUTRES  PARœNTE" and ligne["retenu"] == INDECIDABLE
    assert ligne["proche"] == "PARENTE"


def test_enbcv_2005_budg02_real_mix():
    # budg02 as observed: 'Mise \x85 niveau' is 'Mise à niveau' (cp850), never 'Mise … niveau' (cp1252); the
    # unexplained 'PAR\x9cNTE' must not tip the file decision and stays raw
    d = decider({"v_203": ["AUTRES  PAR\x9cNTE", "SANS   PARENTE"], "v_221": ["Mise \x85 niveau", "Neuf"]})
    assert d.page == "cp850"
    assert d.remplacements == {("v_221", "Mise \x85 niveau"): "Mise à niveau"}


def test_doubtful_value_left_raw_in_a_decided_file():
    # the file is clearly cp1252 (bœuf), but 'PARœNTE' is implausible: that value alone stays raw
    d = decider({"p": [moj("Viande de bœuf", "cp1252")], "v_203": ["AUTRES  PAR\x9cNTE", "SANS   PARENTE"]})
    assert d.page == "cp1252"
    assert ("v_203", "AUTRES  PAR\x9cNTE") not in d.remplacements
    assert {x["retenu"] for x in d.lignes} == {"cp1252", f"{INDECIDABLE} (valeur)"}


def test_no_c1_is_a_no_op(caplog):
    df = pd.DataFrame({"x": ["Riz", "Maïs"], "y": pd.Categorical(["a", "b"])})
    expected = df.copy()
    with caplog.at_level("WARNING"):
        repair_c1_mojibake(df, context="t")
    pd.testing.assert_frame_equal(df, expected)
    assert caplog.text == ""


def test_end_to_end_cp1252_and_report(tmp_path: Path, caplog):
    dta = tmp_path / "conso.dta"
    bad = moj("Viande de bœuf", "cp1252")
    pyreadstat.write_dta(pd.DataFrame({"codpr": pd.Categorical([bad, "Riz"]), "label": [bad, "Riz"]}), str(dta))
    table = _table(tmp_path, "conso")
    with caplog.at_level("WARNING"):
        table.fill_store(str(dta))
    result = pd.read_parquet(table.parquet_file)
    assert set(result["codpr"].astype(str)) == {"Viande de bœuf", "Riz"}
    assert set(result["label"]) == {"Viande de bœuf", "Riz"}
    assert "cp1252" in caplog.text
    rapport = tmp_path / "parquet" / "conso.encodage_c1.csv"
    lignes = list(csv.DictReader(rapport.open(encoding="utf-8")))
    assert {x["retenu"] for x in lignes} == {"cp1252"} and len(lignes) == 2


def test_end_to_end_cp850(tmp_path: Path):
    dta = tmp_path / "inspect.dta"
    bad = moj("ADJAMÉ EST", "cp850")
    pyreadstat.write_dta(pd.DataFrame({"naminspe": pd.Categorical([bad, "ABIDJAN"])}), str(dta))
    table = _table(tmp_path, "inspect")
    table.fill_store(str(dta))
    assert "ADJAMÉ EST" in set(pd.read_parquet(table.parquet_file)["naminspe"].astype(str))


def test_end_to_end_enbcv_undecidable(tmp_path: Path, caplog):
    dta = tmp_path / "budg02.dta"
    pyreadstat.write_dta(pd.DataFrame({"v_203": ["AUTRES  PAR\x9cNTE", "SANS   PARENTE", "CONJOINT"]}), str(dta))
    table = _table(tmp_path, "budg02")
    with caplog.at_level("WARNING"):
        table.fill_store(str(dta))
    values = set(pd.read_parquet(table.parquet_file)["v_203"])
    assert "AUTRES  PAR\x9cNTE" in values and not any("œ" in v for v in values)
    assert "indécidable" in caplog.text
    assert (tmp_path / "parquet" / "budg02.encodage_c1.csv").exists()
