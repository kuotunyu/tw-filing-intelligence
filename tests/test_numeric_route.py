"""The F4 numeric route.

The property that matters most: the route parses the *question*, never the gold record. A gold
record names the exact row in ``structured_source_key``, and a route that read it would answer
every question perfectly and measure nothing. So these tests hand it question text only.

The second property: it refuses rather than half-answers. A figure that is precise, correctly
cited, and only part of what was asked is the worst failure available here, because everything
about it looks trustworthy.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from twfi.numeric.route import answer_numerically, parse_question
from twfi.numeric.store import CompanyRow, LineItem, NumericStore


@pytest.fixture()
def store() -> NumericStore:
    with NumericStore() as opened:
        opened.add_companies([CompanyRow(code="1301", name="台塑", industry_schema="general")])
        opened.add_line_items(
            [
                LineItem(
                    company_code="1301",
                    period=period,
                    statement="balance",
                    basis="consolidated",
                    industry_schema="general",
                    account=account,
                    value=Decimal(value) if value is not None else None,
                    unit="千元",
                    currency="TWD",
                    source_kind="extracted_table",
                    source_ref=f"1301-{period}|{account}",
                )
                for account, period, value in (
                    ("資產總計", "FY2023", "530738356"),
                    ("資產總計", "FY2022", "511254407"),
                    ("負債總計", "FY2023", "183378211"),
                    # Synthetic split. Both the correct and the spurious denominator exist.
                    ("非流動資產", "FY2024", "60"),
                    ("流動資產", "FY2024", "40"),
                    ("資產總計", "FY2024", "100"),
                    ("非流動負債", "FY2024", "80"),
                    ("流動負債", "FY2024", "20"),
                    ("負債總計", "FY2024", "100"),
                    ("非流動資產", "FY2023", "50"),
                    ("權益總計", "FY2024", "75"),
                    ("權益總計", "FY2023", "65"),
                    ("保留盈餘", "FY2024", None),
                )
            ]
        )
        yield opened


# ------------------------------------------------------------------ parsing


def test_company_period_and_account_come_from_the_question() -> None:
    parsed = parse_question("台塑民國112年度的資產總計是多少？")
    assert parsed is not None
    assert (parsed.company_code, parsed.period, parsed.account) == ("1301", "FY2023", "資產總計")


def test_a_western_year_parses_too() -> None:
    parsed = parse_question("台塑 FY2023 的資產總計是多少？")
    assert parsed is not None and parsed.period == "FY2023"


def test_an_alternative_spelling_maps_to_the_same_account() -> None:
    """Two issuers write the same line differently and a question uses its filing's wording."""
    parsed = parse_question("台塑民國112年度的資產總額是多少？")
    assert parsed is not None and parsed.account == "資產總計"


def test_a_question_naming_no_known_company_is_refused() -> None:
    assert parse_question("某公司民國112年度的資產總計是多少？") is None


def test_a_question_naming_no_period_is_refused() -> None:
    assert parse_question("台塑的資產總計是多少？") is None


def test_a_narrative_question_is_refused_rather_than_guessed() -> None:
    assert parse_question("台塑民國112年度是否有現金不足額情形？") is None


def test_a_ratio_question_keeps_the_order_it_was_asked_in() -> None:
    """Reversing numerator and denominator inverts the answer."""
    parsed = parse_question("台塑民國112年度的負債總計佔資產總計的比率是多少？")
    assert parsed is not None
    assert parsed.kind == "ratio"
    assert parsed.accounts[:2] == ("負債總計", "資產總計")


def test_nested_spelling_does_not_add_an_account_to_a_lookup() -> None:
    parsed = parse_question("台塑 FY2024 的非流動資產是多少？")
    assert parsed is not None and parsed.accounts == ("非流動資產",)


