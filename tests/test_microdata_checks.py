"""Model-free checks on survey values: categories, sentinels, keys and merges."""

import pandas as pd
import pytest

pyreadstat = pytest.importorskip("pyreadstat")

from openfisca_data_manager.microdata import checks, core  # noqa: E402


def write_toy(folder):
    """Households (unique key) and individuals: a 99 sentinel, a code outside categories, an orphan."""
    folder.mkdir(parents=True, exist_ok=True)
    households = pd.DataFrame({"hid": [1, 2, 3], "region": [1, 2, 9], "empty": [None, None, None]})
    pyreadstat.write_dta(
        households,
        str(folder / "households.dta"),
        column_labels=["Household", "Region", "Empty"],
        variable_value_labels={"region": {1: "North", 2: "South"}},
    )
    n = 60
    individuals = pd.DataFrame(
        {
            "hh_id": [1 + i % 3 for i in range(n - 1)] + [7],  # household 7 does not exist
            "rank": list(range(n)),
            "month": [1 + i % 12 for i in range(n - 12)] + [99] * 12,
        }
    )
    pyreadstat.write_dta(individuals, str(folder / "individuals.dta"), column_labels=["Household", "Rank", "Month"])
    return folder


def test_values_and_declared_keys(tmp_path):
    folder = write_toy(tmp_path / "raw")
    files = core.inventory(folder, archives=False)
    found, tables, skipped = checks.check_files(
        folder,
        files,
        {"households": ("hid",), "individuals": ("hh_id",)},
        (checks.Link("individuals", "households", (("hh_id", "hid"),)),),
    )
    c = pd.DataFrame(found)
    assert set(tables) == {"households", "individuals"} and skipped == []
    s = c[c["check"] == "sentinel"].iloc[0]
    assert (s["file"], s["column"]) == ("individuals", "month") and s["finding"].startswith("99 ")
    assert c[c["check"] == "outside_categories"].iloc[0]["detail"] == "9"
    assert "empty" in c[c["check"] == "empty"].iloc[0]["column"]
    keys = c[c["check"] == "key"].set_index("file")["severity"]
    assert keys["households"] == "info" and keys["individuals"] == "error"
    link = c[c["check"] == "link"].iloc[0]
    assert link["severity"] == "error" and link["detail"].startswith("1 rows of individuals without parent out of 60")


def test_max_bytes_reported(tmp_path):
    folder = write_toy(tmp_path / "raw")
    found, tables, skipped = checks.check_files(folder, core.inventory(folder, archives=False), max_bytes=10)
    assert tables == {} and len(skipped) == 2 and {f["check"] for f in found} == {"skipped"}


def test_candidates_composite_key_and_one_parent():
    """EHCVM: (grappe, menage) unique in several household-level files; the individuals' parent is the file with
    the most rows (the roster); a link with no match is discarded."""
    menage = pd.DataFrame({"grappe": [1, 1, 2], "menage": [1, 2, 1], "a": [0, 0, 0]})
    section = pd.DataFrame({"grappe": [1, 1, 2], "menage": [1, 2, 1]})
    roster = pd.DataFrame({"grappe": [1, 1, 1, 2], "menage": [1, 1, 2, 1], "membres__id": [1, 2, 1, 1]})
    health = pd.DataFrame({"grappe": [1, 1], "menage": [1, 2], "membres__id": [1, 1], "b": [1, 2]})
    c = pd.DataFrame(checks.candidates({"menage": menage, "section": section, "roster": roster, "health": health}))
    keys = c[c["check"] == "candidate_key"].set_index("column")["file"]
    assert keys["grappe menage"] == "menage" and keys["grappe menage membres__id"] == "roster"
    assert {"health → roster", "section → menage"} <= set(c[c["check"] == "candidate_link"]["file"])


