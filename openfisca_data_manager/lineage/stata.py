"""Trace the column lineage of an existing Stata preparation (do-files), without running Stata.

Recovery mode R2 (see the lineage contract): the do-files are read symbolically. A state maps each column of the
dataset in memory to the references it depends on; ``use``/``merge``/``append``/``collapse``/``save`` move columns
between files. The result is a :class:`~openfisca_data_manager.lineage.columns.Lineage` of the saved files (status
``unverified``, note ``traced (R2)``) and the list of lines that could not be traced (:class:`Untraced`), which is a
finding, not an error.

Traced subset: ``use``, ``save``, ``merge``, ``append``, ``collapse``, ``gen``/``generate``, ``replace``, ``egen``,
``clonevar``, ``rename``, ``drop``/``keep``, ``recode``, ``destring``/``tostring``, ``mvencode``, ``preserve``/
``restore``, ``tempfile``/``tempvar``, ``do``/``run``/``include``, ``import excel|delimited``, ``local``/``global``,
``foreach``/``forvalues``, program ``if``/``else`` (evaluated when the condition is a plain comparison of numbers or
strings after macro expansion), ``by``/``bysort``, ``quietly``/``capture``/``noisily`` prefixes and blocks.

Row filters (``drop if``, ``keep if``) go to ``condition`` of every column of the saved file, not to ``inputs``.

Standard library only.
"""

from __future__ import annotations

import ast
import operator
import re
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath

from openfisca_data_manager.lineage.columns import Column, Lineage

__all__ = ["StataTrace", "Untraced", "trace_do_files"]

NOTE = "traced (R2)"
FROM_DATA = "__fromdata__"  # value of a macro computed from the data (levelsof, _N, x[i], r()): unknown here
_DATA_VALUE = re.compile(r"\b_N\b|\b[A-Za-z_]\w*\s*\[|\b[rec]\(|" + FROM_DATA)
_MACRO_NAME = re.compile(r"((?:[A-Za-z_]\w*|`[^`']*'|\$\{\w+\}|\$\w+)+)\s*(.*)$", re.S)


@dataclass(frozen=True)
class Untraced:
    """A line the tracer could not follow (unknown command, unresolved macro, undecided program ``if``…)."""

    file: str
    line: int
    command: str
    reason: str
    columns: tuple[str, ...] = ()


@dataclass(frozen=True)
class StataTrace:
    lineage: Lineage
    untraced: tuple[Untraced, ...]
    files: tuple[str, ...]  # do-files read, in order


# --- Reading: comments, continuations, statements ----------------------------------------------------------------


@dataclass(frozen=True)
class _Line:
    file: str
    number: int
    text: str


def _strip_comments(text: str) -> list[tuple[int, str]]:
    """Statements of a do-file with their first line number: block comments, ``//`` and ``*`` comments removed,
    ``///`` continuations joined. Quotes are respected."""
    out: list[tuple[int, str]] = []
    i, n, line, depth = 0, len(text), 1, 0
    current, start, in_string = [], 1, False
    at_line_start = True
    while i < n:
        c = text[i]
        if depth:
            if text.startswith("*/", i):
                depth -= 1
                i += 2
                continue
            if text.startswith("/*", i):
                depth += 1
                i += 2
                continue
            if c == "\n":
                line += 1
            i += 1
            continue
        if c == '"' and not text.startswith("\"'", i - 1 if i else 0):
            in_string = not in_string
        if not in_string:
            if text.startswith("/*", i):
                depth += 1
                i += 2
                continue
            if text.startswith("///", i):
                j = text.find("\n", i)
                i = n if j < 0 else j + 1
                line += 1
                current.append(" ")
                continue
            if text.startswith("//", i) and (i == 0 or text[i - 1] in " \t\n"):
                j = text.find("\n", i)
                i = n if j < 0 else j
                continue
            if at_line_start and c == "*":
                j = text.find("\n", i)
                i = n if j < 0 else j
                continue
        if c == "\n":
            s = "".join(current).strip()
            if s:
                out.append((start, s))
            current, in_string, at_line_start = [], False, True
            line += 1
            start = line
            i += 1
            continue
        if at_line_start and c in " \t":
            i += 1
            continue
        if at_line_start:
            start = line
        at_line_start = False
        current.append(c)
        i += 1
    s = "".join(current).strip()
    if s:
        out.append((start, s))
    return out


# --- Macros ------------------------------------------------------------------------------------------------------

_LOCAL = re.compile(r"`([A-Za-z_][\w]*)'")
_STORED = re.compile(r"`([res]\(\w+\))'")  # stored results (`r(varlist)', `r(N)'): computed from the data
_GLOBAL_BRACE = re.compile(r"\$\{([A-Za-z_][\w]*)\}")
_GLOBAL = re.compile(r"\$([A-Za-z_][\w]*)")


def _unquote(s: str) -> str:
    s = s.strip()
    if s.startswith('`"') and s.endswith("\"'"):
        return s[2:-2]
    if len(s) >= 2 and s[0] == s[-1] == '"':
        return s[1:-1]
    return s


# --- Expressions -------------------------------------------------------------------------------------------------