@pytest.mark.parametrize(
    "wording",
    [
        "非流動資產佔比是多少？",
        "非流動資產除以未知科目是多少？",
        "非流動資產和總資產各是多少？",
        "非流動資產佔總資產或未知科目多少？",
        "非流動負債的比率是多少？",
        "非流動資產占未知科目的比例是多少？",
        "非流動資產占未知科目的比例，資產總計是多少？",
        "非流動資產和流動資產的比重是多少？",
        "非流動資產與流動資產分別佔總資產多少？",
        "非流動資產佔總資產或總負債多少？",
        "非流動資產佔總資產的比率較前一年成長多少？",
        "資產總計佔總資產多少？",
    ],
)
def test_an_unclear_ratio_is_refused_instead_of_returning_a_lookup(wording: str) -> None:
    assert parse_question(f"台塑 FY2024 的{wording}") is None


@pytest.mark.parametrize(
    "wording",
    [
        "現金占資產總計的比率",
        "營業成本占營業費用的比率",
        "存貨減流動資產占流動負債的比率",
        "流動資產減存貨占流動負債的比率",
        "流動資產占總資產（權益總計）",
        "流動資產及流動負債",
        "營業收入減營業成本",
        "資產總計為多少，負債總計為多少",
        "營業收入與營業成本較前一年增加多少",
        "非流動資產的變動比率及金額",
        "負債及權益總計",
        "其他流動資產",
        "待出售非流動資產",
        "歸屬於母公司業主之權益總計",
        "某部門營業收入",
        "稅後淨利率",
        "總資產報酬率",
        "股價淨值比",
        "每股淨值",
    ],
)
def test_partial_matches_are_not_supported_figures(wording: str) -> None:
    assert parse_question(f"台塑 FY2024 的{wording}？") is None


@pytest.mark.parametrize(
    "question",
    [
        "台塑與中華電信的112年度營業收入",
        "台塑化112年度營業收入",
        "台塑112年度個體財報資產總計",
        "台塑112年第3季營業收入",
        "台塑 FY2023 Q2 營收",
        "台塑112年上半年營業收入",
        "台塑112年6月30日資產總計",
        "台塑111年度及112年度的資產總計",
        "台塑111、112年度的資產總計",
        "台塑112年度營業收入較110年度的成長率",
        "台塑111年度營業收入較112年度的成長率",
        "台塑112年度營業收入與111年度成長率",
    ],
)
def test_unsupported_scope_does_not_default_to_one_consolidated_year(question: str) -> None:
    assert parse_question(question) is None


@pytest.mark.parametrize("link", ["佔", "占", "除以", "÷", "/"])
def test_explicit_ratio_does_not_require_a_trailing_keyword(link: str) -> None:
    parsed = parse_question(f"台塑 FY2024 非流動資產{link}總資產是多少？")
    assert parsed is not None and parsed.kind == "ratio"
    assert parsed.accounts == ("非流動資產", "資產總計")


def test_a_multi_figure_question_is_refused() -> None:
    """One lookup returns one figure; answering half of a two-part question looks trustworthy."""
    assert parse_question("台塑的資產總計，民國111年度與民國112年度分別是多少？") is None
    assert parse_question("台塑民國112年度的資產總計是多少，同年度的負債總計是多少？") is None


# ------------------------------------------------------------------ answering


def test_a_lookup_returns_the_stored_figure(store: NumericStore) -> None:
    answer = answer_numerically("台塑民國112年度的資產總計是多少？", store)
    assert answer.ok
    assert answer.value == Decimal("530738356")
    assert answer.unit == "千元"


def test_a_lookup_carries_its_source(store: NumericStore) -> None:
    """A figure that cannot be traced back to a row is not evidence."""
    answer = answer_numerically("台塑民國112年度的資產總計是多少？", store)
    assert answer.source_refs and "1301-FY2023" in answer.source_refs[0]


def test_a_ratio_carries_its_formula_and_operands(store: NumericStore) -> None:
    """Protocol 2.4: a derived figure without its derivation is a number to be trusted."""
    answer = answer_numerically("台塑民國112年度的負債總計佔資產總計的比率是多少？", store)
    assert answer.ok
    assert answer.value == pytest.approx(Decimal("34.55"), abs=Decimal("0.01"))
    assert answer.formula
    assert len(answer.operands) == 2


