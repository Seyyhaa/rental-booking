"""Booking notification emails (confirmation and return receipt).

Messages carry a display-name From, Date, a stable Message-ID on the sender's
domain (derived from the event id so a retried delivery is recognisable as the
same message), Auto-Submitted, and matching plain-text and HTML parts.
"""

import os
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr, formatdate, parseaddr
from html import escape

BRAND = "MotoKh"
# Cambodia observes UTC+7 all year with no daylight saving time.
CAMBODIA = timezone(timedelta(hours=7), "ICT")
PAYMENT_NAMES = {
    "cash": "Cash at pickup",
    "khqr": "KHQR",
    "merchant_link": "ABA merchant link",
}


def sender():
    configured = os.getenv("SMTP_FROM", "motokh@example.test")
    name, address = parseaddr(configured)
    return formataddr((name or os.getenv("SMTP_FROM_NAME", BRAND), address)), address


def money(minor, currency):
    if minor is None:
        return "-"
    if currency == "USD":
        return f"USD {minor / 100:,.2f}"
    return f"{currency} {minor:,}"


def when(value):
    if value is None:
        return "-"
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(CAMBODIA).strftime("%a %d %b %Y, %H:%M (Cambodia time)")


def details(booking):
    snapshot = booking.get("snapshot") or {}
    rows = [
        ("Booking reference", booking["id"][:8].upper()),
        ("Vehicle", snapshot.get("name") or "-"),
    ]
    if snapshot.get("registration"):
        rows.append(("Registration", snapshot["registration"]))
    rows += [
        ("Pickup", when(booking.get("start_at"))),
        ("Return", when(booking.get("end_at"))),
        ("Branch", snapshot.get("branch") or "-"),
        ("Address", snapshot.get("address") or "-"),
    ]
    if snapshot.get("billable_days"):
        rows.append(("Rental days", str(snapshot["billable_days"])))
    currency = booking.get("currency") or "USD"
    rows += [
        ("Rental price", money(booking.get("rental_minor"), currency)),
        ("Security deposit", money(booking.get("deposit_minor"), currency)),
        (
            "Payment method",
            PAYMENT_NAMES.get(booking.get("payment_method"), "-"),
        ),
    ]
    return rows


def content(event_type, booking):
    name = (booking.get("snapshot") or {}).get("name") or "your vehicle"
    reference = booking["id"][:8].upper()
    if event_type == "booking.confirmed":
        return {
            "subject": f"Booking confirmed: {name} (ref. {reference})",
            "heading": "Your booking is confirmed",
            "intro": [
                f"Thank you for booking with MotoKh. Your reservation for {name} "
                "is confirmed.",
                "Please bring a valid ID or passport and your driving licence to "
                "the pickup branch. The shop will inspect the vehicle with you "
                "and record its condition before you ride.",
            ],
            "action": "View booking",
            "closing": "To change or cancel your booking, open it in your MotoKh "
            "account or contact the rental shop directly.",
        }
    return {
        "subject": f"Return receipt: {name} (ref. {reference})",
        "heading": "Your rental has been returned",
        "intro": [
            f"Thank you for riding with MotoKh. The return of {name} has been "
            "recorded by the rental shop.",
            "Your return receipt, including the inspection record, is available "
            "in your MotoKh account. Please review it; if anything is incorrect, "
            "you can open a dispute from the booking page.",
        ],
        "action": "View return receipt",
        "closing": "Any deposit refund or damage charge is handled by the rental "
        "shop and will appear on your booking.",
    }


def footer_text():
    return (
        "MotoKh - motorbike and bicycle rentals in Cambodia\n"
        f"{os.getenv('APP_ORIGIN', '')}\n"
        "You received this email because you have a booking on MotoKh. "
        "Replies to this address are not monitored."
    )


def text_body(parts, rows, link):
    width = max(len(label) for label, _ in rows)
    lines = ["Hello,", "", *parts["intro"], "", "Booking details", "-" * 15]
    lines += [f"{label.ljust(width)}  {value}" for label, value in rows]
    lines += ["", f"{parts['action']}:", link, "", parts["closing"], ""]
    lines += ["Kind regards,", "The MotoKh team", "", "--", footer_text()]
    return "\n".join(lines) + "\n"


