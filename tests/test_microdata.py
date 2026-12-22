"""openfisca_data_manager.microdata: inventory, richness, conformance and consolidation on a small survey built
in three formats (Stata, SAS transport, CSV with a dictionary), one inside a nested archive."""

import json
import zipfile

import pytest

pd = pytest.importorskip("pandas")
pyreadstat = pytest.importorskip("pyreadstat")

from openfisca_data_manager.microdata import core as M


@pytest.fixture
def survey(tmp_path):
    d = pd.DataFrame({"sexe": [1, 2, 1], "age": [30, 41, 7], "region": [1, 1, 2]})
    labels = ["Sexe de la personne", "Âge en années", "region"]  # "region": label == name
    pyreadstat.write_dta(
        d, str(tmp_path / "menage.dta"), column_labels=labels, variable_value_labels={"sexe": {1: "Homme", 2: "Femme"}}
    )
    work = tmp_path / "work"
    work.mkdir()
    pyreadstat.write_xport(d, str(work / "MENAGE.SSP"), column_labels=labels)  # unusual extension
    d.to_csv(work / "menage.csv", index=False)
    (work / "menage_dictionary.csv").write_text(
        "row_type,sequence,name,label,type,missing_values,value,value_label,is_missing\n"
        "info,1,sexe,Sexe de la personne,numeric,,,,\ninfo,2,age,Âge en années,numeric,,,,\n"
        "value,1,sexe,,,,1,Homme,\n",
        encoding="utf-8",
    )
    with zipfile.ZipFile(work / "interne.zip", "w") as z:
        z.write(work / "MENAGE.SSP", "MENAGE.SSP")
    with zipfile.ZipFile(tmp_path / "enquete_SAS.zip", "w") as z:
        z.write(work / "interne.zip", "interne.zip")
    with zipfile.ZipFile(tmp_path / "enquete_CSV.zip", "w") as z:
        z.write(work / "menage.csv", "menage.csv")
        z.write(work / "menage_dictionary.csv", "menage_dictionary.csv")
    for p in work.iterdir():
        p.unlink()
    work.rmdir()
    (tmp_path / "etude.json").write_text(
        json.dumps(
            {
                "schematype": "survey",
                "study_desc": {"title_statement": {"idno": "XXX_2020_E_v01", "title": "Essai"}},
                "data_files": [{"file_id": "F1", "file_name": "MENAGE", "case_count": "3", "var_count": "3"}],
                "variables": [
                    {
                        "file_id": "F1",
                        "name": "sexe",
                        "labl": "Sexe du membre",
                        "var_catgry": [
                            {"value": "1", "labl": "Homme"},
                            {"value": "2", "labl": "Féminin"},
                            {"value": "9", "labl": "NSP"},
                        ],
                    },
                    {"file_id": "F1", "name": "age", "labl": "Âge", "var_catgry": [{"value": "30", "labl": None}]},
                    {"file_id": "F1", "name": "region", "labl": "Région de résidence"},
                ],
            }
        ),
        encoding="utf-8",
    )
    return tmp_path


def test_inventory_opens_nested_archives(survey):
    files = {f.batch: f for f in M.inventory(survey)}
    assert set(files) == {"(extracted) [stata]", "enquete_SAS.zip [sas_xport]", "enquete_CSV.zip [csv]"}
    sas = files["enquete_SAS.zip [sas_xport]"]
    assert sas.path == "enquete_SAS.zip!/interne.zip!/MENAGE.SSP" and sas.rows == 3 and not sas.error
    assert files["(extracted) [stata]"].version and len(files["enquete_CSV.zip [csv]"].variables) == 3
    assert {f.batch for f in M.inventory(survey, archives=False)} == {"(extracted) [stata]"}


def test_richness_and_recommendation(survey):
    dic = M.find_dictionary(survey)
    batches = {x["batch"]: x for x in M.richness(M.inventory(survey), dic)}
    assert (batches["(extracted) [stata]"]["labeled"], batches["(extracted) [stata]"]["with_categories"]) == (2, 1)
    assert (
        batches["enquete_SAS.zip [sas_xport]"]["labeled"],
        batches["enquete_SAS.zip [sas_xport]"]["with_categories"],
    ) == (2, 0)
    assert (batches["enquete_CSV.zip [csv]"]["labeled"], batches["enquete_CSV.zip [csv]"]["categories"]) == (2, 1)
    # a category without a label in the dictionary does not count
    assert (
        batches["DICTIONARY"]["labeled"],
        batches["DICTIONARY"]["with_categories"],
        batches["DICTIONARY"]["categories"],
    ) == (3, 1, 3)
    assert all(batches[x]["complete"] for x in batches)
    r = M.recommend(list(batches.values()))
    assert r["batch"] == "(extracted) [stata]"
    assert "1 more labels" in r["dictionary"] and "1 more categories" in r["dictionary"]