@pytest.mark.parametrize(
    ("wording", "numerator", "denominator", "expected"),
    [
        ("非流動資產佔資產總計", "非流動資產", "資產總計", "60.00"),
        ("非流動負債占總負債", "非流動負債", "負債總計", "80.00"),
        ("流動資產佔總資產", "流動資產", "資產總計", "40.00"),
        ("流動負債占負債總額", "流動負債", "負債總計", "20.00"),
        ("非流動資產佔流動資產", "非流動資產", "流動資產", "150.00"),
        ("流動資產佔非流動資產", "流動資產", "非流動資產", "66.67"),
        ("非流動負債 對 負債總額", "非流動負債", "負債總計", "80.00"),
        ("非流動資產 / 總資產", "非流動資產", "資產總計", "60.00"),
        ("總資產中，非流動資產占比", "非流動資產", "資產總計", "60.00"),
        ("以總負債為分母，非流動負債", "非流動負債", "負債總計", "80.00"),
        ("流動資產相對於總資產", "流動資產", "資產總計", "40.00"),
        ("非流動資產占總資產（即資產總計）", "非流動資產", "資產總計", "60.00"),
    ],
)
def test_ratio_uses_exactly_the_two_named_accounts(
    store: NumericStore, wording: str, numerator: str, denominator: str, expected: str
) -> None:
    question = f"台塑民國113年度的{wording}的比率是多少？"
    parsed = parse_question(question)
    assert parsed is not None and parsed.accounts == (numerator, denominator)
    answer = answer_numerically(question, store)
    assert answer.value == Decimal(expected) and answer.unit == "%"
    assert answer.formula.startswith(f"{numerator} ÷ {denominator} × 100")
    assert answer.source_refs == (
        f"1301 FY2024 {numerator} [extracted_table:1301-FY2024|{numerator}]",
        f"1301 FY2024 {denominator} [extracted_table:1301-FY2024|{denominator}]",
    )


def test_a_growth_question_uses_the_previous_period(store: NumericStore) -> None:
    answer = answer_numerically("台塑民國112年度的資產總計較前一年度成長多少？", store)
    assert answer.ok
    assert answer.value == pytest.approx(Decimal("3.81"), abs=Decimal("0.01"))


@pytest.mark.parametrize(
    ("question", "expected", "unit"),
    [
        ("台塑2024年度的權益變動表中，股東權益總計是多少？", "75", "千元"),
        ("台塑113年12月31日的流動資產總計是多少？", "40", "千元"),
        ("台塑113年度的非流動資產總計是多少？", "60", "千元"),
        ("台塑 FY2024 資產總計（即資產總額）是多少？", "100", "千元"),
        ("台塑113年度總負債占資產總計的比率？（負債總計以合併報表為準）", "100", "%"),
        ("台塑113年度非流動資產的變動比率是多少？", "20", "%"),
        ("台塑相較112年度，113年度非流動資產成長率", "20", "%"),
        ("台塑113年度非流動資產成長金額", "10", "千元"),
        ("台塑113年度非流動資產成長多少千元？", "10", "千元"),
        ("台塑113年度非流動資產比112年度增加了多少？", "10", "千元"),
    ],
)
def test_annual_question_keeps_its_scope_and_units(
    question: str, expected: str, unit: str, store: NumericStore
) -> None:
    answer = answer_numerically(question, store)
    assert answer.period == "FY2024"
    assert answer.value == Decimal(expected)
    assert answer.unit == unit


def test_a_missing_figure_refuses_with_a_reason(store: NumericStore) -> None:
    """ "cannot parse" and "not in the store" are different findings about the route."""
    answer = answer_numerically("台塑民國112年度的營業收入是多少？", store)
    assert not answer.ok
    assert "營業收入" in answer.refusal


