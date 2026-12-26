"""Contract test of the injection mechanics on a fake injector fed by a synthetic sample (no survey data)."""

from pathlib import Path

import pandas as pd
import pytest

from openfisca_data_manager.injection import (
    ColumnSpec,
    ContractError,
    Income,
    Injection,
    Injector,
    MissingInputError,
    check_frame,
    load_injector,
    schema_from_variables,
    synthetic_frame,
    write_synthetic_sample,
)
from openfisca_data_manager.microdata.core import Variable

HOUSEHOLDS = 4


class FakeInjector(Injector):
    """Fake survey: a household file, a person file and an expenditure file, in CSV."""

    country = "nowhere"
    survey = "fake"
    year = 2014
    model = "openfisca-nowhere"
    version = "1"

    def input_files(self):
        return {"households": "menages.csv", "persons": "individus.csv", "expenditures": "depenses.csv"}

    def input_schemas(self):
        return {
            "households": {
                "id_men": ColumnSpec("identifier", "integer"),
                "poids": ColumnSpec("weight", "number", min=1),
            },
            "persons": {
                "id_men": ColumnSpec("identifier", "integer"),
                "age": ColumnSpec("age", "integer", min=0, max=99),
                "salaire": ColumnSpec("currency_per_month", "number", True, 0, 20000),
            },
            "expenditures": {
                "id_men": ColumnSpec("identifier", "integer"),
                "poste": ColumnSpec("code", "integer", min=1, max=303),
                "montant": ColumnSpec("currency_per_year", "number", min=0, max=5000),
            },
        }

    def output_schemas(self):
        return {
            "household": {
                "household_id": ColumnSpec("identifier", "integer", min=1),
                "household_weight": ColumnSpec("weight", "number", min=0),
            },
            "person": {
                "household_id": ColumnSpec("identifier", "integer", min=1),
                "age": ColumnSpec("age", "integer", min=0),
                "salaire_net": ColumnSpec("currency_per_month", "number", True, 0),
            },
            "expenditures": {"quantity": ColumnSpec("quantity", "number", True, 0)},
        }

    def household_entity(self):
        return "household"

    def read(self):
        households = pd.read_csv(self.root / "menages.csv")
        persons = pd.read_csv(self.root / "individus.csv")
        spending = pd.read_csv(self.root / "depenses.csv")
        return Injection(
            entities={
                "household": pd.DataFrame({"household_id": households.id_men, "household_weight": households.poids}),
                "person": pd.DataFrame(
                    {"household_id": persons.id_men, "age": persons.age, "salaire_net": persons.salaire}
                ),
            },
            expenditures=pd.DataFrame(
                {
                    "household_id": spending.id_men.astype(float),
                    "item": spending.poste.astype(str),
                    "amount": spending.montant,
                    "quantity": float("nan"),
                }
            ),
            incomes=[
                Income("salaire_net", "observed", "individus.salaire"),
                Income("revenu_agricole", "to_rebuild", note="not collected"),
            ],
            quirks=["fake survey"],
        )


@pytest.fixture
def sample(tmp_path) -> Path:
    injector = FakeInjector(tmp_path)
    write_synthetic_sample(
        injector, rows={"households": HOUSEHOLDS, "persons": 10, "expenditures": 12}, distinct={"id_men": HOUSEHOLDS}
    )
    return tmp_path


def test_contract_on_synthetic_sample(sample):
    injection = FakeInjector(sample).run()
    assert set(injection.entities) == {"household", "person"}
    assert len(injection.entities["household"]) == HOUSEHOLDS
    record = injection.record
    assert record["injector"] == "nowhere:fake:2014"
    assert set(record["inputs"]) == {"households", "persons", "expenditures"}
    assert all(len(v["sha256"]) == 64 for v in record["inputs"].values())
    assert record["tables"]["expenditures"]["rows"] == 12
    assert record["incomes"][1]["status"] == "to_rebuild"
    assert record["quirks"] == ["fake survey"]


def test_missing_input_is_an_error(tmp_path):
    with pytest.raises(MissingInputError, match="households"):
        FakeInjector(tmp_path).run()


def test_breach_is_an_error(sample):
    class Broken(FakeInjector):
        def read(self):
            injection = super().read()
            injection.entities["person"] = injection.entities["person"].drop(columns="age")
            injection.expenditures.loc[0, "amount"] = -1
            injection.expenditures.loc[1, "household_id"] = 999
            injection.entities["extra"] = pd.DataFrame()
            return injection

    with pytest.raises(ContractError) as error:
        Broken(sample).run()
    message = str(error.value)
    assert "person: required column missing: age" in message
    assert "expenditures.amount: minimum -1.0 below the bound 0" in message
    assert "1 household_id absent from the household entity" in message
    assert "entity extra: returned but not declared" in message


def test_sample_never_overwrites(sample):
    with pytest.raises(FileExistsError):
        write_synthetic_sample(FakeInjector(sample))


def test_income_status_rules():
    with pytest.raises(ValueError, match="cites its source"):
        Income("x", "observed")
    with pytest.raises(ValueError, match="no source"):
        Income("x", "to_rebuild", "col")
    with pytest.raises(ValueError, match="unknown status"):
        Income("x", "guessed", "col")


def test_check_frame_kinds_and_missing():
    schema = {"a": ColumnSpec("code", "integer"), "b": ColumnSpec("x", "number"), "c": ColumnSpec("x", "text")}
    frame = pd.DataFrame({"a": [1.5, 2.0], "b": [1, None], "c": ["u", "v"]})
    problems = check_frame(frame, schema, "t")
    assert problems == ["t.a: dtype float64 (number), expected integer", "t.b: 1 missing values, none allowed"]


def test_synthetic_frame_respects_schema():
    schema = {
        "id": ColumnSpec("identifier", "number", min=1),
        "code": ColumnSpec("code", "integer", min=1, max=9),
        "amount": ColumnSpec("currency_per_year", "number", min=0, max=10),
        "label": ColumnSpec("label", "text"),
        "when": ColumnSpec("date", "date"),
    }
    frame = synthetic_frame(schema, rows=7, seed=3)
    assert check_frame(frame, schema, "t") == []
    assert frame["id"].tolist() == [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0]


def test_schema_from_dictionary_variables():
    schema = schema_from_variables(
        [Variable("milieu", "urban or rural", {"1": "urban", "2": "rural"}), Variable("dep", "expenditure")],
        units={"dep": "currency_per_year"},
    )
    assert schema["milieu"] == ColumnSpec("code", "integer", True, 1.0, 2.0, "urban or rural")
    assert schema["dep"].unit == "currency_per_year" and schema["dep"].kind == "number"


def test_unknown_injector_key():
    with pytest.raises(KeyError, match="no injector"):
        load_injector("nowhere:fake:2014")
