# Injectors: one (country, survey, year) triple

An injector reads the files of a household survey **as distributed by the producer** and returns the inputs of the
model of **one** country. There is no pivot format between countries: what is shared is the shape of the contract and
the tooling of `openfisca_data_manager.injection`. This package carries no survey code.

## Contract

Inputs: the files under a root folder (`~/data/<country>/<producer>/<survey>-<year>/`), read only, listed by
`Injector.input_files()`. An absent file raises `MissingInputError` (no silent fallback).

Outputs (`Injection`):

1. `entities`: one table per entity of the country model, with the names of its entities and variables, identifiers,
   roles and the **original** weights (no calibration);
2. `expenditures`: household × item in the **original** nomenclature of the survey, annualised amount
   (`EXPENDITURES`: `household_id`, `item`, `amount`; optional quantity, unit, acquisition mode);
3. `incomes`: the status of each income variable, `observed` (source column), `derived` (formula) or `to_rebuild`
   (absent from the survey; rebuilt by the study, downstream);
4. `record`, filled by `Injector.run()`: SHA-256 of the inputs, versions, observed schemas, quirks. Column lineage
   stays with `openfisca_data_manager.lineage`.

The item → tax regime table (VAT, excise, subsidy) belongs to the (survey nomenclature × country law) pair: it lives
next to the injector, not here.

## Writing an injector

```python
from openfisca_data_manager.injection import ColumnSpec, Income, Injection, Injector


class Encdm2014(Injector):
    country, survey, year, model, version = "morocco", "encdm", 2014, "openfisca-morocco", "1"

    def input_files(self):            # logical name -> path under root
        ...

    def input_schemas(self):          # columns READ in each input file (for the synthetic sample)
        ...

    def output_schemas(self):         # entity -> columns returned (+ "expenditures")
        ...

    def read(self) -> Injection:
        ...
```

Declare it in the study package:

```toml
[project.entry-points."openfisca_data_manager.injectors"]
"morocco:encdm:2014" = "ceq_maroc.data.encdm_2014:Encdm2014"
```

and load it with `load_injector("morocco:encdm:2014")(root).run()`.

## Tests

- Without data, in CI: `write_synthetic_sample(injector, tmp_path)` writes every input file with the names of the
  survey and a few seeded rows (schemas from `input_schemas()`, possibly built from the published dictionary with
  `schema_from_variables`); `injector.run()` must then pass the contract. It refuses to write over an existing file.
- On data, outside CI and under a memory cap: the **published totals** of the producer (households, population, mean
  expenditure per item or per head, official welfare aggregate), conservation (sum of items = total), and equality to
  an oracle when one exists.