def test_an_empty_cell_refuses_with_a_reason(store: NumericStore) -> None:
    answer = answer_numerically("台塑 FY2024 保留盈餘是多少？", store)
    assert not answer.ok and "保留盈餘" in answer.refusal


def test_an_unparseable_question_refuses_differently(store: NumericStore) -> None:
    answer = answer_numerically("台塑的董事長是誰？", store)
    assert not answer.ok
    assert "names no company" in answer.refusal


def test_a_refusal_renders_as_the_contract_expects(store: NumericStore) -> None:
    assert answer_numerically("台塑的董事長是誰？", store).as_text() == "無法回答"


def test_a_figure_renders_without_spurious_decimals(store: NumericStore) -> None:
    assert answer_numerically("台塑民國112年度的資產總計是多少？", store).as_text() == "530,738,356"


# --------------------------------------------- a change: as a percentage or as an amount


def test_a_change_asked_as_a_proportion_is_a_percentage() -> None:
    assert (
        parse_question("台塑民國112年度的非流動負債，較前一年度的變動比例是多少？").kind == "growth"
    )


def test_a_change_asked_as_an_amount_is_a_difference() -> None:
    """「增加了多少」 wants 735,913, not 0.14 -- same shape of question, different answer."""
    parsed = parse_question("台塑的資產總計，民國112年度較民國111年度增加了多少？")
    assert parsed.kind == "delta"


def test_a_difference_returns_the_amount_and_keeps_the_unit(store: NumericStore) -> None:
    """Reading every change as a growth rate answered DEV-0015 with 0.14 from correct operands."""
    answer = answer_numerically("台塑的資產總計，民國112年度較民國111年度增加了多少？", store)
    assert answer.ok
    assert answer.value == Decimal("19483949")
    assert answer.unit == "千元"


# ------------------------------------- an account named only as a rate's denominator


def test_an_account_inside_a_per_unit_gloss_is_not_the_subject() -> None:
    """DEV-0011: 「碳排放強度（每百萬元營收的排放公噸數）」 is not a question about 營收."""
    assert parse_question("台塑民國112年度的碳排放強度（每百萬元營收的排放公噸數）是多少？") is None


def test_the_gloss_rule_holds_even_when_the_store_has_the_figure() -> None:
    """The gold-keyed store hid this by not holding 營業收入; a fuller store does hold it.

    The failure this pins is the expensive kind: a real figure, correctly cited, returned as the
    answer to a question about something else entirely.
    """
    with NumericStore() as opened:
        opened.add_companies([CompanyRow(code="1301", name="台塑", industry_schema="general")])
        opened.add_line_items(
            [
                LineItem(
                    company_code="1301",
                    period="FY2023",
                    statement="income",
                    basis="consolidated",
                    industry_schema="general",
                    account="營業收入",
                    value=Decimal("199138777"),
                    unit="千元",
                    currency="TWD",
                    source_kind="extracted_text_row",
                    source_ref="1301-FY2023-AR|p189|營業收入|112年度",
                )
            ]
        )
        answer = answer_numerically(
            "台塑民國112年度的碳排放強度（每百萬元營收的排放公噸數）是多少？", opened
        )
        assert not answer.ok
        assert answer.as_text() == "無法回答"


def test_an_account_named_outside_a_gloss_still_matches(store: NumericStore) -> None:
    """The gloss rule must not suppress a question that genuinely asks for the account."""
    answer = answer_numerically("台塑民國112年度的資產總計（每股計算）是多少？", store)
    assert answer.ok


def test_the_gloss_rule_does_not_swallow_an_unbracketed_question(store: NumericStore) -> None:
    """An earlier unbracketed pattern stripped 「每年財報的資產總計是多少？」 and refused a real
    question. Suppressing a genuine lookup is worse than missing an unbracketed gloss."""
    answer = answer_numerically("台塑民國112年度每年財報的資產總計是多少？", store)
    assert answer.ok
    assert answer.value == Decimal("530738356")