def test_conformance_detects_a_different_variable_name(survey):
    dic = M.find_dictionary(survey)
    dic.files["menage"]["variables"][1].name = "age_"
    (row,) = [x for x in M.compare_to_dictionary(M.inventory(survey, archives=False), dic)]
    assert (row["rows"], row["variables"], row["missing"], row["extra"], row["conformant"]) == (
        3,
        3,
        "age_",
        "age",
        False,
    )
    batches = M.richness(M.inventory(survey, archives=False), dic)
    assert "NO batch is complete" in M.recommend(batches)["reason"]


def test_consolidation_keeps_the_source(survey):
    files = M.inventory(survey, archives=False)
    c = M.consolidate(files, "(extracted) [stata]", M.find_dictionary(survey))
    v = {x["name"]: x for x in c["files"]["menage"]["variables"]}
    assert (v["sexe"]["source_label"], v["region"]["source_label"], v["region"]["label"]) == (
        "file",
        "dictionary",
        "Région de résidence",
    )
    assert v["sexe"]["categories"] == {"1": "Homme", "2": "Femme", "9": "NSP"}  # the file wins on "2"
    assert (v["sexe"]["source_categories"], v["sexe"]["conflicts"], v["age"]["source_categories"]) == (
        "both",
        1,
        "none",
    )
    # nothing the producer publishes is lost
    assert c["study"]["study_desc"]["title_statement"]["idno"] == "XXX_2020_E_v01"
    assert c["files"]["menage"]["dictionary"]["case_count"] == "3"
    assert v["age"]["dictionary"]["var_catgry"] == [{"value": "30", "labl": None}]  # category without a label kept
    assert c["files"]["menage"]["missing_from_batch"] == [] and c["files_missing_from_batch"] == []
    assert c["tally"] == {
        "variables": 3,
        "label_file": 2,
        "label_dictionary": 1,
        "no_label": 0,
        "categories_file": 0,
        "categories_dictionary": 0,
        "categories_both": 1,
        "conflicts": 1,
    }


def test_unreadable_file_reported(tmp_path):
    (tmp_path / "casse.dta").write_bytes(b"pas un fichier stata")
    (f,) = M.inventory(tmp_path)
    assert f.error and f.rows is None


def test_case_collision_identical_values(tmp_path):
    # two columns with the same name once lowercased, strictly identical values
    d = pd.DataFrame({"s07bq03a": [1, 2, 3], "s07Bq03a": [1, 2, 3]})
    pyreadstat.write_dta(d, str(tmp_path / "s07b_me.dta"))
    (f,) = M.inventory(tmp_path)
    assert not f.error
    (c,) = f.case_issues
    assert c["columns"] == "s07bq03a s07Bq03a" and "identical" in c["diagnostic"]


def test_case_collision_different_values(tmp_path):
    # observed on EHCVM Mali 2018 s07b_me_mli2018: differing values, partial fill on one side
    d = pd.DataFrame({"s07bq03a": [1, 2, 3, 4], "s07Bq03a": [1, 99, None, None]})
    pyreadstat.write_dta(d, str(tmp_path / "s07b_me.dta"))
    (f,) = M.inventory(tmp_path)
    assert not f.error
    (c,) = f.case_issues
    assert c["columns"] == "s07bq03a s07Bq03a"
    assert "rows 4" in c["diagnostic"] and "filled 4/2" in c["diagnostic"] and "equal on both 1" in c["diagnostic"]


def test_no_false_positive_without_collision(tmp_path):
    d = pd.DataFrame({"sexe": [1, 2], "age": [30, 41]})
    pyreadstat.write_dta(d, str(tmp_path / "menage.dta"))
    (f,) = M.inventory(tmp_path)
    assert f.case_issues == []


def test_c1_mojibake_detected_with_proposed_page(tmp_path):
    # observed on EHCVM Côte d'Ivoire: 'Viande de bœuf' wrongly decoded as latin1 from cp1252
    mojibake = "Viande de bœuf".encode("cp1252").decode("latin1")
    d = pd.DataFrame({"codpr": [mojibake, "Riz"]})
    pyreadstat.write_dta(d, str(tmp_path / "ehcvm_conso.dta"))
    (f,) = M.inventory(tmp_path)
    assert f.c1 is not None
    assert f.c1["page"] == "cp1252"
    assert f.c1["example_after"] == "Viande de bœuf"
    assert "codpr" in f.c1["columns"]


def test_c1_enbcv_2005_undecidable_never_broken(tmp_path, capsys):
    # ENBCV 2005 budg02 v_203: 'PAR\x9cNTE' would give 'PARœNTE' in cp1252 while the column has 'PARENTE'
    d = pd.DataFrame({"v_203": ["AUTRES  PAR\x9cNTE", "SANS   PARENTE", "CONJOINT"]})
    pyreadstat.write_dta(d, str(tmp_path / "budg02.dta"))
    (f,) = M.inventory(tmp_path)
    assert f.c1["page"] == "indécidable" and f.c1["repairable"] == 0 and f.c1["undecidable"] == 1
    (row,) = f.c1["rows"]
    assert row["decodage_cp1252"] == "AUTRES  PARœNTE" and row["proche"] == "PARENTE"
    output = tmp_path / "output"
    M.main(["diagnose", str(tmp_path), "--output", str(output)])
    assert "indécidable" in capsys.readouterr().out
    detail = (output / "encodage_c1.csv").read_text(encoding="utf-8")
    assert "PARENTE" in detail and "note_cp850" in detail