_STRING = re.compile(r'`"[^`]*"\'|"[^"]*"')
_NAME = re.compile(r"(?<![\w.$`])([A-Za-z_][\w]*)(?![\w*?~])(?!\s*\()")
_RESERVED = {
    "_n",
    "_N",
    "_pi",
    "_b",
    "_se",
    "_cons",
    "if",
    "in",
    "using",
    "_all",
    "byte",
    "int",
    "long",
    "float",
    "double",
    "str",
    "strL",
    "missing",
}
_WILDCARD = re.compile(r"[*?~]")


def _names(expr: str) -> list[str]:
    expr = _STRING.sub(" ", expr)
    expr = re.sub(r"%\w+", " ", expr)  # formats
    expr = re.sub(r"\b[rec]\(\s*\w+\s*\)", " ", expr)  # stored results r(mean), c(username), e(N)
    return [
        m for m in _NAME.findall(expr) if m not in _RESERVED and FROM_DATA not in m and not re.fullmatch(r"str\d+", m)
    ]


def _split_options(s: str) -> tuple[str, dict[str, str]]:
    """``main, opt1(a b) opt2`` → (``main``, {opt1: "a b", opt2: ""}). The comma at parenthesis depth 0 splits."""
    depth, cut, quote = 0, -1, False
    for i, c in enumerate(s):
        if c == '"':
            quote = not quote
        elif quote:
            continue
        elif c in "([":
            depth += 1
        elif c in ")]":
            depth -= 1
        elif c == "," and depth == 0:
            cut = i
            break
    if cut < 0:
        return s.strip(), {}
    opts: dict[str, str] = {}
    for m in re.finditer(r"([A-Za-z_]\w*)\s*(?:\(((?:[^()]|\([^()]*\))*)\))?", s[cut + 1 :]):
        opts[m.group(1).lower()] = (m.group(2) or "").strip()
    return s[:cut].strip(), opts


def _option(opts: dict[str, str], *names: str) -> str | None:
    """Value of an option given under any of its abbreviations (``by``, ``keepus``, ``keepusing``…)."""
    for k, v in opts.items():
        for name, minimum in (n.split(":") if ":" in n else (n, len(n)) for n in names):
            if name.startswith(k) and len(k) >= int(minimum):
                return v
    return None


def _qualifiers(s: str) -> tuple[str, str]:
    """``varlist = exp if cond in range [weight]`` → (body, condition). Weights are dropped."""
    s = re.sub(r"\[\s*(?:a|f|p|i)?w(?:eight)?\s*=[^\]]*\]", " ", s)
    body, cond = s, ""
    m = re.search(r"(?<![\w.])if(?![\w])", _STRING.sub(lambda m: "_" * len(m.group(0)), s))
    if m:
        body, cond = s[: m.start()], s[m.end() :]
    body = re.sub(r"(?<![\w.])in\s+\S+\s*$", " ", body)
    cond = re.sub(r"(?<![\w.])in\s+\S+\s*$", " ", cond)
    return body.strip(), cond.strip()


_OPS = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
}


def _decide(cond: str) -> bool | None:
    """Truth of a program ``if`` once macros are expanded, when it compares literals; else None."""
    c = cond.strip().replace("&", " and ").replace("|", " or ").replace("!=", "!=").replace("~=", "!=")
    c = re.sub(r"(?<![=!<>])=(?!=)", "==", c)
    try:
        tree = ast.parse(c, mode="eval")
    except SyntaxError:
        return None

    def ev(node):
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.BoolOp):
            vals = [ev(v) for v in node.values]
            return all(vals) if isinstance(node.op, ast.And) else any(vals)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.Not)):
            v = ev(node.operand)
            return -v if isinstance(node.op, ast.USub) else not v
        if isinstance(node, ast.Compare) and len(node.ops) == 1 and type(node.ops[0]) in _OPS:
            return _OPS[type(node.ops[0])](ev(node.left), ev(node.comparators[0]))
        raise ValueError

    try:
        return bool(ev(tree.body))
    except (ValueError, TypeError):
        return None


# --- State -------------------------------------------------------------------------------------------------------


@dataclass
class _Col:
    refs: frozenset[str]
    step: str


@dataclass
class _Data:
    cols: dict[str, _Col] = field(default_factory=dict)
    bases: list[str] = field(default_factory=list)  # external prefixes whose columns are not known in advance
    conditions: frozenset[str] = frozenset()

    def copy(self) -> _Data:
        return _Data(dict(self.cols), list(self.bases), self.conditions)


@dataclass
class _Saved:
    data: _Data
    logical: str | None  # logical file name if a named output, None for a tempfile

    def frozen(self) -> _Data:
        """The file as read back: columns of a named file are references to it (no closure through it)."""
        if not self.logical:
            return self.data.copy()
        return _Data({n: _Col(frozenset({f"{self.logical}:{n}"}), "") for n in self.data.cols})


