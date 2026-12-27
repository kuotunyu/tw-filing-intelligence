"""The F4 numeric route: answer a figure question from the store, deterministically.

RQ2 asks whether official structured values through deterministic SQL beat putting the numbers
into an embedding and letting a model read them back. This is the first half of that comparison
-- the SQL side -- and the ladder's F4 rung.

**The question is parsed, never the gold record.** A gold record carries
``structured_source_key`` naming the exact row, and using it here would be answering the question
with the answer key: the route would look perfect and measure nothing. So company, period and
account are recovered from the question text alone, and a question this cannot parse is refused
rather than guessed.

**Templated SQL only.** Protocol 2.4 forbids an LLM writing SQL, and nothing here composes a
query from model output. The queries come from :mod:`twfi.numeric.sql_tools`, whose ``TEMPLATES``
tuple is the complete set the route may use -- anything a question needs beyond those five is a
template miss and is refused rather than improvised.

**Every derived figure carries its formula and operands.** Protocol 2.4 again, and it is what
separates this route from the model doing arithmetic in its head: 「34.55」 on its own is a
number to be trusted, while 「183,378,211 / 530,738,356 x 100」 is a claim anyone can check.

**Which store it reads decides what its number means.** ``numeric.duckdb`` holds the cells gold
names, so -- as ``twfi.numeric.historical`` says in its own docstring -- "the numeric route had
the figure it needed" is not a coverage finding there: it was arranged. ``numeric_broad.duckdb``
(``scripts/load_all_rows.py``) holds every classifiable row in the corpus and consults gold for
nothing, so it is the honest denominator. On dev the route scores 7/15 against the first and
11/15 against the second.

The gap is not only coverage. A store that holds the cells gold names holds *few* cells, and that
sparsity was silently standing in for correctness: two route bugs (D-044) were unreachable against
it and appeared the moment the fuller store could reach them. Sparse data hides parsing errors by
refusing before the error can be made.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

from twfi.errors import NumericRouteError, UnitMismatchError
from twfi.numeric.calculator import Computation
from twfi.numeric.sql_tools import (
    LookupResult,
    account_ratio,
    lookup,
    period_delta,
    period_growth,
)
from twfi.numeric.store import NumericStore
from twfi.protocol import COMPANIES

__all__ = ["NumericAnswer", "NumericQuestion", "answer_numerically", "parse_question"]

#: Company name to code, from the protocol's own list so the two cannot drift.
_COMPANY_BY_NAME: dict[str, str] = {company.name: company.code for company in COMPANIES}

#: Accounts the route can look up, and the spellings a question uses for them. Two issuers write
#: the same line differently (資產總額 / 資產總計), and a question uses whichever its filing does.
_ACCOUNTS: dict[str, tuple[str, ...]] = {
    "資產總計": ("資產總計", "資產總額", "總資產"),
    "負債總計": ("負債總計", "負債總額", "總負債"),
    "權益總計": ("權益總計", "權益總額", "股東權益總計", "淨值"),
    "保留盈餘": ("保留盈餘",),
    "營業收入": ("營業收入", "營收"),
    "營業成本": ("營業成本",),
    "本期淨利": ("本期淨利", "稅後淨利", "稅後純益"),
    "流動資產": ("流動資產", "流動資產總計", "流動資產總額"),
    "流動負債": ("流動負債", "流動負債總計", "流動負債總額"),
    "非流動資產": ("非流動資產", "非流動資產總計", "非流動資產總額"),
    "非流動負債": ("非流動負債", "非流動負債總計", "非流動負債總額"),
}
_ACCOUNT_BY_SPELLING = {
    spelling: account for account, spellings in _ACCOUNTS.items() for spelling in spellings
}
# A single left-to-right scan consumes the whole name (非流動資產), leaving a later,
# separately written 流動資產 available as an operand.
_ACCOUNT = re.compile(
    "|".join(re.escape(s) for s in sorted(_ACCOUNT_BY_SPELLING, key=len, reverse=True))
)
_ACCOUNT_NOTE = re.compile(
    rf"[（(]\s*(?:即|又稱)?(?P<name>{_ACCOUNT.pattern})\s*(?:以合併(?:財務)?報表為準)?[）)]"
)

# The templates use consolidated annual figures. Match the entire year token
# so 「2023年」 cannot be parsed as ROC year 023.
_PERIOD = re.compile(
    r"(?<!\d)(?:FY\s*(?P<fy>\d{4})(?!\d)|(?P<year>\d{4})\s*年|"
    r"(?:民國\s*)?(?P<roc>\d{2,3})\s*年)",
    re.IGNORECASE,
)
_BASE_YEAR = re.compile(r"(?:較|比)\s*$")
_OUT_OF_SCOPE = re.compile(
    r"季|半年|[Qq][1-4]|[Hh][12]|月|個體|個別(?:財務)?報表|母公司單獨|歸屬於?母公司|部門"
    r"|台塑(?:石)?化|\d{2,4}\s*[、至到~～]\s*\d{2,4}\s*年"
)
# Reject partial names, compound expressions and derived metrics.
_UNSUPPORTED_PREFIX = re.compile(
    r"(?:其他|待出售|每股|股價|加上?|減去?|扣除|與|及|或|和|[+＋−-])\s*[的之]?\s*$"
)
_UNSUPPORTED_SUFFIX = re.compile(
    r"\s*(?:率|報酬率|[周週]轉率|比(?=是|為|多少|[？?]|$)|加上?|減(?!少)|扣除|[+＋−-])"
)

#: Phrasings that ask for one figure as a share of another, and for a change between periods.
_RATIO = re.compile(r"佔|占|比率|比重|比例|百分比|除以|÷")
_RATIO_LINK = re.compile(r"\s*(?:所?[佔占]|相?對於?|除以|[/／÷])\s*(?:同期)?\s*")
_CHANGE = re.compile(r"成長|增減|變動|年增|增加|減少")
_AMOUNT = re.compile(r"金額|差額|(?:多少|幾)\s*(?:億|百萬|萬|千)?元")

#: A change can be asked for as a percentage or as an amount, and the two are different answers to
#: the same shape of question. 「變動比例是多少」 wants 39.11; 「增加了多少」 wants 735,913. Reading
#: every change as a percentage answered DEV-0015 with 0.14 when the store held both operands and
#: their difference was exactly the gold figure -- right data, wrong operation, and the result
#: looks like a confident answer rather than a miss.
_AS_PERCENTAGE = re.compile(r"比例|比率|率|幅度|百分比|成長|年增")

#: 「每百萬元營收的排放公噸數」 -- a 每-led gloss names the *denominator of a rate*, not the
#: quantity being asked for. Without this, 「碳排放強度（每百萬元營收的排放公噸數）」 matched 營收
#: and DEV-0011, a registered *unanswerable*, came back as 台塑's revenue: a real figure, correctly
#: cited, presented as a carbon-emission intensity. The gold-keyed store hid this by happening not
#: to hold that row; the whole-corpus store exposed it.
#:
#: This removes the gloss before accounts are matched, so an account named *only* inside one is
#: not treated as the subject. An account named outside it still matches, which is what keeps
#: 「每股盈餘」-style qualifiers from suppressing a legitimate question.
#:
#: **Parenthesised only, and that is a deliberate limit.** An unbracketed version -- 每 followed by
#: a bounded run of characters -- also strips 「台塑每年財報的資產總計是多少？」 down to nothing,
#: because 資產總計 sits inside the run and no comma stops it. Suppressing a real question is a
#: worse failure than missing an unbracketed gloss, and the observed case is bracketed. An
#: unbracketed 「每百萬元營收的排放公噸數」 would still slip through; that is recorded rather than
#: guessed at, because the fix needs to know where the noun phrase ends and this does not.
_PER_UNIT_GLOSS = re.compile(r"[（(]\s*每[^）)]{1,30}[）)]")

#: A question asking for more than one figure. 「分別是多少」 names two periods; a second
#: 「是多少」 names a second quantity.
#:
#: The ``lookup`` template returns one figure, and answering a two-figure question with one of
#: them is the worst shape of failure available here: it is precise, it is correctly cited, and
#: it is only half the answer. Measured on dev -- 「台塑民國112年度的資產總計是多少，同年度的
#: 現金流量比率是多少？」 got 530,738,356, which is right about the part it addressed and wrong
#: as an answer. Refusing hands the question to the generative path, which can at least attempt
#: both halves.
_MULTI_FIGURE = re.compile(
    r"分別|多少.*多少|(?:率|比例)[與及和]金額|金額[與及和](?:比率|比例|成長率)"
)


@dataclass(frozen=True, slots=True)
class NumericQuestion:
    """What a question asks for, recovered from its text alone."""

    company_code: str
    period: str
    accounts: tuple[str, ...]
    kind: str  # "lookup" | "ratio" | "growth" | "delta"

    @property
    def account(self) -> str:
        return self.accounts[0]


@dataclass(frozen=True, slots=True)
class NumericAnswer:
    """A figure the store can support, or a refusal that says why."""

    value: Decimal | None
    unit: str | None
    period: str | None
    formula: str = ""
    operands: tuple[str, ...] = ()
    source_refs: tuple[str, ...] = ()
    refusal: str = ""

    @property
    def ok(self) -> bool:
        return self.value is not None

    def as_text(self) -> str:
        """The answer as the ladder's contract wants it, or the refusal."""
        if self.value is None:
            return "無法回答"
        text = f"{self.value:,.2f}".rstrip("0").rstrip(".")
        return text

    def to_json(self) -> dict[str, object]:
        return {
            "value": str(self.value) if self.value is not None else None,
            "unit": self.unit,
            "period": self.period,
            "formula": self.formula,
            "operands": list(self.operands),
            "source_refs": list(self.source_refs),
            "refusal": self.refusal,
        }


