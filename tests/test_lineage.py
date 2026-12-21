"""Column lineage: declaration, versioned file (v2, and v1 written by socle.lignage), graph across segments."""

import gzip
import json

import pandas as pd
import pytest

from openfisca_data_manager.lineage import (
    FORMAT,
    VERSION,
    Column,
    Lineage,
    build_graph,
    read_lineage,
)

# Segment 1 (source → files) as written by socle.lignage (version 1, French keys)
V1 = {
    "statuts": {"verifiee": "…"},
    "colonnes": [
        {
            "fichier": "individu",
            "nom": "age",
            "etape": "steps:age",
            "statut": "verifiee",
            "entrees": ["SURVEY.Persons:age"],
            "cibles": [],
        },
        {
            "fichier": "individu",
            "nom": "salaire",
            "etape": "steps:salaire",
            "statut": "arrondi",
            "tolerance": 1e-6,
            "entrees": ["SURVEY.Persons:wage", "individu.01:tmp_wage"],
            "cibles": ["model:salaire_net"],
            "reference": "prep.do:12",
            "motif": "gen wage",
        },
        {
            "fichier": "menage",
            "nom": "loyer",
            "etape": "steps:loyer",
            "statut": "non_verifiee",
            "note": "pas d'oracle",
            "entrees": ["SURVEY.Households:rent", "menage:inconnue"],
            "cibles": ["model:loyer"],
        },
    ],
}

# Segment 2 (files → tables in memory) as written by ceq-tunisie lignage_entrees.colonnes_socle
V1_IN_MEMORY = {
    "colonnes": [
        {
            "fichier": "entrees.individu",
            "nom": "salaire_net",
            "etape": "scenario:build",
            "statut": "non_verifiee",
            "entrees": ["individu:salaire", "option:taux"],
            "cibles": ["model:salaire_net"],
            "note": "[2_impute ; imputee ; options : taux, partage ; remplace la colonne du builder] partage",
        },
        {
            "fichier": "entrees.individu",
            "nom": "commutateur",
            "etape": "scenario:build",
            "statut": "non_verifiee",
            "entrees": ["choix:choix"],
            "cibles": ["model:commutateur"],
            "note": "[calcul ; commutateur] option",
        },
        {
            "fichier": "entrees.menage",
            "nom": "loyers",
            "etape": "scenario:build",
            "statut": "non_verifiee",
            "entrees": ["menage:*"],
            "cibles": [],
            "note": "sans en-tête",
        },
    ]
}


def test_column_checks():
    with pytest.raises(ValueError, match="unknown status"):
        Column("f", "c", "m:f", "verifiee")
    with pytest.raises(ValueError, match="without tolerance"):
        Column("f", "c", "m:f", "rounded")
    with pytest.raises(ValueError, match="without note"):
        Column("f", "c", "m:f", "unverified")
    with pytest.raises(ValueError, match="go together"):
        Column("f", "c", "m:f", "verified", reference="a.do:1")
    with pytest.raises(ValueError, match="says why"):
        Column("f", "c", "m:f", "verified", nature="constant")
    assert Column("f", "c", "m:f", "verified", inputs=["a:b"]).inputs == ("a:b",)


def test_lineage_checks_vocabularies_and_duplicates():
    column = Column("f", "c", "m:f", "verified")
    with pytest.raises(ValueError, match="declared twice"):
        Lineage([column, column])
    with pytest.raises(ValueError, match="unknown phase"):
        Lineage([Column("f", "c", "m:f", "verified", phase="1_observe")])
    assert Lineage([Column("f", "c", "m:f", "verified", phase="1_observe")], phases={"1_observe": "observé"})


def test_read_v1_socle_and_note_header():
    lineage = read_lineage(V1) + read_lineage(V1_IN_MEMORY)
    salaire = lineage.file("individu")["salaire"]
    assert (salaire.status, salaire.reason, salaire.tolerance) == ("rounded", "gen wage", 1e-6)
    net = lineage.file("entrees.individu")["salaire_net"]
    assert (net.phase, net.nature, net.options, net.overrides) == ("2_impute", "imputee", ("taux", "partage"), True)
    assert net.note == "partage"
    switch = lineage.file("entrees.individu")["commutateur"]
    assert (switch.phase, switch.nature) == ("calcul", "commutateur")
    assert lineage.file("entrees.menage")["loyers"].phase == ""
    assert "2_impute" in lineage.phases


def test_round_trip_v2(tmp_path):
    lineage = read_lineage(V1) + read_lineage(V1_IN_MEMORY)
    path = tmp_path / "lignage.json.gz"
    lineage.write(path)
    data = json.loads(gzip.decompress(path.read_bytes()))
    assert (data["format"], data["version"]) == (FORMAT, VERSION)
    assert "statut" not in data["columns"][0]
    again = read_lineage(path)
    assert again.columns == lineage.columns
    assert again.phases == lineage.phases
    assert read_lineage(lineage.to_json()).columns == lineage.columns
    with pytest.raises(ValueError, match="newer"):
        read_lineage({**data, "version": VERSION + 1})
    with pytest.raises(ValueError, match="not a lineage"):
        read_lineage({"x": 1})


def test_graph_resolves_across_segments():
    graph = build_graph(read_lineage(V1) + read_lineage(V1_IN_MEMORY))
    net = "c:entrees.individu:salaire_net"
    assert "c:individu:salaire" in graph.upstream(net)
    assert graph.sources_of(net) == {"s:SURVEY.Persons:wage"}
    assert "i:individu.01:tmp_wage" in graph.upstream(net)
    assert "r:option:taux" in graph.upstream(net)
    assert "t:model:salaire_net" in graph.downstream("s:SURVEY.Persons:wage")
    assert graph.unresolved == [("menage:loyer", "menage:inconnue")]
    assert "c:menage:loyer" in graph.upstream("c:entrees.menage:loyers")  # joker menage:*
    assert graph.without_source() == []


def test_graph_reports_undeclared_sources_and_columns_without_source():
    lineage = Lineage(
        [
            Column("f", "a", "m:f", "verified", inputs=("RAW.t:x", "OTHER.t:y"), targets=("model:a",)),
            Column("f", "b", "m:f", "verified", inputs=("parameter:p",), targets=("model:b",)),
            Column("f", "c", "m:f", "verified", inputs=("parameter:p",), targets=("model:c",), nature="switch"),
        ],
        sources=("RAW.t",),
    )
    graph = build_graph(lineage)
    assert graph.undeclared_sources == [("f:a", "OTHER.t:y")]
    assert graph.without_source() == ["c:f:b"]


def test_compare_per_status():
    lineage = read_lineage(V1)
    expected = pd.DataFrame({"id": [1, 2], "age": [30, 40], "salaire": [100.0, 200.0]})
    obtained = pd.DataFrame({"id": [2, 1], "age": [41, 30], "salaire": [200.0 * (1 + 1e-9), 100.0]})
    assert lineage.compare("individu", expected, obtained, ["id"]) == {"age": "1 different rows (status verified)"}