class _Tracer:
    def __init__(
        self,
        globals_: dict[str, str],
        sources: dict[str, str],
        outputs: dict[str, str],
        roots: list[Path],
        source_columns: dict[str, tuple[str, ...]],
    ):
        self.source_columns = source_columns
        self.declared = dict(globals_)
        self.globals: dict[str, str] = dict(globals_)
        self.sources = {_stem(k): v for k, v in sources.items()}
        self.outputs = {_stem(v): k for k, v in outputs.items()}
        self.roots = roots
        self.data = _Data()
        self.stack: list[_Data] = []
        self.saved: dict[str, _Saved] = {}  # path key → snapshot
        self.untraced: list[Untraced] = []
        self.read: list[str] = []
        self.counter = 0
        self.from_data: list[re.Pattern] = []  # macro names whose value is computed from the data

    def mark_from_data(self, name: str, line: _Line) -> None:
        """Record that macro ``name`` (possibly with a from-data part) holds a value computed from the data: its uses
        are not reported as unresolved, the definition is reported once as a finding."""
        pattern = re.compile(re.escape(name).replace(FROM_DATA, r"\w*"))
        if any(p.pattern == pattern.pattern for p in self.from_data):
            return  # reported at its first definition
        self.from_data.append(pattern)
        self.note(line, f"macro from data: {name.replace(FROM_DATA, '*')}")

    def is_from_data(self, name: str) -> bool:
        return any(p.fullmatch(name) for p in self.from_data)

    # -- files
    def find_do(self, path: str) -> Path | None:
        parts = [p for p in re.split(r"[\\/]", path) if p]
        if not parts:
            return None
        name = parts[-1] if parts[-1].lower().endswith(".do") else parts[-1] + ".do"
        folders = [p.lower() for p in parts[:-1]]
        candidates = [c for root in self.roots for c in sorted(root.rglob("*.do")) if c.name.lower() == name.lower()]

        def matching_folders(candidate: Path) -> int:  # parent folders matching the end of the written path
            own = [x.lower() for x in reversed(candidate.parts[:-1])]
            return sum(1 for a, b in zip(reversed(folders), own, strict=False) if a == b)

        candidates.sort(key=lambda c: -matching_folders(c))
        return candidates[0] if candidates else None

    def run_file(self, path: Path, locals_: dict[str, str] | None = None) -> None:
        self.read.append(str(path))
        statements = _strip_comments(path.read_text(errors="replace"))
        lines = [_Line(path.name, n, t) for n, t in statements]
        self.block(lines, dict(locals_ or {}))

    # -- macros
    def expand(self, s: str, locals_: dict[str, str], line: _Line, report: bool = True, missing=None) -> str:
        missing = [] if missing is None else missing

        def loc(m):
            if m.group(1) in locals_:
                return locals_[m.group(1)]
            if self.is_from_data(m.group(1)):
                return FROM_DATA
            missing.append("`" + m.group(1) + "'")
            return ""

        def glo(m):
            if m.group(1) in self.globals:
                return self.globals[m.group(1)]
            if self.is_from_data(m.group(1)):
                return FROM_DATA
            missing.append("$" + m.group(1))
            return ""

        for _ in range(10):
            new = _GLOBAL_BRACE.sub(glo, s)  # innermost first: `name_${Year}'
            new = _STORED.sub(FROM_DATA, new)
            new = _LOCAL.sub(loc, new)
            new = _GLOBAL.sub(glo, new)
            if new == s:
                break
            s = new
        if missing and report:
            self.note(line, "unresolved macro " + ", ".join(sorted(set(missing))))
        return s

    def note(self, line: _Line, reason: str, columns=()) -> None:
        self.untraced.append(Untraced(line.file, line.number, line.text[:200], reason, tuple(columns)))

    # -- blocks
    def block(self, lines: list[_Line], locals_: dict[str, str]) -> None:
        i = 0
        while i < len(lines):
            line = lines[i]
            text = line.text
            if text.endswith("{") and not text.startswith("}"):
                body, j = _body(lines, i)
                self.compound(line, body, locals_, lines, j)
                i = j + 1
                # `else` following a decided/undecided `if` is consumed by compound through self._else
                while i < len(lines) and re.match(r"}?\s*else\b", lines[i].text):
                    body2, j2 = _body(lines, i)
                    if self._pending_else is not None:
                        cond = re.match(r"}?\s*else\s*(?:if\s+(.*))?\{\s*$", lines[i].text)
                        self._if_chain(lines[i], cond.group(1) if cond else None, body2, locals_)
                    i = j2 + 1
                self._pending_else = None
                continue
            if text == "}":
                i += 1
                continue
            self.statement(line, locals_)
            i += 1

    _pending_else: bool | None = None  # None: no if-chain open; True: a branch was taken; False: none yet

    def _if_chain(self, line: _Line, cond: str | None, body: list[_Line], locals_: dict[str, str]) -> None:
        if self._pending_else is True:
            return
        if cond is None:  # plain else
            self._pending_else = True
            self.block(body, locals_)
            return
        missing: list[str] = []
        expanded = self.expand(cond, locals_, line, report=False, missing=missing)
        decided = None if missing or "`" in expanded or "$" in expanded else _decide(expanded)
        if decided is None:
            self.note(line, "program if not decided: branch traced", ())
            self.block(body, locals_)
            self._pending_else = False
        elif decided:
            self._pending_else = None
            self.block(body, locals_)
            self._pending_else = True
        else:
            self._pending_else = False

    def compound(self, line: _Line, body: list[_Line], locals_: dict[str, str], lines, j) -> None:
        head = line.text[:-1].strip()
        head = _drop_prefixes(head)
        if not head or re.fullmatch(r"(qui(etly)?|cap(ture)?|noi(sily)?)", head):
            self.block(body, locals_)
            self._pending_else = None
            return
        m = re.match(r"if\s+(.*)$", head)
        if m:
            self._pending_else = None
            self._if_chain(line, m.group(1), body, locals_)
            return
        m = re.match(r"foreach\s+(\w+)\s+(in|of)\s+(.*)$", head)
        if m:
            name, kind, rest = m.groups()
            rest = self.expand(rest, locals_, line)
            if kind == "in":
                values = _words(rest)
            else:
                k, _, lst = rest.strip().partition(" ")
                k = k.lower()
                if k.startswith("loc"):
                    values = _words(locals_.get(lst.strip(), ""))
                elif k.startswith("glo"):
                    values = _words(self.globals.get(lst.strip(), ""))
                elif k.startswith("var") or k.startswith("newvar"):
                    values = self.varlist(lst, line, new=k.startswith("new"))
                elif k.startswith("num"):
                    values = _numlist(lst)
                else:
                    self.note(line, f"foreach of {k} not traced")
                    values = []
            if any(FROM_DATA in v for v in values):
                self.note(line, "loop over values from data: body traced once")
                values = [FROM_DATA]
            for v in values:
                self.block(body, {**locals_, name: v})
                # locals set inside the loop body persist in Stata
            self._pending_else = None
            return
        m = re.match(r"forv(?:a(?:l(?:u(?:e(?:s)?)?)?)?)?\s+(\w+)\s*=\s*(.*)$", head)
        if m:
            bounds = self.expand(m.group(2), locals_, line)
            if FROM_DATA in bounds:
                self.note(line, "loop over values from data: body traced once")
                self.block(body, {**locals_, m.group(1): FROM_DATA})
                self._pending_else = None
                return
            values = _numlist(bounds)
            if not values:
                self.note(line, "forvalues range not understood")
            for v in values:
                self.block(body, {**locals_, m.group(1): v})
            self._pending_else = None
            return
        self.note(line, "block not traced (body traced once)")
        self.block(body, locals_)
        self._pending_else = None

    # -- statements
    def statement(self, line: _Line, locals_: dict[str, str]) -> None:
        raw = _drop_prefixes(line.text)
        m = re.match(r"(loc(?:a(?:l)?)?|gl(?:o(?:b(?:a(?:l)?)?)?)?)\s+(.*)$", raw, re.S)
        n = _MACRO_NAME.match(m.group(2)) if m else None
        if m and n:
            kind = m.group(1)
            name = self.expand(n.group(1), locals_, line)
            value = n.group(2)
            target = locals_ if kind.startswith("l") else self.globals
            if not re.fullmatch(r"[A-Za-z_]\w*", name):
                self.note(line, f"macro name not resolved: {name}")
                return
            if kind.startswith("g") and name in self.declared:
                return
            value = value.strip()
            if value.startswith(":"):
                self.note(line, "extended macro function not traced")
                target[name] = ""
                return
            if FROM_DATA in name:
                self.mark_from_data(name, line)
                return
            if value.startswith("="):
                expr = self.expand(value[1:], locals_, line).strip()
                if _DATA_VALUE.search(expr):
                    target[name] = FROM_DATA
                    self.mark_from_data(name, line)
                    return
                try:
                    target[name] = str(_number(ast.literal_eval(expr)))
                except (ValueError, SyntaxError):
                    target[name] = _unquote(expr)
                return
            target[name] = _unquote(self.expand(value, locals_, line))
            return
        m = re.match(r"(tempfile|tempvar|tempname)\s+(.*)$", raw)
        if m:
            for name in _words(self.expand(m.group(2), locals_, line)):
                self.counter += 1
                locals_[name] = f"__{m.group(1)}_{self.counter}_{name}"
            return
        missing: list[str] = []
        text = self.expand(raw, locals_, line, report=False, missing=missing)
        by, text = _by_prefix(text)
        text = _drop_prefixes(text)
        word = re.match(r"[A-Za-z_]\w*", text)
        if not word:
            return
        cmd, rest = word.group(0), text[word.end() :].strip()
        handler = _command(cmd)
        if missing and handler != "ignore":  # a display or a table with an unknown macro changes no column
            self.note(line, "unresolved macro " + ", ".join(sorted(set(missing))))
        if handler is None:
            created = _created(rest)
            if created:
                # unknown command with gen*(): the new columns depend on every current column it names
                refs = self.refs_of([n for n in _names(rest) if n in self.data.cols] + by, create=False)
                for name in created:
                    self.write(name, refs, line)
                self.note(line, f"command approximated: {cmd}", created)
            else:
                self.note(line, f"command not traced: {cmd}")
            return
        if handler == "ignore":
            return
        getattr(self, "c_" + handler)(line, rest, by, locals_)

    # -- column references
    def refs_of(self, names, create: bool = True) -> frozenset[str]:
        out: set[str] = set()
        for n in names:
            col = self.col(n, create)
            if col is not None:
                out |= col.refs
        return frozenset(out)

    def col(self, name: str, create: bool = True) -> _Col | None:
        if name in self.data.cols:
            return self.data.cols[name]
        if create and self.data.bases:
            c = _Col(frozenset({f"{self.data.bases[0]}:{name}"}), "")
            self.data.cols[name] = c
            return c
        return None

    def varlist(self, text: str, line: _Line, new: bool = False) -> list[str]:
        out: list[str] = []
        words = _words(text)
        i = 0
        while i < len(words):
            w = words[i]
            if i + 2 < len(words) and words[i + 1] == "-":
                names = list(self.data.cols)
                if w in names and words[i + 2] in names:
                    a, b = names.index(w), names.index(words[i + 2])
                    out.extend(names[a : b + 1])
                else:
                    self.note(line, f"variable range {w}-{words[i + 2]} not resolved")
                i += 3
                continue
            if w == "_all":
                out.extend(self.data.cols)
            elif _WILDCARD.search(w) and not new:
                pattern = re.compile("^" + re.escape(w).replace(r"\*", ".*").replace(r"\?", ".") + "$")
                found = [n for n in self.data.cols if pattern.match(n)]
                for base in self.data.bases:  # columns of the external file not read yet, when declared
                    for n in self.source_columns.get(base, ()):
                        if pattern.match(n) and n not in found and n not in self.data.cols:
                            self.data.cols[n] = _Col(frozenset({f"{base}:{n}"}), "")
                            found.append(n)
                if not found and self.data.bases:
                    self.note(line, f"wildcard {w} on columns not yet read")
                out.extend(found)
            elif re.fullmatch(r"[A-Za-z_]\w*", w):
                out.append(w)
            i += 1
        return out

    def write(self, name: str, refs: frozenset[str], line: _Line, extend: bool = False) -> None:
        if FROM_DATA in name:
            self.note(line, "column name from data", (name.replace(FROM_DATA, "*"),))
            return
        old = self.data.cols.get(name)
        if extend and old is not None:
            refs = refs | old.refs
        self.data.cols[name] = _Col(frozenset(refs), f"{line.file}:{line.number}")

    # -- commands
    def c_gen(self, line, rest, by, locals_, extend=False):
        body, cond = _qualifiers(rest)
        m = re.match(
            r"(?:(?:byte|int|long|float|double|str\d*|strL)\s+)?([A-Za-z_]\w*)(?::\w+)?\s*=\s*(.*)$", body, re.S
        )
        if not m:
            self.note(line, "gen/replace not understood")
            return
        name, expr = m.groups()
        refs = self.refs_of(_names(expr) + _names(cond) + by)
        if extend and name not in self.data.cols:
            self.col(name)
        self.write(name, refs, line, extend=extend)

    def c_replace(self, line, rest, by, locals_):
        self.c_gen(line, rest, by, locals_, extend=True)

    def c_egen(self, line, rest, by, locals_):
        main, opts = _split_options(rest)
        body, cond = _qualifiers(main)
        m = re.match(
            r"(?:(?:byte|int|long|float|double|str\d*)\s+)?([A-Za-z_]\w*)\s*=\s*\w+\s*\((.*)\)\s*$", body, re.S
        )
        if not m:
            self.note(line, "egen not understood")
            return
        name, args = m.groups()
        group = _option(opts, "by")
        args_names = self.varlist(" ".join(_names(args) + [w for w in _words(args) if _WILDCARD.search(w)]), line)
        refs = self.refs_of(args_names + _names(cond) + by + (_words(group) if group else []))
        self.write(name, refs, line)

    def c_clonevar(self, line, rest, by, locals_):
        body, cond = _qualifiers(_split_options(rest)[0])
        m = re.match(r"([A-Za-z_]\w*)\s*=\s*([A-Za-z_]\w*)", body)
        if not m:
            self.note(line, "clonevar not understood")
            return
        self.write(m.group(1), self.refs_of([m.group(2)] + _names(cond)), line)

    def c_rename(self, line, rest, by, locals_):
        main, opts = _split_options(rest)
        m = re.match(r"\(([^)]*)\)\s*\(([^)]*)\)$", main)
        if m:
            old, new = _words(m.group(1)), _words(m.group(2))
        else:
            old, new = _words(main)[:1], _words(main)[1:2]
        if opts or len(old) != len(new):
            self.note(line, "rename form not traced")
            return
        if any(_WILDCARD.search(w) for w in old + new):
            pairs = self.rename_pattern(old, new)
            if pairs is None:
                self.note(line, "rename form not traced")
                return
            old, new = [o for o, _ in pairs], [n for _, n in pairs]
        cols = [self.col(o) for o in old]
        for o in old:
            self.data.cols.pop(o, None)
        for n, c in zip(new, cols, strict=False):
            if c is not None:
                self.data.cols[n] = c

    def rename_pattern(self, old: list[str], new: list[str]) -> list[tuple[str, str]] | None:
        """``rename a_* b_*_x``: each ``*``/``?`` of the old name is copied, in order, into the new one. None when the
        wildcards do not correspond (other forms of Stata's rename group)."""
        pairs: list[tuple[str, str]] = []
        for o, n in zip(old, new, strict=True):
            wild_o, wild_n = re.findall(r"[*?]", o), re.findall(r"[*?]", n)
            if wild_o != wild_n or "~" in o + n or "#" in o + n:
                return None
            pattern = re.compile(
                "^" + "".join("(.*)" if c == "*" else "(.)" if c == "?" else re.escape(c) for c in o) + "$"
            )
            parts = re.split(r"[*?]", n)
            for name in list(self.data.cols):
                m = pattern.match(name)
                if m:
                    target = parts[0] + "".join(g + p for g, p in zip(m.groups(), parts[1:], strict=True))
                    pairs.append((name, target))
        return pairs

    def c_levelsof(self, line, rest, by, locals_):
        _, opts = _split_options(rest)
        name = _option(opts, "local:3")
        if name:
            locals_[name.strip()] = FROM_DATA
            self.mark_from_data(name.strip(), line)

    def c_drop(self, line, rest, by, locals_, keep=False):
        body, cond = _qualifiers(rest)
        if cond or not body:
            if cond:
                self.data.conditions |= self.refs_of(_names(cond) + by)
            return
        names = self.varlist(body, line)
        if keep:
            self.data.cols = {n: self.col(n) or _Col(frozenset(), "") for n in names}
            self.data.bases = []
        else:
            for n in names:
                self.data.cols.pop(n, None)

    def c_keep(self, line, rest, by, locals_):
        self.c_drop(line, rest, by, locals_, keep=True)

    def c_recode(self, line, rest, by, locals_):
        main, opts = _split_options(rest)
        body, cond = _qualifiers(main)
        names = self.varlist(re.split(r"\(", body, maxsplit=1)[0], line)
        new = _option(opts, "generate:3")
        targets = _words(new) if new else names
        for o, n in zip(names, targets, strict=False):
            self.write(n, self.refs_of([o] + _names(cond) + by), line, extend=not new)

    def c_destring(self, line, rest, by, locals_):
        main, opts = _split_options(rest)
        names = self.varlist(main, line)
        new = _option(opts, "generate:3")
        if new:
            for o, n in zip(names, _words(new), strict=False):
                self.write(n, self.refs_of([o]), line)
        else:
            for n in names:
                self.col(n)

    def c_mvencode(self, line, rest, by, locals_):
        for n in self.varlist(_qualifiers(_split_options(rest)[0])[0], line):
            self.col(n)

    def c_use(self, line, rest, by, locals_):
        main, opts = _split_options(rest)
        m = re.match(r"(.*?)\busing\s+(.*)$", main)
        keep, path = (_words(m.group(1)), m.group(2)) if m else (None, main)
        body, cond = _qualifiers(path)
        self.data = self.load(body, line)
        if keep:
            self.data.cols = {n: self.col(n) for n in keep}
            self.data.bases = []
        if cond:
            self.data.conditions |= self.refs_of(_names(cond))

    def load(self, path: str, line: _Line) -> _Data:
        key = _path_key(path)
        if key in self.saved:
            return self.saved[key].frozen()
        stem = _stem(path)
        if stem in self.outputs or stem in {s.logical for s in self.saved.values() if s.logical}:
            logical = self.outputs.get(stem, stem)
            self.note(line, f"file {logical} read before it is saved: columns taken as references")
            return _Data(bases=[logical])
        return _Data(bases=[self.sources.get(stem, stem)])

    def c_save(self, line, rest, by, locals_):
        path = _split_options(rest)[0] or ""
        key = _path_key(path)
        if key.startswith("__tempfile"):
            self.saved[key] = _Saved(self.data.copy(), None)
            return
        stem = _stem(path)
        logical = self.outputs.get(stem, stem)
        self.saved[key] = _Saved(self.data.copy(), logical)

    def c_merge(self, line, rest, by, locals_, append=False):
        main, opts = _split_options(rest)
        m = re.match(r"(?:(?:1|m):(?:1|m)\s+)?(.*?)\s*\busing\s+(.*)$", main)
        if not m:
            self.note(line, "merge not understood")
            return
        keys, path = _words(m.group(1)), m.group(2).strip()
        other = self.load_for_merge(path, line)
        wanted = _option(opts, "keepusing:5") if not append else _option(opts, "keep")
        if wanted is not None:
            names = _words(wanted)
            cols = {
                n: other.cols.get(n) or (_Col(frozenset({f"{other.bases[0]}:{n}"}), "") if other.bases else None)
                for n in names
            }
            other = _Data({n: c for n, c in cols.items() if c is not None}, [], other.conditions)
        for k in keys:
            self.col(k)
        for n, c in other.cols.items():
            if n in self.data.cols and append:
                self.data.cols[n] = _Col(self.data.cols[n].refs | c.refs, self.data.cols[n].step or c.step)
            elif n not in self.data.cols or append:
                self.data.cols[n] = c
            elif _option(opts, "update") is not None or _option(opts, "replace") is not None:
                self.data.cols[n] = _Col(self.data.cols[n].refs | c.refs, c.step)
        for b in other.bases:
            if b not in self.data.bases:
                self.data.bases.append(b)
        self.data.conditions |= other.conditions

    def load_for_merge(self, path: str, line: _Line) -> _Data:
        return self.load(path, line)

    def c_append(self, line, rest, by, locals_):
        self.c_merge(line, rest, by, locals_, append=True)

    def c_collapse(self, line, rest, by, locals_):
        main, opts = _split_options(rest)
        body, cond = _qualifiers(main)
        group = _words(_option(opts, "by") or "")
        new: dict[str, _Col] = {}
        step = f"{line.file}:{line.number}"
        for part in re.split(r"\(\s*\w+\s*\)", body):
            for w in _words(part):
                if "=" in w:
                    target, _, source = w.partition("=")
                    new[target] = _Col(self.refs_of([source]), step)
                else:
                    for n in self.varlist(w, line):
                        new[n] = _Col(self.refs_of([n]), step)
        # `target = source` written with spaces
        for target, source in re.findall(r"([A-Za-z_]\w*)\s+=\s+([A-Za-z_]\w*)", body):
            new[target] = _Col(self.refs_of([source]), step)
            new.pop("=", None)
        for g in group:
            new[g] = _Col(self.refs_of([g]), self.data.cols.get(g, _Col(frozenset(), step)).step)
        conds = self.data.conditions | self.refs_of(_names(cond))
        self.data = _Data(new, [], conds)

    def c_groupfunction(self, line, rest, by, locals_):
        """World Bank ``groupfunction, sum(…) mean(…) by(…) norestore``: a collapse. Without ``norestore`` the data
        are restored and nothing changes."""
        main, opts = _split_options(rest)
        if _option(opts, "norestore:5") is None:
            return
        parts = [f"({k}) {v}" for k, v in opts.items() if k not in {"by", "norestore"} and v]
        by_ = _option(opts, "by")
        self.c_collapse(line, " ".join(parts) + (f", by({by_})" if by_ else ""), by, locals_)

    def c_decode(self, line, rest, by, locals_):
        main, opts = _split_options(rest)
        body, cond = _qualifiers(main)
        new = _option(opts, "generate:3")
        if not new:
            self.note(line, "decode without generate()")
            return
        self.write(_words(new)[0], self.refs_of(_words(body)[:1] + _names(cond)), line)

    def c_preserve(self, line, rest, by, locals_):
        self.stack.append(self.data.copy())

    def c_restore(self, line, rest, by, locals_):
        if self.stack:
            self.data = self.stack.pop()

    def c_clear(self, line, rest, by, locals_):
        self.data = _Data()

    def c_do(self, line, rest, by, locals_):
        path = _unquote(_split_options(rest)[0])
        target = self.find_do(path)
        if target is None:
            self.note(line, f"do-file not found: {path}")
            return
        self.run_file(target)

    def c_import(self, line, rest, by, locals_):
        main, opts = _split_options(rest)
        kind, _, path = main.partition(" ")
        path = re.sub(r"^\s*using\s+", "", path).strip()
        sheet = _unquote(_option(opts, "sheet") or "")
        stem = _stem(path)
        base = self.sources.get(f"{stem}:{sheet}".lower(), f"{stem}:{sheet}" if sheet else stem)
        self.data = _Data(bases=[self.sources.get(stem, base) if not sheet else base])


