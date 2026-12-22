"""Table: a table of a survey (core I/O and storage)."""

from __future__ import annotations

import collections
import csv
import datetime
import errno
import gc
import logging
import os
import warnings
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

import pandas
from chardet.universaldetector import UniversalDetector
from pyarrow import parquet as pq

from openfisca_data_manager.exceptions import SurveyIOError
from openfisca_data_manager.io.readers import read_sas
from openfisca_data_manager.io.writers import write_table_to_hdf5, write_table_to_parquet
from openfisca_data_manager.processing.cleaning import clean_data_frame
from openfisca_data_manager.processing.mojibake import REPORT_SUFFIX, repair_c1_mojibake

try:
    from openfisca_data_manager.io.readers import read_spss
except ImportError:
    read_spss = None  # optional dependency (savReaderWriter)

if TYPE_CHECKING:
    from openfisca_data_manager.core.survey import Survey

log = logging.getLogger(__name__)

reader_by_source_format = {
    "csv": pandas.read_csv,
    "sas": read_sas,
    "spss": read_spss,
    "stata": pandas.read_stata,
    "parquet": pandas.read_parquet,
}


class Table:
    """A table of a survey."""

    label: Optional[str] = None
    name: Optional[str] = None
    source_format: Optional[str] = None
    survey: Optional[Survey] = None
    variables: Optional[list[str]] = None
    parquet_file: Optional[str] = None

    def __init__(
        self,
        survey: Optional[Survey] = None,
        name: Optional[str] = None,
        label: Optional[str] = None,
        source_format: Optional[str] = None,
        variables: Optional[list[str]] = None,
        parquet_file: Optional[str] = None,
        **kwargs: Any,
    ) -> None:
        assert name is not None, "A table should have a name"
        self.name = name
        self.label = label
        self.source_format = source_format
        self.variables = variables
        self.parquet_file = parquet_file
        self.informations = kwargs

        from openfisca_data_manager.core.survey import Survey

        assert isinstance(survey, Survey), f"survey is of type {type(survey)} and not {Survey}"
        self.survey = survey
        if not survey.tables:
            survey.tables = collections.OrderedDict()

        survey.tables[name] = collections.OrderedDict(
            source_format=source_format,
            variables=variables,
            parquet_file=parquet_file,
        )

    def _check_and_log(self, data_file_path: str, store_file_path: Optional[str]) -> None:
        assert store_file_path is not None, "Store file path cannot be None"
        if not Path(data_file_path).is_file():
            raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), data_file_path)

        log.info(
            f"Inserting table {self.name} from file {data_file_path} in store file {store_file_path} "
            f"at point {self.name}"
        )

    def _is_stored(self) -> bool:
        if self.survey.hdf5_file_path is not None:
            store = pandas.HDFStore(self.survey.hdf5_file_path)
            if self.name in store:
                log.info(f"Exiting without overwriting {self.name} in {self.survey.hdf5_file_path}")
                store.close()
                return True

            store.close()
            return False
        else:
            return False

    def _save(
        self,
        data_frame: Optional[pandas.DataFrame] = None,
        store_format: str = "hdf5",
    ) -> None:
        assert data_frame is not None
        variables = self.variables

        if variables:
            stored_variables = list(set(variables).intersection(set(data_frame.columns)))
            log.info("The following variables are stored: %s", stored_variables)
            if set(stored_variables) != set(variables):
                log.info(
                    "variables wanted by the user that were not available: "
                    f"{list(set(variables) - set(stored_variables))}"
                )
            data_frame = data_frame[stored_variables].copy()

        assert store_format in ["hdf5", "parquet"], f"invalid store_format: {store_format}"
        if store_format == "hdf5":
            warnings.warn(
                "HDF5 will no longer be the default format in a future version. Please use parquet format instead.",
                DeprecationWarning,
                stacklevel=3,
            )
            log.warning(
                "HDF5 will no longer be the default format in a future version. Please use parquet format instead."
            )
            self.save_data_frame_to_hdf5(data_frame)
        else:
            parquet_file_path = self.survey.parquet_file_path
            log.info(f"Inserting table {self.name} in Parquet file {parquet_file_path}")
            self.save_data_frame_to_parquet(data_frame)
        gc.collect()

    def fill_store(
        self,
        data_file: str,
        overwrite: bool = False,
        clean: bool = False,
        **kwargs: Any,
    ) -> None:
        if not overwrite and self._is_stored():
            log.info(f"Exiting without overwriting {self.name} in {self.survey.hdf5_file_path}")
            return

        start_table_time = datetime.datetime.now()
        if self.source_format in ["sas", "parquet"] and "encoding" in kwargs:
            del kwargs["encoding"]
        data_frame = self.read_source(data_file, **kwargs)
        try:
            if clean:
                clean_data_frame(data_frame, context=self.name)
            self._save(data_frame=data_frame, store_format=self.survey.store_format)
            log.info(f"File {data_file} has been processed in {datetime.datetime.now() - start_table_time}")
        except Exception as e:
            log.info(f"Skipping file {data_file} because of following error \n {e}")
            raise e

    def read_parquet_columns(self, parquet_file: Optional[str] = None) -> list[str]:
        if parquet_file is None:
            parquet_file = self.parquet_file
        log.info(f"Initializing table {self.name} from parquet file {parquet_file}")
        self.source_format = "parquet"
        parquet_schema = pq.read_schema(parquet_file)
        self.variables = parquet_schema.names
        self.survey.tables[self.name]["variables"] = self.variables
        return self.variables

    def _read_csv_with_inferred_encoding(
        self, data_file: str, reader: Any, kwargs: dict[str, Any]
    ) -> pandas.DataFrame:
        """Read CSV, inferring encoding and dialect if default read fails."""
        log.debug("Failing to read %s, trying to infer encoding and dialect/separator", data_file)
        detector = UniversalDetector()
        with Path(data_file).open("rb") as csvfile:
            for line in csvfile:
                detector.feed(line)
                if detector.done:
                    break
        detector.close()
        encoding = detector.result["encoding"]
        confidence = detector.result["confidence"]
        try:
            with Path(data_file).open("r", newline="", encoding=encoding) as csvfile:
                dialect = csv.Sniffer().sniff(csvfile.read(1024), delimiters=";,")
        except Exception:
            dialect = None
            delimiter = ";"
        log.debug(
            "dialect.delimiter = %s, encoding = %s, confidence = %s",
            dialect.delimiter if dialect is not None else delimiter,
            encoding,
            confidence,
        )
        kwargs = {**kwargs, "engine": "python", "encoding": encoding}
        if dialect:
            kwargs["dialect"] = dialect
        else:
            kwargs["delimiter"] = delimiter
        return reader(data_file, **kwargs)

    @staticmethod
    def _stata_value_labels_by_column(data_file: str) -> dict[str, dict]:
        """Value labels of each variable: ``{column: {code: label}}``.

        Stata stores value labels in named sets (``lbllist``), attached to variables by name; the set name is
        often, but NOT always, the variable name (pyreadstat writes ``<var>0``, several variables may share a
        set). Matching on the set name alone silently skipped such variables.
        """
        from pandas.io.stata import StataReader

        with StataReader(data_file) as reader:
            label_sets = reader.value_labels()
            varlist = list(getattr(reader, "_varlist", []))
            lbllist = list(getattr(reader, "_lbllist", []))
        by_column = {
            var: label_sets[lbl] for var, lbl in zip(varlist, lbllist, strict=False) if lbl and lbl in label_sets
        }
        for name, labels in label_sets.items():  # set named after its variable, if the private lists are absent
            by_column.setdefault(name, labels)
        return by_column

    def _apply_stata_categorical_strategy(
        self,
        data_frame: pandas.DataFrame,
        data_file: str,
        categorical_strategy: str,
    ) -> None:
        """Apply categorical_strategy (unique_labels, codes, skip) to Stata value labels in place.

        Observed codes WITHOUT a label are kept: as their raw code in the categories (``unique_labels``, made
        text later by :meth:`_homogenize_categorical_categories`), or as an extra category (``codes``). They used
        to become missing values.
        """
        if categorical_strategy == "skip":
            return
        if categorical_strategy not in ("unique_labels", "codes"):
            log.warning("Unknown categorical_strategy %r, using 'skip'", categorical_strategy)
            return
        for col_name, labels in self._stata_value_labels_by_column(data_file).items():
            if col_name not in data_frame.columns:
                continue
            series = data_frame[col_name]
            labelled_codes = [c for c in labels if pandas.notna(c)]
            observed = pandas.unique(series.dropna())
            unlabelled = sorted(c for c in observed if not any(c == code for code in labelled_codes))
            if unlabelled:
                log.info("Column %s: observed codes without a label %s kept", col_name, unlabelled[:10])
            if categorical_strategy == "unique_labels":
                unique_labels = {}
                seen_labels = {}
                for code in sorted(labelled_codes):
                    label = labels[code]
                    if label in seen_labels:
                        unique_labels[code] = f"{label} ({code})"
                    else:
                        unique_labels[code] = label
                        seen_labels[label] = code
                mapped = series.map(unique_labels)
                mapped = mapped.where(mapped.notna() | series.isna(), series)  # unlabelled codes stay as codes
                data_frame[col_name] = pandas.Categorical(
                    mapped,
                    categories=list(unique_labels.values()) + unlabelled,
                    ordered=False,
                )
            else:
                codes = sorted(set(labelled_codes) | set(unlabelled))
                if codes:
                    data_frame[col_name] = pandas.Categorical(series, categories=codes, ordered=False)

    @staticmethod
    def _non_missing_counts(data_frame: pandas.DataFrame) -> dict[str, int]:
        return {col: int(n) for col, n in data_frame.notna().sum().items()}

    @staticmethod
    def _check_no_values_lost(before: dict[str, int], data_frame: pandas.DataFrame, data_file: str, step: str) -> None:
        """Guard: a reading step (value labels, category homogenization, encoding repair) may relabel values,
        never drop them. Raise if a column has fewer non-missing values than before the step."""
        after = Table._non_missing_counts(data_frame)
        lost = {col: (n, after.get(col, 0)) for col, n in before.items() if after.get(col, 0) < n}
        if lost:
            detail = ", ".join(f"{col}: {n} -> {m}" for col, (n, m) in list(lost.items())[:10])
            raise SurveyIOError(
                f"{data_file}: values lost while reading ({step}); non-missing counts {detail}"
                + (f" (+{len(lost) - 10} columns)" if len(lost) > 10 else "")
            )

    @staticmethod
    def _read_stata_with_pyreadstat(
        data_file: str,
        categorical_strategy: Optional[str],
        kwargs: dict[str, Any],
    ) -> pandas.DataFrame:
        """Read a Stata file with pyreadstat (fallback when pandas cannot parse the header/format).

        Value labels are applied (as categoricals) unless ``convert_categoricals=False`` was requested or the
        categorical strategy is ``codes`` / ``skip``. Retries with latin1 encoding if the default fails.
        """
        import pyreadstat

        apply_value_formats = kwargs.get("convert_categoricals", True) and categorical_strategy not in (
            "codes",
            "skip",
        )
        read_kwargs: dict[str, Any] = {
            "apply_value_formats": apply_value_formats,
            "formats_as_category": True,
        }
        if kwargs.get("columns") is not None:
            read_kwargs["usecols"] = list(kwargs["columns"])
        read_kwargs["apply_value_formats"] = False  # labels applied below, under the values-lost guard
        try:
            data_frame, metadata = pyreadstat.read_dta(data_file, **read_kwargs)
        except Exception as e:
            log.warning("pyreadstat failed to read %s (%s), retrying with latin1 encoding", data_file, e)
            data_frame, metadata = pyreadstat.read_dta(data_file, encoding="latin1", **read_kwargs)
        if apply_value_formats:
            before = Table._non_missing_counts(data_frame)
            data_frame = pyreadstat.set_value_labels(data_frame, metadata, formats_as_category=True)
            Table._check_no_values_lost(before, data_frame, data_file, "pyreadstat value labels")
        return data_frame

    @staticmethod
    def _homogenize_categorical_categories(data_frame: pandas.DataFrame) -> pandas.DataFrame:
        """Make categorical columns with mixed-type categories writable (parquet).

        When a Stata variable has value labels but some observed codes are not labelled, the reader yields a
        categorical whose categories mix labels (str) and raw codes (int/float). pyarrow refuses to write it.
        Non-string categories are then replaced by their code as text (``28`` -> ``"28"``, integral floats
        without the ``.0``); values, order and missing values are preserved. Columns whose categories are
        homogeneous (all str, or all numeric) are left unchanged.
        """
        for col in data_frame.columns:
            series = data_frame[col]
            if not isinstance(series.dtype, pandas.CategoricalDtype):
                continue
            categories = list(series.cat.categories)
            n_str = sum(isinstance(c, str) for c in categories)
            if n_str == 0 or n_str == len(categories):
                continue
            existing = {c for c in categories if isinstance(c, str)}
            new_categories = []
            for c in categories:
                if isinstance(c, str):
                    new_categories.append(c)
                    continue
                text = str(int(c)) if isinstance(c, float) and c.is_integer() else str(c)
                if text in existing:
                    text = f"{text} (code)"
                existing.add(text)
                new_categories.append(text)
            unlabelled = [c for c in categories if not isinstance(c, str)]
            log.info(
                "Column %s: categories mix labels and unlabelled codes %s; codes converted to text",
                col,
                unlabelled[:10],
            )
            data_frame[col] = series.cat.rename_categories(new_categories)
        return data_frame

    def read_source(self, data_file: str, **kwargs: Any) -> pandas.DataFrame:
        data_frame = self._read_source_raw(data_file, **kwargs)
        if self.source_format in ("stata", "spss", "sas"):
            # Per-table encoding report next to the table's parquet file (rewritten, or removed, at each build;
            # *.csv is not picked up by the *.parquet readers). HDF5 stores: log only.
            parquet_dir = self.survey.parquet_file_path if self.survey.store_format == "parquet" else None
            report_path = Path(parquet_dir) / f"{self.name}{REPORT_SUFFIX}" if parquet_dir else None
            before = self._non_missing_counts(data_frame)
            data_frame = repair_c1_mojibake(data_frame, context=self.name, report_path=report_path)
            self._check_no_values_lost(before, data_frame, data_file, "encoding repair")
        return data_frame

    def _read_source_raw(self, data_file: str, **kwargs: Any) -> pandas.DataFrame:
        source_format = self.source_format
        store_file_path = (
            self.survey.hdf5_file_path if self.survey.store_format == "hdf5" else self.survey.parquet_file_path
        )
        self._check_and_log(data_file, store_file_path=store_file_path)
        reader = reader_by_source_format[source_format]
        categorical_strategy = (
            kwargs.pop("categorical_strategy", "unique_labels")
            if source_format == "stata"
            else kwargs.pop("categorical_strategy", None)
        )
        try:
            if source_format == "csv":
                try:
                    data_frame = reader(data_file, **kwargs)
                    if len(data_frame.columns) == 1 and ";" in data_frame.columns[0]:
                        raise SurveyIOError(
                            "A ';' is present in the unique column name. Looks like we got the wrong separator."
                        )
                except Exception:
                    data_frame = self._read_csv_with_inferred_encoding(data_file, reader, kwargs)
            elif source_format == "stata":
                if "encoding" in kwargs:
                    kwargs.pop("encoding")
                try:
                    data_frame = reader(data_file, **kwargs)
                except UnicodeDecodeError as e:
                    # Non-UTF-8 metadata (variable/value labels): pandas.read_stata cannot decode them;
                    # fall back to pyreadstat, which itself retries with latin1 (see
                    # _read_stata_with_pyreadstat).
                    try:
                        import pyreadstat  # noqa: F401
                    except ImportError:
                        raise e from None
                    log.warning(
                        "pandas.read_stata failed to decode metadata in %s (%s); falling back to pyreadstat "
                        "with a latin1 encoding retry",
                        data_file,
                        e,
                    )
                    try:
                        data_frame = self._read_stata_with_pyreadstat(data_file, categorical_strategy, kwargs)
                    except Exception as e2:
                        raise e2 from e
                    before = self._non_missing_counts(data_frame)
                    data_frame = self._homogenize_categorical_categories(data_frame)
                    self._check_no_values_lost(before, data_frame, data_file, "category homogenization")
                    gc.collect()
                    return data_frame
                except ValueError as e:
                    if "not unique" not in str(e) and "Categorical categories must be unique" not in str(e):
                        try:
                            import pyreadstat  # noqa: F401
                        except ImportError:
                            raise e from None
                        log.warning(
                            "pandas.read_stata failed on %s (%s: %s); falling back to pyreadstat",
                            data_file,
                            type(e).__name__,
                            e,
                        )
                        try:
                            data_frame = self._read_stata_with_pyreadstat(data_file, categorical_strategy, kwargs)
                        except Exception as e2:
                            raise e2 from e
                        before = self._non_missing_counts(data_frame)
                        data_frame = self._homogenize_categorical_categories(data_frame)
                        self._check_no_values_lost(before, data_frame, data_file, "category homogenization")
                        gc.collect()
                        return data_frame
                    log.info(
                        "Non-unique value labels detected in %s, using strategy %r",
                        data_file,
                        categorical_strategy,
                    )
                    kwargs_no_cat = {**kwargs, "convert_categoricals": False}
                    data_frame = reader(data_file, **kwargs_no_cat)
                    before = self._non_missing_counts(data_frame)
                    self._apply_stata_categorical_strategy(data_frame, data_file, categorical_strategy)
                    self._check_no_values_lost(before, data_frame, data_file, f"strategy {categorical_strategy!r}")
                before = self._non_missing_counts(data_frame)
                data_frame = self._homogenize_categorical_categories(data_frame)
                self._check_no_values_lost(before, data_frame, data_file, "category homogenization")
            else:
                data_frame = reader(data_file, **kwargs)
        except Exception as e:
            log.info("Error while reading %s", data_file)
            raise e
        gc.collect()
        return data_frame

    def save_data_frame_to_hdf5(self, data_frame: pandas.DataFrame, **kwargs: Any) -> None:
        hdf5_file_path = self.survey.hdf5_file_path
        log.info(f"Inserting table {self.name} in HDF file {hdf5_file_path}")
        store_path = self.name
        write_table_to_hdf5(
            data_frame,
            hdf5_file_path=hdf5_file_path,
            store_path=store_path,
            **kwargs,
        )

        self.variables = list(data_frame.columns)

    def save_data_frame_to_parquet(self, data_frame: pandas.DataFrame) -> None:
        parquet_file_path = self.survey.parquet_file_path
        self.parquet_file = write_table_to_parquet(
            data_frame,
            parquet_dir_path=parquet_file_path,
            table_name=self.name,
        )
        self.variables = list(data_frame.columns)

        self.survey.tables[self.name]["parquet_file"] = self.parquet_file
        self.survey.tables[self.name]["variables"] = self.variables
