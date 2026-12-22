"""Tracing the lineage of Stata do-files (recovery mode R2), on small do-files written for the test."""

from textwrap import dedent

from openfisca_data_manager.lineage import build_graph
from openfisca_data_manager.lineage.stata import trace_do_files

MASTER = r"""
global path "C:\Users\someone\project"
global raw "${path}/raw/"
global oth "${path}/oth/"
global Year 2021
do "${path}/do/prep/1_persons.do"
do "${path}/do/prep/2_households.do"
"""

PERSONS = r"""
* persons from the survey
use "${raw}Survey_Individuals.dta", clear  // 100 obs
/* block
   comment */
gen age2 = age^2 if age >= 0
replace age2 = 0 if missing(age2)
clonevar sex = sexe
rename (v050 v052) (member relation)
bys hhid: egen hsize = count(member)
drop if relation == 8
local incomes wage pension
foreach v of local incomes {
    gen `v'_y = `v' * 12
}
forvalues i = 1/2 {
    gen dummy`i' = (age > `i' * 10)
}
egen double total = rowtotal(wage_y pension_y)
if $Year == 2021 {
    gen uprate = total * 1.05
}
else {
    gen uprate = total
}
tempfile pers
save `pers'
use "${raw}Survey_Household.dta", clear
keep hhid region weight
merge 1:m hhid using `pers', nogen keepusing(total hsize sex)
qui {
    gen w_total = total * weight ///
        + 0
}
costpush total, gen(indirect)
local suffix_2021 sfx
gen nested = `suffix_${Year}'_x + 0
gen sfx_x = region
save "${oth}Persons_full.dta", replace
"""

HOUSEHOLDS = r"""
use "${oth}Persons_full.dta", clear
collapse (sum) income=total (max) hsize, by(hhid)
save "${oth}Households.dta", replace
"""


def _write(tmp_path):
    prep = tmp_path / "do" / "prep"
    prep.mkdir(parents=True)
    (tmp_path / "do" / "00_Master.do").write_text(dedent(MASTER))
    (prep / "1_persons.do").write_text(dedent(PERSONS))
    (prep / "2_households.do").write_text(dedent(HOUSEHOLDS))
    return tmp_path / "do" / "00_Master.do"


def _trace(tmp_path):
    return trace_do_files(
        _write(tmp_path),
        sources={"Survey_Individuals.dta": "ENQ.Ind", "Survey_Household": "ENQ.Men"},
        outputs={"persons": "Persons_full.dta", "households": "Households.dta"},
    )


def test_columns_and_sources(tmp_path):
    trace = _trace(tmp_path)
    persons = trace.lineage.file("persons")
    assert persons["region"].inputs == ("ENQ.Men:region",)
    assert persons["sex"].inputs == ("ENQ.Ind:sexe",)
    assert persons["hsize"].inputs == ("ENQ.Ind:hhid", "ENQ.Ind:v050")
    assert persons["total"].inputs == ("ENQ.Ind:pension", "ENQ.Ind:wage")
    assert persons["w_total"].inputs == ("ENQ.Ind:pension", "ENQ.Ind:wage", "ENQ.Men:weight")
    assert persons["total"].step.startswith("1_persons.do:")
    assert persons["total"].status == "unverified" and persons["total"].note == "traced (R2)"
    # row filter: in the condition, not in the inputs
    assert "ENQ.Ind:v052" in persons["sex"].condition


def test_program_if_decided_by_globals(tmp_path):
    trace = _trace(tmp_path)
    assert not [u for u in trace.untraced if "program if" in u.reason]
    assert "w_total" in trace.lineage.file("persons")


def test_named_files_are_referenced_not_closed(tmp_path):
    trace = _trace(tmp_path)
    households = trace.lineage.file("households")
    assert households["income"].inputs == ("persons:total",)
    assert households["hsize"].inputs == ("persons:hsize",)
    assert set(households) == {"income", "hsize", "hhid"}
    graph = build_graph(trace.lineage)
    assert not graph.unresolved


def test_untraced_lines_are_reported(tmp_path):
    trace = _trace(tmp_path)
    reasons = {u.reason: u for u in trace.untraced}
    assert reasons["command approximated: costpush"].columns == ("indirect",)
    assert trace.lineage.file("persons")["indirect"].inputs == ("ENQ.Ind:pension", "ENQ.Ind:wage")
    assert len(trace.files) == 3


def test_globals_override_and_undecided_if(tmp_path):
    master = _write(tmp_path)
    (tmp_path / "do" / "prep" / "1_persons.do").write_text(
        dedent(PERSONS).replace("if $Year == 2021 {", 'if "`c(username)\'" == "x" {')
    )
    trace = trace_do_files(master, macros={"Year": "2024"}, outputs={"persons": "Persons_full.dta"})
    assert [u for u in trace.untraced if "program if" in u.reason]


def test_nested_macro_and_groupfunction(tmp_path):
    master = _write(tmp_path)
    (tmp_path / "do" / "prep" / "2_households.do").write_text(
        dedent("""
        use "${oth}Persons_full.dta", clear
        groupfunction [aw=weight], sum(total w_total) mean(hsize) by(hhid) norestore
        save "${oth}Households.dta", replace
    """)
    )
    trace = trace_do_files(master, outputs={"persons": "Persons_full.dta", "households": "Households.dta"})
    assert not [u for u in trace.untraced if "unresolved" in u.reason]
    assert set(trace.lineage.file("households")) == {"total", "w_total", "hsize", "hhid"}