def test_candidate_link_close_names_and_discarded():
    tables = {"m": pd.DataFrame({"identif_menage": [1, 2]}), "c": pd.DataFrame({"identifmenage": [1, 1, 2, 3]})}
    c = pd.DataFrame(checks.candidates(tables))
    link = c[c["check"] == "candidate_link"].iloc[0]
    assert link["column"] == "identifmenage=identif_menage" and link["severity"] == "error"
    far = {"m": pd.DataFrame({"code": [1, 2]}), "c": pd.DataFrame({"code": [5, 6, 7, 8]})}
    link = pd.DataFrame(checks.candidates(far)).query("check == 'candidate_link'").iloc[0]
    assert link["severity"] == "info" and link["finding"].startswith("discarded link")


def test_incompatible_types():
    tables = {"p": pd.DataFrame({"k": [1, 2]}), "c": pd.DataFrame({"k": ["1", "2"]})}
    found = checks.check_link(checks.Link("c", "p", (("k", "k"),)), tables)
    assert found[0]["finding"] == "incompatible types"


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ([1, 2, 3] * 20 + [99] * 10, [99.0]),  # isolated peak
        ([97, 98, 99] * 20, []),  # 99 in continuity, not more frequent than its neighbour
        ([5] * 50 + [-1] * 10, [-1.0]),
        ([5] * 50 + [-9999999] * 10, [-9999999.0]),  # negative all-9 codes of any length
        ([1, 2, 3] * 300 + [-999999999], [-999999999.0]),  # Survey Solutions: reported even once
        ([1, 2, -999999999], [-999999999.0]),  # ... and in a short column
        ([-999999999] * 20, [-999999999.0]),  # an unused roster slot: once, not as both maximum and minimum
        ([1, 2, 3] * 300 + [-99], []),  # an ordinary candidate still needs a peak
    ],
)
def test_sentinels(values, expected):
    assert [v for v, _, _ in checks.sentinels(pd.Series(values), {})] == expected


def test_sentinel_documented_by_a_category():
    assert checks.sentinels(pd.Series([1, 2, 3] * 20 + [99] * 10), {99: "Not stated"}) == []


def test_survey_solutions_missing_in_member_numbers():
    """EHCVM 2018 Senegal: a roster member number (`s01q23`, mother's line) left at -999999999 a few times."""
    df = pd.DataFrame({"s01q23": [1.0, 2.0, None] * 100 + [-999999999.0] * 3})
    found = checks.value_checks("s01_me", df, {})
    assert [(x["check"], x["column"], x["finding"]) for x in found] == [
        ("sentinel", "s01q23", "-1e+09 probable missing-value code")
    ]


def test_quantity_with_special_codes_is_not_categorical():
    df = pd.DataFrame({"quantity": [0.5, 1.5, 2.25, 3.0, 99.0], "code": [1, 2, 2, 1, 7]})
    cats = {"quantity": {99: "Don't know"}, "code": {1: "Yes", 2: "No"}}
    c = pd.DataFrame(checks.value_checks("f", df, cats))
    assert list(c["check"]) == ["outside_categories"] and c.iloc[0]["column"] == "code"


def test_integer_column_with_missing_values_is_read_as_numbers(tmp_path):
    """pyreadstat reads a Stata integer column holding missing values as `object`: converted, its sentinel found."""
    amount = pd.Series([None] * 30 + [1000 + 10 * i for i in range(40)] + [9999] * 30, dtype="Int32")
    text = pd.Series(["a", "1"] * 50)
    path = tmp_path / "f.dta"
    pyreadstat.write_dta(pd.DataFrame({"amount": amount, "text": text}), str(path))
    df, _ = checks.read_values(path, "stata")
    assert pd.api.types.is_float_dtype(df["amount"]) and df["text"].dtype == object
    found = checks.value_checks("f", df, {})
    assert [(x["check"], x["column"]) for x in found] == [("sentinel", "amount")]


def test_cli_check(tmp_path, capsys):
    folder = write_toy(tmp_path / "raw")
    out = tmp_path / "out"
    assert (
        core.main(
            [
                "check",
                str(folder),
                "--no-archives",
                "--output",
                str(out),
                "--key",
                "households=hid",
                "--link",
                "individuals:households:hh_id=hid",
            ]
        )
        == 0
    )
    printed = capsys.readouterr().out
    assert "sentinel" in printed and "outside_categories" in printed
    assert "without parent" in (out / "checks.csv").read_text()