def _annual_period(subject: str, *, change: bool) -> str | None:
    """A second year is supported only as the explicit previous-year baseline."""
    targets = []
    bases = []
    for match in _PERIOD.finditer(subject):
        year = match["fy"] or match["year"]
        number = int(year) if year else int(match["roc"]) + 1911
        if _BASE_YEAR.search(subject[: match.start()]):
            bases.append(number)
        else:
            targets.append(number)
    if len(targets) != 1:
        return None
    if bases and (not change or bases != [targets[0] - 1]):
        return None
    return f"FY{targets[0]}"


def _ratio_accounts(subject: str, matches: list[re.Match[str]]) -> tuple[str, str] | None:
    """Recover the direction from the link between the two account mentions."""
    if len(matches) != 2 or "或" in subject:
        return None
    first, second = matches
    a = _ACCOUNT_BY_SPELLING[first.group()]
    b = _ACCOUNT_BY_SPELLING[second.group()]
    if a == b:
        return None
    between = subject[first.end() : second.start()]
    if _RATIO_LINK.fullmatch(between):
        return a, b
    if re.fullmatch(r"\s*為分母[，,]?\s*", between):
        return b, a
    if re.fullmatch(r"\s*之?中[，,]?\s*", between) and re.match(
        r"\s*所?[佔占](?:比|多少)", subject[second.end() :]
    ):
        return b, a
    return None