def test_wildcards_on_declared_source_columns(tmp_path):
    master = _write(tmp_path)
    (tmp_path / "do" / "prep" / "2_households.do").write_text(
        dedent("""
        use "${raw}Survey_Household.dta", clear
        egen sect = rowtotal(sect_*)
        save "${oth}Households.dta", replace
    """)
    )
    trace = trace_do_files(
        master,
        sources={"Survey_Household": "ENQ.Men"},
        outputs={"households": "Households.dta"},
        source_columns={"ENQ.Men": ["hhid", "sect_a", "sect_b"]},
    )
    assert trace.lineage.file("households")["sect"].inputs == ("ENQ.Men:sect_a", "ENQ.Men:sect_b")


def test_conversion_outputs_as_untraced_segment(tmp_path):
    import pandas as pd

    from openfisca_data_manager.lineage.conversion import Conversion

    pd.DataFrame({"hhid": [1, 2], "income": [10.0, 20.0]}).to_stata(tmp_path / "Households.dta", write_index=False)
    conversion = Conversion(
        "wb_stata", ("stata", "-b", "do", "00_Master.do"), outputs={"households": str(tmp_path / "Households.dta")}
    )
    lineage = conversion.lineage()
    assert set(lineage.file("households")) == {"hhid", "income"}
    column = lineage.file("households")["income"]
    assert column.step == "wb_stata" and column.inputs == () and column.note == "not traced (R1)"


def _trace_households(tmp_path, body, **kwargs):
    master = _write(tmp_path)
    (tmp_path / "do" / "prep" / "1_persons.do").write_text("")
    (tmp_path / "do" / "prep" / "2_households.do").write_text(dedent(body))
    return trace_do_files(
        master, sources={"Survey_Household": "ENQ.Men"}, outputs={"households": "Households.dta"}, **kwargs
    )


def test_macros_from_data_are_findings_not_unresolved(tmp_path):
    trace = _trace_households(
        tmp_path,
        """
        preserve
        import excel using "$xls", sheet(Params) first clear
        ds
        foreach var in `r(varlist)' {
            global `var' = `var'[1]
        }
        global brackets = _N
        forvalues i = 1 / $brackets {
            global cutoff_`i' = cutoff[`i']
        }
        levelsof scheme, local(schemes)
        restore
        use "${raw}Survey_Household.dta", clear
        gen benefit = $allowance * 12 if income < $cutoff_2
        local n_`c' = r(N)
        save "${oth}Households.dta", replace
    """,
        macros={"xls": "params.xlsx"},
    )
    reasons = [u.reason for u in trace.untraced]
    assert not [r for r in reasons if r.startswith("unresolved")]
    assert "macro from data: brackets" in reasons and "macro from data: schemes" in reasons
    assert "loop over values from data: body traced once" in reasons
    assert trace.lineage.file("households")["benefit"].inputs == ("ENQ.Men:income",)


def test_column_named_from_data_is_reported(tmp_path):
    trace = _trace_households(
        tmp_path,
        """
        use "${raw}Survey_Household.dta", clear
        levelsof scheme, local(schemes)
        foreach s of local schemes {
            gen rate_`s' = income
        }
        save "${oth}Households.dta", replace
    """,
    )
    (u,) = [u for u in trace.untraced if u.reason == "column name from data"]
    assert u.columns == ("rate_*",)
    assert not [c for c in trace.lineage.file("households") if "fromdata" in c]


def test_tempfile_and_macro_names_are_expanded(tmp_path):
    trace = _trace_households(
        tmp_path,
        """
        use "${raw}Survey_Household.dta", clear
        gen x = income
        tempfile part_${Year}
        save `part_${Year}'
        use "${raw}Survey_Household.dta", clear
        merge 1:1 hhid using `part_${Year}', nogen keepusing(x)
        foreach k in a {
            local name_`k' = 3
            gen y = income * `name_a'
        }
        save "${oth}Households.dta", replace
    """,
    )
    assert not [u for u in trace.untraced if "unresolved" in u.reason or "merge" in u.reason]
    assert trace.lineage.file("households")["x"].inputs == ("ENQ.Men:income",)


def test_rename_with_wildcards(tmp_path):
    trace = _trace_households(
        tmp_path,
        """
        use "${raw}Survey_Household.dta", clear
        gen poor_a = income
        gen poor_b = size
        rename poor_* poor_*_org
        rename hh? hh?_id
        save "${oth}Households.dta", replace
    """,
        source_columns={"ENQ.Men": ["hhid", "income", "size"]},
    )
    households = trace.lineage.file("households")
    assert households["poor_a_org"].inputs == ("ENQ.Men:income",)
    assert households["poor_b_org"].inputs == ("ENQ.Men:size",)
    assert "poor_a" not in households
    assert not [u for u in trace.untraced if "rename" in u.reason]


def test_variables_named_like_stored_results(tmp_path):
    trace = _trace_households(
        tmp_path,
        """
        use "${raw}Survey_Household.dta", clear
        gen y = c + e + r
        gen z = r(mean)
        save "${oth}Households.dta", replace
    """,
    )
    households = trace.lineage.file("households")
    assert households["y"].inputs == ("ENQ.Men:c", "ENQ.Men:e", "ENQ.Men:r")
    assert households["z"].inputs == ()


def test_display_with_unknown_macro_is_not_reported(tmp_path):
    trace = _trace_households(
        tmp_path,
        """
        use "${raw}Survey_Household.dta", clear
        di `undefined_local'
        save "${oth}Households.dta", replace
    """,
    )
    assert not trace.untraced
