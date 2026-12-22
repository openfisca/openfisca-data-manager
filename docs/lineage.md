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

## Graph of the variables of a preparation

A preparation step written as one function per variable (the function computes the variable that bears its name from
the variables named by its parameters) gives its dependency graph for free:

```python
import sys
from openfisca_data_manager.lineage import VariableGraph, variable

@variable
def wage(raw_wage, rate):           # raw_wage, rate: inputs (computed by no function)
    return raw_wage * rate

@variable
def income(wage, pension, factor=2):  # factor: constant (default value), not a dependency
    return wage + pension

GRAPH = VariableGraph(sys.modules[__name__])
values = GRAPH.compute(["income"], survey_table)  # cache: every intermediate variable
GRAPH.inputs_of("income")                          # ['raw_wage', 'rate', 'pension']
GRAPH.upstream(["income"]), GRAPH.downstream(["wage"])
print(GRAPH.to_mermaid(["income"], contract=True))
print(GRAPH.describe("income"))
GRAPH.first_divergences(values, oracle_values, equal)  # where a gap to an oracle is born
```

`compute` keeps the order of operations of each function (no reordering). A `cache` passed to `compute` imposes values
(e.g. taken from the oracle to isolate a step). `Lineage.check_steps()` checks that the inputs declared for a column
whose `step` is a `variable` are exactly the inputs of its upstream slice (and, for any other step, that each declared
input name appears in its code). `Lineage.to_markdown(title, labels=MARKDOWN_LABELS_FR)` renders a `LINEAGE.md`.

## Existing conversion (recovery)

`Conversion(name, command, sources, outputs)` declares an existing conversion (do-files, script) without running it:
`Conversion.lineage()` reads the output headers and returns a segment whose columns have no traced inputs (note
`not traced (R1)`); its outputs are the oracle of a port (`Lineage.compare`).

## Tracing existing do-files (recovery)

`trace_do_files(paths, macros=…, sources=…, outputs=…, source_columns=…)` reads Stata do-files without running
Stata: a symbolic state maps each column in memory to the references it depends on; `use`, `merge`, `append`,
`collapse`, `save`, `preserve`/`restore`, tempfiles and `do` move columns between files. The result is a `Lineage` of
the saved files and the lines not traced (a finding, not an error):

```python
from openfisca_data_manager.lineage.stata import trace_do_files

trace = trace_do_files(
    "2.DoFiles/00_Master.do",
    macros={"path": "/data/project", "Year": "2021"},          # overrides the global assignments
    sources={"EBNCV2021_Individuals": "ENBCV.Individuals"},     # input file → reference prefix
    outputs={"persons": "Persons_full.dta"},                    # logical file → saved file
    source_columns={"ENBCV.Individuals": [...]},                # headers, to expand wildcards
)
trace.lineage.file("persons")["total"].inputs   # ("ENBCV.Individuals:pension", "ENBCV.Individuals:wage")
trace.untraced                                   # Untraced(file, line, command, reason, columns)
```

Traced subset: `gen`, `replace`, `egen`, `clonevar`, `rename`, `drop`/`keep` (a row filter goes to `condition`),
`recode`, `destring`/`tostring`, `decode`/`encode`, `mvencode`, `collapse`, World Bank `groupfunction … norestore`,
`import excel|delimited`, `local`/`global`, `foreach`/`forvalues`, `tempfile`, program `if`/`else` (decided when the
condition compares literals after macro expansion, otherwise every branch is traced and the line reported), `by`/
`bysort`, `quietly`/`capture`/`noisily`. Commands without effect on columns (`label`, `tab`, `putexcel`…) are
skipped; other commands that create columns through a `gen*()` option are approximated (the new columns depend on
the current columns the command names) and reported.

Macros computed from the data (`levelsof …, local(x)`, `= _N`, `= var[i]`, stored results `r(…)`, and the names built
from them, such as `global `var' = `var'[1]` over the columns of a parameter workbook) cannot be known without running
Stata: the definition is reported once (`macro from data: x`), their uses are not reported as unresolved, a loop over
such values traces its body once (`loop over values from data`), and a column whose name depends on them is reported
(`column name from data`, with the name pattern) instead of being written. A macro name built from the data (`*`) makes
every unknown macro of that shape count as from the data. `rename` with matching `*`/`?` wildcards is traced.

Columns read from another saved file stay references to it (`persons:total`), so `build_graph` follows the chain
file by file.