def parse_question(question: str) -> NumericQuestion | None:
    """Recover company, period and accounts from the question text, or ``None``.

    ``None`` rather than a guess. A numeric route that guesses which account was meant produces a
    figure that is precise, cited, and about the wrong line -- the worst available failure, since
    everything about it looks trustworthy.
    """
    codes = {c for name, c in _COMPANY_BY_NAME.items() if name in question}
    if len(codes) != 1:
        return None
    (code,) = codes

    # Accounts are matched against the question with any per-unit gloss removed, so a name that
    # appears only as a rate's denominator does not become the subject. See _PER_UNIT_GLOSS.
    subject = _PER_UNIT_GLOSS.sub("", question).replace("權益變動表", "")
    if _OUT_OF_SCOPE.search(re.sub(r"12\s*月\s*31\s*日", "", subject)):
        return None
    change = bool(_CHANGE.search(subject))
    period = _annual_period(subject, change=change)
    if period is None or _MULTI_FIGURE.search(subject):
        return None

    # Ignore parenthetical aliases only if every named account also appears
    # in the question itself. An unrelated third operand must remain visible.
    bare = _ACCOUNT_NOTE.sub("", subject)
    if bare != subject:
        named = {_ACCOUNT_BY_SPELLING[m.group()] for m in _ACCOUNT.finditer(bare)}
        if all(_ACCOUNT_BY_SPELLING[m["name"]] in named for m in _ACCOUNT_NOTE.finditer(subject)):
            subject = bare
    matches = list(_ACCOUNT.finditer(subject))
    if not matches:
        return None
    for match in matches:
        if _UNSUPPORTED_PREFIX.search(subject[: match.start()]) or _UNSUPPORTED_SUFFIX.match(
            subject, match.end()
        ):
            return None
    ordered = tuple(dict.fromkeys(_ACCOUNT_BY_SPELLING[m.group()] for m in matches))

    # A slash directly following a named account can mean division. Do not
    # interpret the slashes inside a date elsewhere in the question that way.
    division = re.match(r"\s*[/／]", subject[matches[0].end() :])
    if change:
        # A change in one account (變動比例) still compares periods of that account.
        if len(ordered) != 1 or division or re.search(r"[佔占÷]|除以", subject):
            return None
        percentage = _AS_PERCENTAGE.search(subject) and not _AMOUNT.search(subject)
        kind = "growth" if percentage else "delta"
    elif _RATIO.search(subject) or division:
        # Only two explicitly linked operands establish a direction. A missing or
        # ambiguous denominator must never fall through to a single-figure lookup.
        ratio_accounts = _ratio_accounts(subject, matches)
        if ratio_accounts is None:
            return None
        ordered = ratio_accounts
        kind = "ratio"
    else:
        if len(ordered) != 1:
            return None
        kind = "lookup"
    return NumericQuestion(company_code=code, period=period, accounts=ordered, kind=kind)


