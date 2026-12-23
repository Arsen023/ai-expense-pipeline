"""Tests for the policy, duplicates and retry logic. No AI calls are made."""
from decimal import Decimal

import httpx2
import pytest
from google.genai import errors

import extractor as ex
from main import find_duplicates, run
from models import Category, Claim, Extraction
from policy import decide


def claim(amount, id=1, description="x"):
    return Claim(id=id, employee="Ana", submitted_date="2026-12-01",
                 amount_eur=Decimal(str(amount)), description=description, document="a.pdf")


def item(category, amount, **flags):
    return {"description": "Item", "amount": amount, "category": category,
            "is_alcohol": False, "is_personal": False, **flags}


def doc(*items, **fields):
    data = dict(
        readable=True, is_credit_note=False, vendor="Shop", document_number="1/2026",
        document_date="2026-12-01", document_time="12:00", currency="EUR",
        total=sum(i["amount"] for i in items), total_eur=None, line_items=list(items),
        nights=None, transport_type="none", is_client_meal=False, client_name=None,
        has_business_purpose=True, purpose_note="ok", matches_description=True,
        mismatch_note=None,
    )
    return Extraction.model_validate({**data, **fields})


CLIENT = dict(is_client_meal=True, client_name="Beta")
CASES = [
    ("meal at limit", 30, doc(item("meal", 30)), "APPROVED"),
    ("meal over limit", 30.01, doc(item("meal", 30.01)), "REJECTED"),
    ("client meal at limit", 80, doc(item("meal", 80), **CLIENT), "APPROVED"),
    ("client meal over limit", 80.5, doc(item("meal", 80.5), **CLIENT), "REJECTED"),
    ("client without name", 60, doc(item("meal", 60), is_client_meal=True), "REJECTED"),
    ("alcohol", 12, doc(item("meal", 12, is_alcohol=True), **CLIENT), "REJECTED"),
    ("personal", 90, doc(item("other", 90, is_personal=True)), "REJECTED"),
    ("purchase at limit", 200, doc(item("equipment", 200)), "APPROVED"),
    ("purchase over limit", 200.01, doc(item("software", 200.01)), "MANUAL_REVIEW"),
    ("no purpose", 60, doc(item("services", 60), has_business_purpose=False), "REJECTED"),
    ("public transport", 30, doc(item("transport", 30), transport_type="public",
                                 has_business_purpose=False), "APPROVED"),
    ("taxi by day", 14, doc(item("transport", 14), transport_type="taxi"), "APPROVED"),
    ("taxi at night", 12, doc(item("transport", 12), transport_type="taxi",
                              document_time="03:10"), "MANUAL_REVIEW"),
    ("wrong amount", 30, doc(item("transport", 10), transport_type="public"), "REJECTED"),
    ("two nights at 150", 300, doc(item("accommodation", 150), item("accommodation", 150),
                                   nights=2), "REJECTED"),
    ("dinner not in night price", 140, doc(item("accommodation", 110), item("meal", 20),
                                           item("transport", 10), nights=1), "APPROVED"),
    ("credit note", -20, doc(item("equipment", -20), is_credit_note=True), "MANUAL_REVIEW"),
    ("foreign currency", 10, doc(item("meal", 1200), currency="RSD"), "MANUAL_REVIEW"),
    ("items do not add up", 50, doc(item("equipment", 40), total=50), "MANUAL_REVIEW"),
    ("unreadable", 50, doc(item("equipment", 50), readable=False), "MANUAL_REVIEW"),
]


@pytest.mark.parametrize("name,amount,document,expected", CASES, ids=[c[0] for c in CASES])
def test_policy(name, amount, document, expected):
    assert decide(claim(amount), document, []).decision.value == expected


def test_duplicate_goes_to_review_and_names_the_other_claim():
    result = decide(claim(18), doc(item("meal", 18)), [23])
    assert result.decision.value == "MANUAL_REVIEW" and "23" in result.reasoning


def test_category_is_the_largest_total_not_the_largest_item():
    document = doc(item("equipment", 50), item("software", 30), item("software", 30))
    assert decide(claim(110), document, []).category is Category.SOFTWARE


def test_duplicates_by_file_and_by_document_number():
    a, b = doc(item("meal", 1)), doc(item("meal", 1), vendor="SHOP ")
    c = doc(item("meal", 1), document_number="2/2026")
    found = find_duplicates({1: "h1", 2: "h2", 3: "h3", 4: "h3"}, {1: a, 2: b, 3: c})
    assert found == {1: [2], 2: [1], 3: [4], 4: [3]}


class FakeModels:
    def __init__(self, answers):
        self.answers, self.calls = list(answers), 0

    def generate_content(self, **_):
        self.calls += 1
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return type("Response", (), {"text": answer})


def api_error(code, detail=""):
    return errors.APIError(code, {"error": {"code": code, "message": detail,
                                            "status": "X"}})


@pytest.fixture
def make(tmp_path, monkeypatch):
    monkeypatch.setattr(ex.time, "sleep", lambda _: None)

    def build(*answers):
        e = ex.Extractor("key", "model", 60, "policy", tmp_path)
        e.client = type("Client", (), {"models": FakeModels(answers)})
        return e
    return build


def test_retries_temporary_errors_then_uses_cache(make):
    good = doc(item("meal", 5)).model_dump_json()
    e = make(api_error(429), api_error(503), httpx2.ConnectError("x"), "not json", good)
    assert e.extract(claim(5), b"pdf").total == 5
    assert e.extract(claim(5), b"pdf").total == 5
    assert e.client.models.calls == 5


def test_daily_quota_stops_at_once(make):
    e = make(api_error(429, "GenerateRequestsPerDayPerProject"))
    with pytest.raises(ex.ServiceStopped):
        e.extract(claim(5), b"pdf")


def test_pipeline_survives_failures(make, tmp_path):
    (tmp_path / "a.pdf").write_bytes(b"pdf")
    results, complete = run([claim(5, id=1), claim(5, id=2)], tmp_path,
                            make(*[api_error(503)] * 12))
    assert not complete and [r.decision.value for r in results] == ["MANUAL_REVIEW"] * 2
