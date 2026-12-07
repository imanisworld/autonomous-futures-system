"""Price-range checks must use the canonical futures root, not character stripping."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from webhook.payload import AlertPayload


def _payload(ticker: str, close: float) -> AlertPayload:
    return AlertPayload(
        ticker=ticker,
        timestamp="2026-05-23T14:30:00Z",
        open=close,
        high=close,
        low=close,
        close=close,
    )


@pytest.mark.parametrize(
    "ticker",
    [
        "MNQ1!",
        "mnq1!",
        "MNQU2026",
        "MNQH2026",
        "CME_MINI:MNQ1!",
        "CME:MNQU2026",
    ],
)
def test_continuous_dated_and_prefixed_mnq_roots_reject_impossible_prices(ticker):
    with pytest.raises(ValidationError, match="outside the expected range"):
        _payload(ticker, 100.0)
    accepted = _payload(ticker, 25000.0)
    assert accepted.ticker == ticker


@pytest.mark.parametrize(
    "ticker",
    ["MES1!", "MESU2026", "CME_MINI:MESZ6"],
)
def test_mes_contract_forms_keep_the_mes_price_range(ticker):
    with pytest.raises(ValidationError, match="outside the expected range"):
        _payload(ticker, 100.0)
    _payload(ticker, 5000.0)


def test_full_size_es_and_nq_contracts_keep_their_ranges():
    with pytest.raises(ValidationError, match="outside the expected range"):
        _payload("ES1!", 100.0)
    with pytest.raises(ValidationError, match="outside the expected range"):
        _payload("NQU2026", 100.0)
    _payload("ESH2026", 5000.0)
    _payload("CME_MINI:NQ1!", 20000.0)


def test_equities_that_share_letters_are_not_treated_as_futures_roots():
    # ESTC is not ES. A price outside the ES range must still be accepted.
    _payload("ESTC", 100.0)
    _payload("AAPL", 150.0)
    _payload("NQXX", 10.0)
