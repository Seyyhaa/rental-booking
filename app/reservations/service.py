import hashlib
import json
import os
from datetime import UTC, timedelta
from math import ceil

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError

from app.core import call, execute, many, now, one, staff, uid


def audit(db, resource, actor, op, request, detail=None):
    execute(
        db,
        """
        INSERT INTO audit(id,resource_id,actor_id,operation,detail,request_id)
        VALUES (:id,:resource,:actor,:op,CAST(:detail AS jsonb),:request)
    """,
        id=uid(),
        resource=resource,
        actor=actor,
        op=op,
        detail=json.dumps(detail or {}),
        request=request.state.request_id,
    )


def event(db, booking, event_type, request):
    event_id = uid()
    payload = {
        "id": event_id,
        "type": event_type,
        "schema_version": 1,
        "timestamp": now().isoformat(),
        "booking_id": booking["id"],
        "tenant_id": booking["tenant_id"],
        "request_id": request.state.request_id,
    }
    execute(
        db,
        "INSERT INTO outbox(id,type,payload) VALUES (:id,:type,CAST(:payload AS jsonb))",
        id=event_id,
        type=event_type,
        payload=json.dumps(payload),
    )


def expire_bike(db, bike_id):
    execute(
        db,
        """
        WITH expired AS (
            UPDATE reservations SET status='expired' WHERE bike_id=:bike
            AND status='pending' AND expires_at<=clock_timestamp() RETURNING id
        ) UPDATE calendar SET active=false FROM expired WHERE calendar.id=expired.id
    """,
        bike=bike_id,
    )


def block(db, identifier, bike_id, tenant, start, end, kind, reason=None, key=None):
    try:
        execute(
            db,
            """
            INSERT INTO calendar(id,bike_id,tenant_id,start_at,end_at,kind,reason,idem_key)
            VALUES (:id,:bike,:tenant,:start,:end,:kind,:reason,:key)
        """,
            id=identifier,
            bike=bike_id,
            tenant=tenant,
            start=start,
            end=end,
            kind=kind,
            reason=reason,
            key=key,
        )
    except IntegrityError as error:
        if getattr(error.orig, "sqlstate", "") == "23P01":
            raise HTTPException(
                409, "This bike is already reserved or in maintenance for those dates"
            ) from None
        raise


def view(booking):
    result = dict(booking)
    for field in ("fingerprint", "idem_key", "actor_id", "payment_reference"):
        result.pop(field, None)
    if result["status"] == "pending" and result["expires_at"] <= now():
        result["status"] = "expired"
    return result


def read(db, identifier, lock=False):
    item = one(
        db,
        "SELECT * FROM reservations WHERE id=:id" + (" FOR UPDATE" if lock else ""),
        id=identifier,
    )
    if not item:
        raise HTTPException(404, "Reservation not found")
    return item


def require_access(user, booking):
    if user["id"] != booking["renter_id"] and not user["is_admin"]:
        staff(user, booking["tenant_id"], ("owner", "staff", "finance"))


def require_operations_access(user, booking):
    if user["id"] != booking["renter_id"] and not user["is_admin"]:
        staff(user, booking["tenant_id"])


def create(db, body, key, user, request):
    fingerprint = hashlib.sha256(
        json.dumps(
            {
                **body.model_dump(mode="json"),
                "start": body.start.astimezone(UTC).isoformat(),
                "end": body.end.astimezone(UTC).isoformat(),
            },
            sort_keys=True,
        ).encode()
    ).hexdigest()
    existing = one(
        db,
        "SELECT * FROM reservations WHERE actor_id=:actor AND idem_key=:key",
        actor=user["id"],
        key=key,
    )
    db.rollback()
    if existing:
        if existing["fingerprint"] != fingerprint:
            raise HTTPException(409, "Idempotency key belongs to another request")
        return view(existing)
    if body.start < now() - timedelta(minutes=2):
        raise HTTPException(422, "Pickup must be in the future")
    listing = call("fleet", "GET", f"/internal/listings/{body.bike_id}", request)
    if body.payment_method != "cash":
        options = call(
            "payments", "GET", f"/shops/{listing['tenant_id']}/options", request
        )
        if not options.get(body.payment_method):
            raise HTTPException(409, "This payment method is unavailable for the shop")
    renter = user["id"]
    if body.renter_email:
        staff(user, listing["tenant_id"])
        if body.payment_method != "cash":
            raise HTTPException(422, "Walk-in rentals use cash at pickup")
        renter = call(
            "identity",
            "POST",
            "/internal/renter",
            request,
            json={"email": body.renter_email},
        )["id"]
    elif not user["verified"]:
        raise HTTPException(403, "Verify your email before booking")
    execute(
        db,
        "SELECT pg_advisory_xact_lock(hashtextextended(:key,0))",
        key=f"{user['id']}:{key}",
    )
    existing = one(
        db,
        "SELECT * FROM reservations WHERE actor_id=:actor AND idem_key=:key",
        actor=user["id"],
        key=key,
    )
    if existing:
        if existing["fingerprint"] != fingerprint:
            raise HTTPException(409, "Idempotency key belongs to another request")
        return view(existing)
    expire_bike(db, body.bike_id)
    identifier = uid()
    request.state.booking_id = identifier
    block(
        db,
        identifier,
        body.bike_id,
        listing["tenant_id"],
        body.start,
        body.end,
        "rental",
    )
    days = ceil((body.end - body.start) / timedelta(days=1))
    status = "confirmed" if body.payment_method == "cash" else "pending"
    expires = (
        now() + timedelta(seconds=int(os.getenv("HOLD_SECONDS", "900")))
        if status == "pending"
        else None
    )
    snapshot = {
        k: listing[k]
        for k in ("name", "branch", "address", "terms", "registration", "daily_minor")
    }
    snapshot["billable_days"] = days
    item = one(
        db,
        """
        INSERT INTO reservations (id,bike_id,tenant_id,renter_id,actor_id,idem_key,fingerprint,start_at,end_at,
                                  expires_at,status,payment_method,rental_minor,deposit_minor,currency,snapshot)
        VALUES (:id,:bike,:tenant,:renter,:actor,:key,:fp,:start,:end,:expiry,:status,:method,
                :amount,:deposit,:currency,CAST(:snapshot AS jsonb)) RETURNING *
    """,
        id=identifier,
        bike=body.bike_id,
        tenant=listing["tenant_id"],
        renter=renter,
        actor=user["id"],
        key=key,
        fp=fingerprint,
        start=body.start,
        end=body.end,
        expiry=expires,
        status=status,
        method=body.payment_method,
        amount=days * listing["daily_minor"],
        deposit=listing["deposit_minor"],
        currency=listing["currency"],
        snapshot=json.dumps(snapshot),
    )
    audit(db, identifier, user["id"], "booking.created", request)
    if status == "confirmed":
        event(db, item, "booking.confirmed", request)
    db.commit()
    return view(item)