def test_c1_mojibake_absent_is_a_non_event(tmp_path):
    d = pd.DataFrame({"codpr": ["Riz", "Maïs"]})
    pyreadstat.write_dta(d, str(tmp_path / "menage.dta"))
    (f,) = M.inventory(tmp_path)
    assert f.c1 is None


def test_diagnose_command_reports_c1(tmp_path, capsys):
    mojibake = "ADJAMÉ EST".encode("cp850").decode("latin1")
    d = pd.DataFrame({"naminspe": [mojibake, "ABIDJAN"]})
    pyreadstat.write_dta(d, str(tmp_path / "inspect.dta"))
    output = tmp_path / "output"
    assert M.main(["diagnose", str(tmp_path), "--output", str(output)]) == 0
    out = capsys.readouterr().out
    assert "c1_mojibake" in out and "cp850" in out
    rows = (output / "diagnostic.csv").read_text(encoding="utf-8")
    assert "c1_mojibake" in rows


def test_diagnose_command(tmp_path, capsys):
    d = pd.DataFrame({"s07bq03a": [1, 2, 3, 4], "s07Bq03a": [1, 99, None, None]})
    pyreadstat.write_dta(d, str(tmp_path / "s07b_me.dta"))
    (tmp_path / "casse.dta").write_bytes(b"pas un fichier stata")
    output = tmp_path / "output"
    code = M.main(["diagnose", str(tmp_path), "--output", str(output)])
    out = capsys.readouterr().out
    assert "s07bq03a s07Bq03a" in out and "unreadable 1" in out
    assert code == 1  # at least one unreadable file
    rows = (output / "diagnostic.csv").read_text(encoding="utf-8")
    assert "case" in rows and "unreadable" in rows


def test_command(survey, capsys, tmp_path):
    output = tmp_path / "output"
    assert M.main(["richness", str(survey), "--output", str(output)]) == 0
    assert "recommended batch: (extracted) [stata]" in capsys.readouterr().out
    assert (output / "inventory.csv").exists() and (output / "richness.csv").exists()
    assert M.main(["verify", str(survey), "--exclude", "enquete_*"]) == 0
    assert M.main(["consolidate", str(survey), "--output", str(output)]) == 0
    assert json.loads((output / "metadata.json").read_text(encoding="utf-8"))["tally"]["variables"] == 3


def test_catalog_pages():
    access = M.read_access_page(
        "<h2>Get Microdata <small>(Public use data files)</small></h2><p>Login to access data</p>"
    )
    assert access == {"access": "Public use data files", "login_required": True}
    assert M.read_access_page("<h2>Get Microdata (Direct access)</h2>")["login_required"] is False
    docs = M.read_documents(
        '<a href="/catalog/82/download/15566" title="cot30A.pdf">Questionnaire</a>'
        '<a href="https://x.org/catalog/82/download/15566">bis</a>'
        '<a href="https://x.org/catalog/82/download/15567">autre</a>',
        "https://x.org",
    )
    assert [d["url"] for d in docs] == [
        "https://x.org/catalog/82/download/15566",
        "https://x.org/catalog/82/download/15567",
    ]
    with pytest.raises(ValueError):
        M.discover("https://exemple.org/etude/82")


def test_read_cookie_header_raises_without_creating(tmp_path):
    missing = tmp_path / "cookie.txt"
    with pytest.raises(FileNotFoundError):
        M.read_cookie_header(missing)
    assert not missing.exists()


def test_prepare_collection_creates_lowercase_symlinks(tmp_path):
    survey_dir = tmp_path / "mali" / "ehcvm" / "2021"
    survey_dir.mkdir(parents=True)
    (survey_dir / "s00_me_mli2021.dta").write_bytes(b"x")
    (survey_dir / "S01_ME_MLI2021.DTA").write_bytes(b"y")  # uppercase variant, must still be linked lowercase
    doc = survey_dir / "documentation"
    doc.mkdir()
    (doc / "notes.csv").write_bytes(b"ignored")
    archives = survey_dir / "archives"
    archives.mkdir()
    (archives / "s00_me_mli2021.dta").write_bytes(b"z")  # original archive copy, must not be picked up

    result = M.prepare_collection(survey_dir)
    collection = survey_dir / "collection"
    assert sorted(p.name for p in collection.iterdir()) == ["s00_me_mli2021.dta", "s01_me_mli2021.dta"]
    assert (collection / "s01_me_mli2021.dta").is_symlink()
    assert "[ehcvm_mali]" in result["section"] and "2021 = " in result["section"]


def test_prepare_collection_command(tmp_path, capsys):
    survey_dir = tmp_path / "senegal" / "ehcvm" / "2018"
    survey_dir.mkdir(parents=True)
    (survey_dir / "menage.dta").write_bytes(b"x")
    assert M.main(["prepare-collection", str(survey_dir)]) == 0
    out = capsys.readouterr().out
    assert "collection:" in out and "raw_data.ini" in out and "[ehcvm_senegal]" in out
