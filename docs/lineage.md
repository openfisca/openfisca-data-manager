# Column lineage

`openfisca_data_manager.lineage` declares where each column of the prepared data comes from and which model variables
it feeds, and reads it back as a graph. It needs no model: the join with a tax-benefit system (columns → variables →
aggregates) is done by openfisca-policy.

```python
from openfisca_data_manager.lineage import Column, Lineage, build_graph, read_lineage

segment_1 = read_lineage("dataset/lignage.json.gz")   # source → files (version 1 or 2)
segment_2 = Lineage([
    Column("entrees.individu", "salaire", "scenario:build", "unverified",
           inputs=("individu:salaire_brut", "option:taux"), targets=("model:salaire",),
           phase="imputed", nature="imputed", note="income sharing"),
])
graph = build_graph(segment_1 + segment_2)
graph.sources_of("c:entrees.individu:salaire")       # {'s:SURVEY.Persons:wage', ...}
graph.unresolved                                       # [(column, reference), ...]
(segment_1 + segment_2).write("lineage.json.gz")       # version 2
```

## Column

| field | meaning |
|---|---|
| `file`, `name` | produced file (or table in memory) and column; unique together |
| `step` | `"module:function"` that writes it last |
| `status` | `verified`, `rounded` (needs `tolerance`), `conditional` (needs `condition`), `unverified` (needs `note`) |
| `inputs` | references read (below) |
| `targets` | `"model:variable"` fed |
| `phase` | place in the chain of the base year (vocabulary of the lineage, default `PHASES`) |
| `nature` | how it is obtained (vocabulary of the lineage, default `NATURES`); `constant`, `imputed`, `calibrated` need a `note` |
| `options` | scenario options that change the column (measured) |
| `overrides` | replaces a column of the same name written upstream |
| `reference`, `reason` | `script:line` of a ported script and the text expected at that line |

## References

A reference `prefix:name` is resolved against all the columns of the lineage: `file:name` (a column), `file.NN:name`
(the same column after step `NN`, or an intermediate column if not declared), `file:*` (all the columns of a file),
`parameter:`/`choice:`/`option:` (settings), any other prefix (a raw source; `Lineage.sources` lists the expected
ones). A known file whose column is absent is reported as unresolved.

## File

Version 2: `{"format": "openfisca-lineage", "version": 2, "statuses", "phases", "natures", "sources", "columns"}`,
fields at their default omitted. `read_lineage` also reads version 1, the JSON written by `socle.lignage`
(`{"statuts", "colonnes"}`, French keys).
