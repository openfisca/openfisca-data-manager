"""Graph of the variables of a preparation (decorator ``variable``, ``VariableGraph``), ``Lineage.check_steps`` and
``Lineage.to_markdown``, on synthetic functions."""

import sys
import textwrap

import pandas as pd
import pytest

from openfisca_data_manager.lineage import (
    MARKDOWN_LABELS_FR,
    Column,
    Lineage,
    VariableGraph,
    is_variable,
    variable,
)


@variable
def wage(raw_wage, rate):
    return raw_wage * rate


@variable
def bonus(wage):
    return wage * 0.1


@variable
def income(wage, bonus, pension, factor=2):
    return wage + bonus + pension


@variable
def log_income(income):
    return income.map(lambda x: x + 0.5)


@variable
def total(log_income, household):
    return log_income.sum() + household


FUNCTIONS = (wage, bonus, income, log_income, total)


def graph():
    return VariableGraph(*FUNCTIONS)


def test_nodes_inputs_and_order():
    g = graph()
    assert is_variable(wage)
    assert g.nodes["income"].dependencies == ("wage", "bonus", "pension")  # default value = constant
    assert g.nodes["wage"].step.endswith(":wage")
    assert g.inputs() == ["raw_wage", "rate", "pension", "household"]
    assert g.inputs_of("income") == ["raw_wage", "rate", "pension"]
    assert g.order(["income"]) == ["wage", "bonus", "income"]
    assert g.dependents("wage") == ["bonus", "income"]
    assert g.layers() == {
        "raw_wage": 0,
        "rate": 0,
        "pension": 0,
        "household": 0,
        "wage": 1,
        "bonus": 2,
        "income": 3,
        "log_income": 4,
        "total": 5,
    }
    with pytest.raises(KeyError, match="unknown variable"):
        g.order(["nothing"])


def test_refuses_duplicates_and_cycles():
    with pytest.raises(ValueError, match="defined twice"):
        VariableGraph(wage, wage)

    @variable
    def a(b):
        return b

    @variable
    def b(a):
        return a

    with pytest.raises(ValueError, match="cycle: a -> b -> a"):
        VariableGraph(a, b)


def test_compute_with_cache():
    g = graph()
    inputs = pd.DataFrame({"raw_wage": [10.0, 20.0], "rate": [1.0, 0.5], "pension": [1.0, 0.0]})
    values = g.compute(["income"], inputs)
    assert values["income"].tolist() == [10 + 1 + 1, 10 + 1 + 0]
    assert set(values) == {"raw_wage", "rate", "pension", "wage", "bonus", "income"}
    # an imposed value is not recomputed
    values = g.compute(["income"], inputs, cache={"wage": pd.Series([0.0, 0.0])})
    assert values["income"].tolist() == [1.0, 0.0]
    # a target that is an input is taken from the inputs
    assert g.compute(["rate"], inputs)["rate"] is not None
    with pytest.raises(KeyError, match="input household"):
        g.compute(["total"], inputs)


def test_upstream_downstream_and_views():
    g = graph()
    assert g.upstream(["income"]) == {"income", "wage", "bonus", "pension", "raw_wage", "rate"}
    assert g.upstream(["income"], without=["bonus"]) == {"income", "wage", "pension", "raw_wage", "rate"}
    assert g.downstream(["bonus"]) == {"bonus", "income", "log_income", "total"}
    assert ("wage", "income") in g.edges()
    assert ("wage", "income") not in g.transitive_reduction()  # implied by wage -> bonus -> income
    assert ("pension", "income") in g.transitive_reduction()
    assert g.to_mermaid(["log_income"]) == (
        "flowchart LR\n"
        "  pension[/pension/]\n"
        "  rate[/rate/]\n"
        "  raw_wage[/raw_wage/]\n"
        "  raw_wage --> wage\n"
        "  rate --> wage\n"
        "  wage --> bonus\n"
        "  bonus --> income\n"
        "  pension --> income\n"
        "  income --> log_income\n"
    )
    contracted = g.to_mermaid(["total"], contract=True)
    assert "  wage -->|bonus| income\n" in contracted
    assert "  income -->|log_income| total\n" in contracted
    assert "  log_income --> total\n" in g.to_mermaid(["total"], contract=True, keep=["log_income"])
    assert g.to_mermaid(["income"], compact=False).count("-->") == 6