def confirm(db, booking_id, body, request):
    item = read(db, booking_id, lock=True)
    if item["payment_reference"] == body.reference:
        return {"outcome": "confirmed"}
    if item["rental_minor"] != body.amount_minor or item["currency"] != body.currency:
        raise HTTPException(409, "Payment does not match booking")
    if item["status"] == "pending" and item["expires_at"] <= now():
        execute(
            db, "UPDATE reservations SET status='expired' WHERE id=:id", id=booking_id
        )
        execute(db, "UPDATE calendar SET active=false WHERE id=:id", id=booking_id)
        audit(db, booking_id, "payments", "booking.expired", request)
        db.commit()
        return {"outcome": "reconciliation"}
    if item["status"] != "pending" or item["payment_method"] == "cash":
        return {"outcome": "reconciliation"}
    execute(
        db,
        "UPDATE reservations SET status='confirmed',payment_reference=:reference WHERE id=:id",
        reference=body.reference,
        id=booking_id,
    )
    audit(
        db,
        booking_id,
        "payments",
        "booking.confirmed",
        request,
        {"reference": body.reference},
    )
    event(db, item, "booking.confirmed", request)
    db.commit()
    return {"outcome": "confirmed"}


def inspect(db, booking_id, stage, body, user, request):
    item = read(db, booking_id)
    staff(user, item["tenant_id"])
    db.rollback()
    if body.photos:
        call(
            "media",
            "POST",
            "/internal/validate",
            request,
            json={
                "ids": body.photos,
                "tenant_id": item["tenant_id"],
                "scope": stage,
                "resource": booking_id,
            },
        )
    item = read(db, booking_id, lock=True)
    prior = one(
        db,
        "SELECT * FROM inspections WHERE booking_id=:id AND stage=:stage",
        id=booking_id,
        stage=stage,
    )
    if prior:
        if prior["evidence"] == body.model_dump():
            return prior
        raise HTTPException(409, "This inspection has already been recorded")
    expected, target = (
        ("confirmed", "picked_up") if stage == "pickup" else ("picked_up", "returned")
    )
    if (
        item["status"] != expected
        or body.registration != item["snapshot"]["registration"]
    ):
        raise HTTPException(409, "Check the vehicle registration and rental status")
    if stage == "return":
        pickup = one(
            db,
            "SELECT evidence FROM inspections WHERE booking_id=:id AND stage='pickup'",
            id=booking_id,
        )
        if body.odometer_km < pickup["evidence"]["odometer_km"]:
            raise HTTPException(422, "Return odometer cannot be below pickup odometer")
    result = one(
        db,
        """
        INSERT INTO inspections(booking_id,stage,actor_id,evidence)
        VALUES (:id,:stage,:actor,CAST(:evidence AS jsonb)) RETURNING *
    """,
        id=booking_id,
        stage=stage,
        actor=user["id"],
        evidence=body.model_dump_json(),
    )
    try:
        execute(
            db,
            "UPDATE reservations SET status=:status WHERE id=:id",
            status=target,
            id=booking_id,
        )
    except IntegrityError as error:
        if (
            getattr(getattr(error.orig, "diag", None), "constraint_name", "")
            == "reservations_active_pickup"
        ):
            raise HTTPException(409, "This bike is already checked out") from None
        raise
    if stage == "return":
        execute(db, "UPDATE calendar SET active=false WHERE id=:id", id=booking_id)
        event(db, item, "rental.returned", request)
    audit(db, booking_id, user["id"], f"rental.{target}", request)
    db.commit()
    return result


def conflicts(db, body):
    return many(
        db,
        """
        SELECT DISTINCT c.bike_id FROM calendar c LEFT JOIN reservations r ON r.id=c.id
        WHERE c.active AND c.bike_id=ANY(:ids) AND tstzrange(c.start_at,c.end_at,'[)')
        && tstzrange(:start,:end,'[)') AND
        (r.status IS DISTINCT FROM 'pending' OR r.expires_at>clock_timestamp())
    """,
        ids=body.bike_ids,
        start=body.start,
        end=body.end,
    )