def _created(rest: str) -> tuple[str, ...]:
    """Columns an untraced command may write: ``gen(x)``, ``generate(x)``, or ``newvar =``."""
    out = [n for group in re.findall(r"\bgen\w*\(([^)]*)\)", rest) for n in re.findall(r"[A-Za-z_]\w*", group)]
    m = re.match(r"(?:\w+\s+)?([A-Za-z_]\w*)\s*=", rest)
    if m:
        out.append(m.group(1))
    return tuple(out)


_COMMANDS: dict[str, str] = {}
for names, handler in (
    (("g", "ge", "gen", "gene", "gener", "genera", "generat", "generate"), "gen"),
    (("replace",), "replace"),
    (("egen",), "egen"),
    (("clonevar",), "clonevar"),
    (("ren", "rena", "renam", "rename"), "rename"),
    (("drop",), "drop"),
    (("keep",), "keep"),
    (("recode",), "recode"),
    (("destring", "tostring"), "destring"),
    (("mvencode", "mvdecode"), "mvencode"),
    (("u", "us", "use"), "use"),
    (("sa", "sav", "save", "saveold"), "save"),
    (("mer", "merg", "merge"), "merge"),
    (("app", "appe", "appen", "append"), "append"),
    (("collapse",), "collapse"),
    (("preserve",), "preserve"),
    (("restore",), "restore"),
    (("clear",), "clear"),
    (("do", "run", "include"), "do"),
    (("import", "insheet"), "import"),
    (("groupfunction",), "groupfunction"),
    (("decode", "encode"), "decode"),
    (("levelsof",), "levelsof"),
):
    for n in names:
        _COMMANDS[n] = handler
