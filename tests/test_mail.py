from datetime import datetime, timezone

import pytest

from app.mail import compose

BOOKING = {
    "id": "e6c2726da8b6452f933d825a1e12395c",
    "renter_id": "renter",
    "start_at": datetime(2026, 12, 20, 2, 0, tzinfo=timezone.utc),
    "end_at": datetime(2026, 12, 22, 2, 0, tzinfo=timezone.utc),
    "payment_method": "khqr",
    "rental_minor": 2400,
    "deposit_minor": 5000,
    "currency": "USD",
    "snapshot": {
        "name": "Honda Click <125>",
        "branch": "Riverside",
        "address": "Sisowath Quay, Phnom Penh",
        "registration": "PP-1A-2345",
        "billable_days": 2,
    },
}


@pytest.fixture(autouse=True)
def mail_env(monkeypatch):
    monkeypatch.setenv("SMTP_FROM", "noreply@motokh.example")
    monkeypatch.setenv("APP_ORIGIN", "https://motokh.example")


def event(kind):
    return {"id": "evt-1", "type": kind, "booking_id": BOOKING["id"]}


def test_confirmation_email_has_full_details():
    message = compose(event("booking.confirmed"), "renter@example.test", BOOKING)
    assert message["Subject"] == "Booking confirmed: Honda Click <125> (ref. E6C2726D)"
    assert message["From"] == "MotoKh <noreply@motokh.example>"
    assert message["Message-ID"] == "<evt-1@motokh.example>"
    assert message["Date"] and message["Auto-Submitted"] == "auto-generated"
    text = message.get_body(("plain",)).get_content()
    for expected in (
        "Sun 20 Dec 2026, 09:00 (Cambodia time)",
        "Tue 22 Dec 2026, 09:00 (Cambodia time)",
        "Riverside", "Sisowath Quay", "PP-1A-2345",
        "USD 24.00", "USD 50.00", "KHQR",
        f"https://motokh.example/rentals/{BOOKING['id']}",
    ):
        assert expected in text
    html = message.get_body(("html",)).get_content()
    assert "Honda Click &lt;125&gt;" in html and "<125>" not in html


def test_return_email_links_receipt():
    message = compose(event("rental.returned"), "renter@example.test", BOOKING)
    assert message["Subject"].startswith("Return receipt: Honda Click")
    text = message.get_body(("plain",)).get_content()
    assert f"/rentals/{BOOKING['id']}/receipt" in text
    assert "open a dispute" in text


def test_khr_amounts_have_no_decimals():
    booking = {**BOOKING, "currency": "KHR", "rental_minor": 40000, "deposit_minor": 0}
    text = compose(event("booking.confirmed"), "r@example.test", booking).get_body(
        ("plain",)
    ).get_content()
    assert "KHR 40,000" in text
