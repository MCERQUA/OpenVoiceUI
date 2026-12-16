"""Regression + negative-control tests for services.biz.takeoff.scrub_prices (host 078).

Verifies that verbatim architectural drawing text in `scope_rows[].source.quote` passes
while currency inside `source.quote`, non-string `source.quote`, and `quote` keys outside
`.source` still fail closed with HTTP 422 `price_content_refused`.
"""
import pytest

from services.biz.takeoff import TakeoffError, scrub_prices


def test_source_quote_drawing_text_excerpt_allowed():
    doc = {
        "tenant": "tenant-a",
        "job": "sample-job-20261214",
        "scope_rows": [
            {
                "id": "sr-1",
                "label": "Exterior walls",
                "source": {
                    "sheet": "A1.1",
                    "quote": "R-21 BATT INSULATION AT ALL 2X6 EXTERIOR WALLS",
                },
            }
        ],
    }
    assert scrub_prices(doc) == doc


@pytest.mark.parametrize(
    "bad_doc",
    [
        # Currency inside source.quote MUST still fail closed
        {"scope_rows": [{"source": {"sheet": "A1.1", "quote": "Allowance $1,250.00"}}]},
        {"scope_rows": [{"source": {"sheet": "A1.1", "quote": "Budget 500.00 USD"}}]},
        # Non-string source.quote (e.g. numeric price) MUST fail closed
        {"scope_rows": [{"source": {"sheet": "A1.1", "quote": 4500}}]},
        # quote key outside .source MUST still fail closed
        {"quote": "verbatim text"},
        {"items": [{"item_id": "x", "quote": "verbatim text"}]},
        {"items": [{"item_id": "x", "price": 100}]},
    ],
)
def test_price_scrubber_still_refuses_pricing_and_non_source_quote(bad_doc):
    with pytest.raises(TakeoffError) as exc_info:
        scrub_prices(bad_doc)
    assert exc_info.value.status == 422
    assert exc_info.value.code == "price_content_refused"