_IGNORED = {
    "label",
    "la",
    "lab",
    "labe",
    "tab",
    "ta",
    "tabu",
    "tabul",
    "tabula",
    "tabulat",
    "tabulate",
    "tab1",
    "tab2",
    "tabstat",
    "sum",
    "su",
    "summ",
    "summa",
    "summar",
    "summari",
    "summariz",
    "summarize",
    "br",
    "browse",
    "di",
    "dis",
    "disp",
    "displ",
    "displa",
    "display",
    "assert",
    "isid",
    "sort",
    "gsort",
    "count",
    "format",
    "order",
    "set",
    "compare",
    "inspect",
    "ds",
    "d",
    "de",
    "des",
    "desc",
    "descr",
    "describ",
    "describe",
    "putexcel",
    "collect",
    "table",
    "export",
    "outsheet",
    "matrix",
    "mat",
    "exit",
    "list",
    "l",
    "li",
    "codebook",
    "cd",
    "sysdir",
    "adopath",
    "version",
    "log",
    "cap",
    "capture",
    "macro",
    "mac",
    "scalar",
    "sca",
    "pause",
    "more",
    "estimates",
    "est",
    "graph",
    "twoway",
    "tw",
    "histogram",
    "hist",
    "kdensity",
    "duplicates",
    "misstable",
    "notes",
    "note",
    "compress",
    "timer",
    "datasignature",
    "char",
    "xtset",
    "tsset",
    "svyset",
    "ereturn",
    "return",
    "creturn",
    "noi",
    "noisily",
    "qui",
    "quietly",
    "local",
    "global",
    "else",
    "end",
    "program",
    "mata",
    "cls",
    "fre",
    "corr",
    "correlate",
    "pwcorr",
    "reg",
    "regress",
    "tabout",
    "erase",
    "rm",
    "mkdir",
    "shell",
    "!",
    "file",
    "translate",
    "putdocx",
    "putpdf",
    "unab",
    "confirm",
    "about",
    "query",
    "clist",
    "egenmore",
    "pctile",
    "sp_groupfunction",
    "ssc",
    "cf",
    "ci",
    "proportion",
    "dfbeta",
    "net",
    "which",
    "help",
}