def test_describe_explain_and_first_divergences():
    g = graph()
    assert g.describe("pension") == "pension: input; read by income"
    text = g.describe("income", without=["bonus"])
    assert "depends on: wage, bonus, pension" in text
    assert "raw inputs: pension, rate, raw_wage" in text
    assert "out of view: bonus" in text
    inputs = pd.DataFrame({"raw_wage": [10.0], "rate": [1.0], "pension": [1.0]})
    values = g.compute(["income"], inputs)
    explained = g.explain(values, "income", 0)
    assert "      income = 12.0  [<- wage, bonus, pension]" in explained
    assert "raw_wage = 10.0  [input]" in explained
    oracle = dict(values, bonus=pd.Series([2.0]), income=pd.Series([13.0]))
    assert g.first_divergences(values, oracle, lambda a, b: a.equals(b)) == ["bonus"]


MODULE = """
from openfisca_data_manager.lineage import variable

@variable
def wage(raw_wage, rate):
    return raw_wage * rate

@variable
def income(wage, pension):
    return wage + pension

def plain(table):
    return table["salary"] * 2
"""


def test_check_steps(tmp_path, monkeypatch):
    (tmp_path / "prep_steps_for_test.py").write_text(textwrap.dedent(MODULE))
    monkeypatch.syspath_prepend(str(tmp_path))
    good = Lineage(
        [
            Column(
                "persons",
                "income",
                "prep_steps_for_test:income",
                "verified",
                inputs=("SURVEY:raw_wage", "SURVEY:rate", "SURVEY:pension"),
            ),
            Column("persons", "plain", "prep_steps_for_test:plain", "verified", inputs=("SURVEY:salary",)),
        ]
    )
    assert good.check_steps() == []
    bad = Lineage(
        [
            Column(
                "persons",
                "income",
                "prep_steps_for_test:income",
                "verified",
                inputs=("SURVEY:raw_wage", "SURVEY:other"),
            ),
            Column("persons", "plain", "prep_steps_for_test:plain", "verified", inputs=("SURVEY:bonus",)),
            Column("persons", "gone", "prep_steps_for_test:gone", "verified"),
        ]
    )
    assert bad.check_steps() == [
        "income: declared inputs != upstream slice of prep_steps_for_test:income "
        "(extra: ['other'], missing: ['pension', 'rate'])",
        "plain: bonus absent from the code of prep_steps_for_test:plain",
        "gone: step not found prep_steps_for_test:gone",
    ]
    sys.modules.pop("prep_steps_for_test", None)


def test_to_markdown():
    lineage = Lineage(
        [
            Column(
                "persons",
                "wage",
                "m:wage",
                "rounded",
                inputs=("S:w",),
                targets=("model:wage",),
                tolerance=1e-6,
                reference="prep.do:3",
                reason="gen wage",
            ),
            Column("persons", "rent", "m:rent", "unverified", note="no oracle"),
            Column("households", "size", "m:size", "verified", absolute_tolerance=True, tolerance=0.5),
        ]
    )
    text = lineage.to_markdown("Lineage")
    assert text.startswith("# Lineage\n\nStatuses: `verified` = ")
    assert "## households\n\nverified: 1.\n\n| column | status |" in text
    assert "| `wage` | rounded | S:w | `m:wage` | model:wage | prep.do:3 | relative tolerance 1e-06 |" in text
    assert "| `rent` | unverified |  | `m:rent` | (not read) |  | no oracle |" in text
    assert "absolute tolerance 0.5" in text
    fr = lineage.to_markdown("Lignage", labels=MARKDOWN_LABELS_FR)
    assert "Statuts : " in fr and "rounded : 1, unverified : 1." in fr
    assert (
        "| colonne | statut | entrées | étape | cibles | script de départ | précision |\n|---|---|---|---|---|---|---|"
        in fr
    )
    assert "(non lue)" in fr and "tolérance relative 1e-06" in fr