def _figure(store: NumericStore, code: str, period: str, account: str) -> LookupResult | None:
    """One figure through the templated lookup, or ``None`` if the store has not got it."""
    try:
        return lookup(store, code, account, period)
    except (NumericRouteError, UnitMismatchError):
        return None


def answer_numerically(question: str, store: NumericStore) -> NumericAnswer:
    """Answer a figure question from the store, or refuse with a reason.

    Refusals are specific on purpose. "cannot parse the question" and "the store does not hold
    that figure" are different findings about the route, and a single "no" would merge a parsing
    limit with a coverage limit.
    """
    parsed = parse_question(question)
    if parsed is None:
        return NumericAnswer(
            value=None,
            unit=None,
            period=None,
            refusal=(
                "the question names no company, period or account unambiguously, "
                "or falls outside a single supported annual calculation"
            ),
        )

    try:
        if parsed.kind == "ratio" and len(parsed.accounts) >= 2:
            computed = account_ratio(
                store, parsed.company_code, parsed.accounts[0], parsed.accounts[1], parsed.period
            )
            return _from_computation(computed, parsed.period)
        if parsed.kind in {"growth", "delta"}:
            earlier = f"FY{int(parsed.period[2:]) - 1}"
            template = period_growth if parsed.kind == "growth" else period_delta
            computed = template(store, parsed.company_code, parsed.account, parsed.period, earlier)
            return _from_computation(computed, parsed.period)
    except (NumericRouteError, UnitMismatchError) as exc:
        return NumericAnswer(
            value=None, unit=None, period=parsed.period, refusal=f"{type(exc).__name__}: {exc}"
        )

    found = _figure(store, parsed.company_code, parsed.period, parsed.account)
    if found is None:
        return NumericAnswer(
            value=None,
            unit=None,
            period=parsed.period,
            refusal=(
                f"the store holds no {parsed.account} for {parsed.company_code} {parsed.period}"
            ),
        )
    item = found.item
    if not item.is_usable:
        return NumericAnswer(
            value=None,
            unit=None,
            period=parsed.period,
            refusal=f"{parsed.account} requires a value and a uniform stated unit",
        )
    return NumericAnswer(
        value=item.value,
        unit=item.unit,
        period=parsed.period,
        formula=parsed.account,
        operands=(f"{parsed.account}={item.value}",),
        source_refs=found.citations(),
    )


def _from_computation(computation: Computation, period: str) -> NumericAnswer:
    return NumericAnswer(
        value=computation.value,
        unit=computation.unit,
        period=period,
        formula=computation.formula,
        operands=tuple(operand.render() for operand in computation.operands),
        source_refs=computation.citations(),
    )