def _command(cmd: str):
    if cmd in _COMMANDS:
        return _COMMANDS[cmd]
    if cmd in _IGNORED:
        return "ignore"
    return None


_PREFIX = re.compile(
    r"^(qui(?:e(?:t(?:l(?:y)?)?)?)?|cap(?:t(?:u(?:r(?:e)?)?)?)?|noi(?:s(?:i(?:l(?:y)?)?)?)?)\b\s*:?\s*"
)


def _drop_prefixes(text: str) -> str:
    while True:
        new = _PREFIX.sub("", text)
        if new == text:
            return text
        text = new


def _by_prefix(text: str) -> tuple[list[str], str]:
    m = re.match(r"(?:bys(?:o(?:r(?:t)?)?)?|by)\s+([^:]*):\s*(.*)$", text, re.S)
    if not m:
        return [], text
    group = re.sub(r"[()]", " ", m.group(1).split(",")[0])
    return _words(group), m.group(2)


def _body(lines: list[_Line], i: int) -> tuple[list[_Line], int]:
    """Lines between the ``{`` ending lines[i] and its matching ``}``; index of the closing line."""
    depth, j = 1, i + 1
    while j < len(lines):
        t = lines[j].text
        opens = t.endswith("{")
        closes = t.startswith("}")
        if closes:
            depth -= 1
            if depth == 0:
                return lines[i + 1 : j], j
        if opens:
            depth += 1
        j += 1
    return lines[i + 1 :], len(lines) - 1