def html_body(parts, rows, link):
    intro = "".join(
        f'<p style="margin:0 0 14px;line-height:1.6">{escape(p)}</p>'
        for p in parts["intro"]
    )
    table = "".join(
        '<tr><td style="padding:8px 12px 8px 0;color:#52606d;font-size:14px;'
        'white-space:nowrap;vertical-align:top;border-bottom:1px solid #eef0f2">'
        f"{escape(label)}</td>"
        '<td style="padding:8px 0;font-size:14px;vertical-align:top;'
        f'border-bottom:1px solid #eef0f2">{escape(value)}</td></tr>'
        for label, value in rows
    )
    url = escape(link, quote=True)
    origin = escape(os.getenv("APP_ORIGIN", ""))
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(parts["subject"])}</title></head>
<body style="margin:0;padding:0;background:#f4f5f7;font-family:Arial,Helvetica,sans-serif;color:#1f2933">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f4f5f7;padding:24px 12px">
<tr><td align="center">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:560px;background:#ffffff;border-radius:8px;border:1px solid #e1e4e8">
<tr><td style="padding:20px 28px;border-bottom:1px solid #e1e4e8;font-size:20px;font-weight:bold;color:#0f6b4f">MotoKh</td></tr>
<tr><td style="padding:28px">
<h1 style="margin:0 0 18px;font-size:22px;color:#1f2933">{escape(parts["heading"])}</h1>
<p style="margin:0 0 14px;line-height:1.6">Hello,</p>
{intro}
<h2 style="margin:22px 0 8px;font-size:16px;color:#1f2933">Booking details</h2>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0">{table}</table>
<table role="presentation" cellpadding="0" cellspacing="0" style="margin:24px 0"><tr>
<td style="border-radius:6px;background:#0f6b4f">
<a href="{url}" style="display:inline-block;padding:12px 22px;color:#ffffff;text-decoration:none;font-weight:bold">{escape(parts["action"])}</a>
</td></tr></table>
<p style="margin:0 0 6px;font-size:13px;color:#52606d">If the button does not work, copy this address into your browser:</p>
<p style="margin:0 0 18px;font-size:13px;word-break:break-all"><a href="{url}" style="color:#0f6b4f">{url}</a></p>
<p style="margin:0 0 14px;line-height:1.6;font-size:14px;color:#52606d">{escape(parts["closing"])}</p>
<p style="margin:18px 0 0;line-height:1.6">Kind regards,<br>The MotoKh team</p>
</td></tr>
<tr><td style="padding:16px 28px;border-top:1px solid #e1e4e8;font-size:12px;line-height:1.5;color:#7b8794">
MotoKh &middot; motorbike and bicycle rentals in Cambodia<br>
<a href="{origin}" style="color:#7b8794">{origin}</a><br>
You received this email because you have a booking on MotoKh. Replies to this address are not monitored.
</td></tr>
</table></td></tr></table></body></html>
"""


def compose(event, address, booking):
    parts = content(event["type"], booking)
    rows = details(booking)
    link = os.environ["APP_ORIGIN"] + f"/rentals/{event['booking_id']}"
    if event["type"] == "rental.returned":
        link += "/receipt"
    from_header, from_address = sender()
    domain = from_address.rpartition("@")[2] or "motokh.local"
    message = EmailMessage()
    message["From"] = from_header
    message["To"] = address
    message["Subject"] = parts["subject"]
    message["Date"] = formatdate(usegmt=True)
    message["Message-ID"] = f"<{event['id']}@{domain}>"
    if os.getenv("SMTP_REPLY_TO"):
        message["Reply-To"] = os.environ["SMTP_REPLY_TO"]
    message["Auto-Submitted"] = "auto-generated"
    message.set_content(text_body(parts, rows, link))
    message.add_alternative(html_body(parts, rows, link), subtype="html")
    return message
