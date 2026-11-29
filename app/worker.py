import json
import logging
import os
import smtplib
import sys
import time
from email.message import EmailMessage
from types import SimpleNamespace

from confluent_kafka import Consumer, Producer, TopicPartition
from prometheus_client import Counter, Gauge, start_http_server
from sqlalchemy.orm import Session

from app.core import call, engine, execute, now, one

TOPIC = os.getenv("KAFKA_TOPIC", "motokh.booking.v1")
BROKER = os.environ.get("KAFKA_BOOTSTRAP", "kafka:9092")
OUTBOX = Gauge("motokh_outbox_pending", "Unpublished booking events")
LAG = Gauge("motokh_booking_consumer_lag", "Offsets remaining", ["partition"])
FAILURES = Counter(
    "motokh_worker_failures_total", "Failed worker actions", ["operation"]
)
LOGGER = logging.getLogger("motokh.worker")
logging.basicConfig(level=logging.INFO, format="%(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


def log(operation, outcome, event=None, started=None):
    event = event or {}
    failed = outcome in {"retry", "ambiguous", "invalid"}
    if failed:
        FAILURES.labels(operation).inc()
    LOGGER.info(
        json.dumps(
            {
                "timestamp": now().isoformat(),
                "service": f"booking-{sys.argv[-1]}",
                "operation": operation,
                "severity": "error" if failed else "info",
                "outcome": outcome,
                "duration_ms": round((time.monotonic() - started) * 1000, 2)
                if started
                else 0,
                "request_id": event.get("request_id"),
                "event_id": event.get("id"),
                "booking_id": event.get("booking_id"),
            }
        )
    )


def publish_once(producer):
    started = time.monotonic()
    with Session(engine) as db:
        OUTBOX.set(
            one(db, "SELECT count(*) AS count FROM outbox WHERE published_at IS NULL")[
                "count"
            ]
        )
        row = one(
            db,
            """
            UPDATE outbox SET attempts=attempts+1,
            next_attempt_at=now() + make_interval(secs=>least(300, 15*attempts+15))
            WHERE id=(SELECT id FROM outbox WHERE published_at IS NULL AND next_attempt_at<=now()
                      ORDER BY created_at LIMIT 1 FOR UPDATE SKIP LOCKED) RETURNING *
        """,
        )
        db.commit()
        if not row:
            return False
        event = row["payload"]
        reported = []
        producer.produce(
            TOPIC,
            key=event["booking_id"],
            value=json.dumps(event),
            on_delivery=lambda error, message: reported.append(error),
        )
        remaining = producer.flush(8)
        if remaining or reported != [None]:
            log("outbox.publish", "retry", event, started)
        else:
            execute(
                db, "UPDATE outbox SET published_at=now() WHERE id=:id", id=row["id"]
            )
            db.commit()
            log("outbox.publish", "published", event, started)
        return True


def send(event, address):
    message = EmailMessage()
    message["From"] = os.getenv("SMTP_FROM", "motokh@example.test")
    message["To"] = address
    message["Message-ID"] = f"<{event['id']}@motokh.invalid>"
    message["Subject"] = (
        "MotoKh booking confirmed"
        if event["type"] == "booking.confirmed"
        else "MotoKh return receipt"
    )
    url = os.environ["APP_ORIGIN"] + f"/rentals/{event['booking_id']}"
    if event["type"] == "rental.returned":
        url += "/receipt"
    message.set_content(f"{message['Subject']}\n\n{url}\n")
    try:
        smtp = smtplib.SMTP(
            os.environ["SMTP_HOST"], int(os.getenv("SMTP_PORT", "1025")), timeout=6
        )
        if os.getenv("SMTP_STARTTLS") == "true":
            smtp.starttls()
        if os.getenv("SMTP_USER"):
            smtp.login(os.environ["SMTP_USER"], os.environ["SMTP_PASSWORD"])
    except (OSError, smtplib.SMTPException):
        return "retry"
    try:
        smtp.send_message(message)
        return "sent"
    except (
        smtplib.SMTPRecipientsRefused,
        smtplib.SMTPDataError,
        smtplib.SMTPSenderRefused,
    ):
        return "retry"
    except (OSError, smtplib.SMTPException):
        return "ambiguous"
    finally:
        smtp.close()


def deliver(event, sender=send):
    request = SimpleNamespace(
        state=SimpleNamespace(request_id=event["request_id"]), headers={}
    )
    with Session(engine) as db:
        state = one(db, "SELECT state FROM delivery WHERE event_id=:id", id=event["id"])
        if state:
            if state["state"] == "sending":
                execute(
                    db,
                    "UPDATE delivery SET state='ambiguous',updated_at=now() WHERE event_id=:id",
                    id=event["id"],
                )
                db.commit()
                return "ambiguous"
            return state["state"]
        booking = one(
            db,
            "SELECT renter_id FROM reservations WHERE id=:id",
            id=event["booking_id"],
        )
        db.rollback()
        address = (
            call(
                "identity",
                "GET",
                f"/internal/users/{booking['renter_id']}/email",
                request,
            )
            if booking
            else {}
        )
        desired = "sending" if address else "skipped"
        inserted = one(
            db,
            """
            INSERT INTO delivery(event_id,state) VALUES (:id,:state) ON CONFLICT DO NOTHING RETURNING event_id
        """,
            id=event["id"],
            state=desired,
        )
        db.commit()
        if not inserted:
            return "retry"
        if not address:
            return "skipped"
        result = sender(event, address["email"])
        if result == "retry":
            execute(
                db,
                "DELETE FROM delivery WHERE event_id=:id AND state='sending'",
                id=event["id"],
            )
        else:
            execute(
                db,
                "UPDATE delivery SET state=:state,updated_at=now() WHERE event_id=:id",
                id=event["id"],
                state=result,
            )
        db.commit()
        return result


def consume(consumer):
    consumer.subscribe([TOPIC])
    while True:
        message = consumer.poll(1)
        if message is None or message.error():
            continue
        started = time.monotonic()
        event = {}
        try:
            event = json.loads(message.value())
            supported = (
                event["schema_version"] == 1
                and event["type"] in {"booking.confirmed", "rental.returned"}
                and all(
                    isinstance(event.get(k), str)
                    for k in ("id", "booking_id", "request_id")
                )
            )
            outcome = deliver(event) if supported else "invalid"
        except (KeyError, TypeError, ValueError):
            outcome = "invalid"
            event = {}
        except Exception:
            outcome = "retry"
        log("notification.send", outcome, event, started)
        partition = TopicPartition(TOPIC, message.partition(), message.offset())
        if outcome == "retry":
            consumer.seek(partition)
            time.sleep(5)
        else:
            consumer.commit(message=message, asynchronous=False)
        _, end = consumer.get_watermark_offsets(partition, timeout=4)
        LAG.labels(str(partition.partition)).set(
            max(0, end - message.offset() - (outcome != "retry"))
        )


if __name__ == "__main__":
    role = sys.argv[-1]
    start_http_server(int(os.getenv("WORKER_METRICS_PORT", "9101")))
    if role == "publisher":
        producer = Producer(
            {
                "bootstrap.servers": BROKER,
                "enable.idempotence": True,
                "message.timeout.ms": 7000,
                "log_level": 0,
            }
        )
        while True:
            try:
                if not publish_once(producer):
                    time.sleep(1)
            except Exception:
                log("outbox.publish", "retry")
                time.sleep(5)
    elif role == "consumer":
        consumer = Consumer(
            {
                "bootstrap.servers": BROKER,
                "group.id": "motokh-notifications-v1",
                "enable.auto.commit": False,
                "auto.offset.reset": "earliest",
                "log_level": 0,
            }
        )
        try:
            consume(consumer)
        finally:
            consumer.close()
    else:
        raise SystemExit("Select publisher or consumer")