def _words(s: str) -> list[str]:
    return [w for w in re.findall(r'"[^"]*"|\S+', s or "") if w]


def _numlist(s: str) -> list[str]:
    s = s.strip()
    m = re.fullmatch(r"(-?\d+)\s*\(\s*(-?\d+)\s*\)\s*(-?\d+)", s)
    if m:
        a, step, b = map(int, m.groups())
        return [str(x) for x in range(a, b + (1 if step > 0 else -1), step)] if step else []
    m = re.fullmatch(r"(-?\d+)\s*/\s*(-?\d+)", s)
    if m:
        a, b = map(int, m.groups())
        return [str(x) for x in range(a, b + 1)]
    words = s.split()
    return words if all(re.fullmatch(r"-?\d+(\.\d+)?", w) for w in words) else []


def _number(v):
    return int(v) if isinstance(v, float) and v.is_integer() else v


def _path_key(path: str) -> str:
    p = _unquote(path.strip())
    p = p.split(",")[0].strip()
    name = PureWindowsPath(p).name or p
    name = re.sub(r"\.dta$", "", name, flags=re.I)
    return name.lower()


def _stem(path: str) -> str:
    p = _unquote(str(path).strip())
    name = PureWindowsPath(p).name or p
    return re.sub(r"\.(dta|xlsx?|xlsm|csv|txt)$", "", name, flags=re.I).lower() if ":" not in name else name.lower()


def trace_do_files(
    paths,
    *,
    macros: dict[str, str] | None = None,
    sources: dict[str, str] | None = None,
    outputs: dict[str, str] | None = None,
    roots=None,
    source_columns: dict[str, list[str]] | None = None,
) -> StataTrace:
    """Trace the do-files ``paths`` in order (``do`` lines are followed, searched under ``roots`` — by default the
    directories of ``paths``).

    ``macros`` overrides the ``global`` assignments of the do-files (local paths, simulation year).
    ``sources``: input file (path or base name) → reference prefix (``"EBNCV2021_Individuals.dta"`` →
    ``"ENBCV.Individuals"``); an Excel sheet is keyed ``"file:sheet"``. ``outputs``: logical file → saved file.
    ``source_columns``: reference prefix → its column names (read from the file headers by the caller), used to
    expand wildcards (``sect_*``) on columns not read yet.
    """
    paths = [Path(p) for p in ([paths] if isinstance(paths, (str, Path)) else paths)]
    roots = [Path(r) for r in roots] if roots else sorted({p.parent for p in paths})
    tracer = _Tracer(
        macros or {}, sources or {}, outputs or {}, roots, {k: tuple(v) for k, v in (source_columns or {}).items()}
    )
    for p in paths:
        tracer.run_file(p)
    columns: list[Column] = []
    for saved in tracer.saved.values():
        if not saved.logical:
            continue
        condition = ", ".join(sorted(saved.data.conditions))
        for name, col in saved.data.cols.items():
            columns.append(
                Column(
                    file=saved.logical,
                    name=name,
                    step=col.step or "",
                    status="unverified",
                    inputs=tuple(sorted(col.refs)),
                    condition=condition,
                    note=NOTE,
                )
            )
    return StataTrace(Lineage(columns), tuple(tracer.untraced), tuple(tracer.read))
