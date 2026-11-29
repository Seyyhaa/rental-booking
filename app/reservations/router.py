from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Request

from app.core import actor, admin, database, execute, internal, many, one, staff, uid
from app.reservations.schemas import (
    Acknowledgment,
    Availability,
    Confirmation,
    Create,
    Inspection,
    Maintenance,
    Resolution,
)
from app.reservations.service import (
    audit,
    block,
    confirm,
    conflicts,
    create,
    expire_bike,
    inspect,
    read,
    require_access,
    require_operations_access,
    view,
)

router = APIRouter()
private = [Depends(internal)]


@router.post("/bookings", status_code=201)
def book(
    body: Create,
    request: Request,
    key: str = Header(alias="Idempotency-Key", min_length=10, max_length=128),
    db=Depends(database),
):
    return create(db, body, key, actor(request), request)


@router.get("/bookings")
def history(request: Request, tenant: str | None = None, db=Depends(database)):
    user = actor(request)
    if tenant:
        staff(user, tenant, ("owner", "staff", "finance"))
        return [
            view(b)
            for b in many(
                db,
                """
            SELECT * FROM reservations WHERE tenant_id=:tenant ORDER BY start_at DESC LIMIT 200
        """,
                tenant=tenant,
            )
        ]
    return [
        view(b)
        for b in many(
            db,
            """
        SELECT * FROM reservations WHERE renter_id=:user ORDER BY start_at DESC LIMIT 200
    """,
            user=user["id"],
        )
    ]


@router.get("/bookings/{identifier}")
def get_booking(identifier: str, request: Request, db=Depends(database)):
    user = actor(request)
    booking = read(db, identifier)
    require_access(user, booking)
    return view(booking)


@router.post("/bookings/{identifier}/cancel")
def cancel(identifier: str, request: Request, db=Depends(database)):
    user = actor(request)
    item = read(db, identifier, lock=True)
    require_operations_access(user, item)
    if item["status"] in ("cancelled", "expired"):
        return view(item)
    if item["status"] not in ("pending", "confirmed"):
        raise HTTPException(409, "This reservation cannot be cancelled")
    updated = one(
        db,
        "UPDATE reservations SET status='cancelled' WHERE id=:id RETURNING *",
        id=identifier,
    )
    execute(db, "UPDATE calendar SET active=false WHERE id=:id", id=identifier)
    audit(db, identifier, user["id"], "booking.cancelled", request)
    db.commit()
    return view(updated)


@router.post("/bookings/{identifier}/inspections/{stage}")
def inspection(
    identifier: str,
    stage: Literal["pickup", "return"],
    body: Inspection,
    request: Request,
    db=Depends(database),
):
    return inspect(db, identifier, stage, body, actor(request), request)


@router.get("/bookings/{identifier}/inspections")
def inspections(identifier: str, request: Request, db=Depends(database)):
    user = actor(request)
    require_operations_access(user, read(db, identifier))
    return many(
        db,
        "SELECT * FROM inspections WHERE booking_id=:id ORDER BY saved_at",
        id=identifier,
    )


@router.put("/bookings/{identifier}/inspections/{stage}/acknowledgment")
def acknowledge(
    identifier: str,
    stage: Literal["pickup", "return"],
    body: Acknowledgment,
    request: Request,
    db=Depends(database),
):
    user = actor(request)
    if user["id"] != read(db, identifier)["renter_id"]:
        raise HTTPException(403, "Only the renter can acknowledge")
    result = one(
        db,
        """
        UPDATE inspections SET acknowledgment=:value,acknowledgment_at=now(),resolution=NULL
        WHERE booking_id=:id AND stage=:stage AND acknowledgment<>:value RETURNING *
    """,
        value=body.value,
        id=identifier,
        stage=stage,
    )
    if not result:
        result = one(
            db,
            "SELECT * FROM inspections WHERE booking_id=:id AND stage=:stage",
            id=identifier,
            stage=stage,
        )
        if not result:
            raise HTTPException(404, "Inspection not found")
        return result
    audit(
        db,
        identifier,
        user["id"],
        f"inspection.{body.value}",
        request,
        {"stage": stage},
    )
    db.commit()
    return result


@router.get("/bookings/{identifier}/receipt")
def receipt(identifier: str, request: Request, db=Depends(database)):
    user = actor(request)
    item = read(db, identifier)
    require_operations_access(user, item)
    record = one(
        db,
        "SELECT * FROM inspections WHERE booking_id=:id AND stage='return'",
        id=identifier,
    )
    if not record:
        raise HTTPException(404, "Return receipt unavailable")
    return {"reference": f"MK-{identifier}", "booking": view(item), "return": record}


@router.get("/admin/disputes")
def disputes(request: Request, db=Depends(database)):
    admin(actor(request))
    return many(
        db,
        """
        SELECT i.booking_id,i.stage,i.acknowledgment_at,i.resolution,r.tenant_id
        FROM inspections i JOIN reservations r ON r.id=i.booking_id
        WHERE i.acknowledgment='disputed' ORDER BY i.acknowledgment_at DESC LIMIT 200
    """,
    )


@router.put("/admin/disputes/{identifier}/{stage}")
def resolve(
    identifier: str,
    stage: Literal["pickup", "return"],
    body: Resolution,
    request: Request,
    db=Depends(database),
):
    user = actor(request)
    admin(user)
    item = one(
        db,
        """
        UPDATE inspections SET resolution=:note WHERE booking_id=:id AND stage=:stage
        AND acknowledgment='disputed' RETURNING *
    """,
        id=identifier,
        stage=stage,
        note=body.note,
    )
    if not item:
        raise HTTPException(404, "Dispute unavailable")
    audit(
        db,
        identifier,
        user["id"],
        "dispute.resolved",
        request,
        {"stage": stage, "note": body.note},
    )
    db.commit()
    return item


@router.get("/internal/bookings/{identifier}", dependencies=private)
def internal_booking(identifier: str, db=Depends(database)):
    return view(read(db, identifier))


@router.put("/internal/bookings/{identifier}/confirm-payment", dependencies=private)
def confirm_payment(
    identifier: str, body: Confirmation, request: Request, db=Depends(database)
):
    return confirm(db, identifier, body, request)


@router.post("/internal/availability", dependencies=private)
def available(body: Availability, db=Depends(database)):
    return {"blocked": [row["bike_id"] for row in conflicts(db, body)]}


@router.post("/internal/maintenance", dependencies=private)
def maintenance(body: Maintenance, request: Request, db=Depends(database)):
    execute(
        db,
        "SELECT pg_advisory_xact_lock(hashtextextended(:key,0))",
        key=f"{body.bike_id}:{body.key}",
    )
    prior = one(
        db,
        "SELECT * FROM calendar WHERE bike_id=:bike AND idem_key=:key",
        bike=body.bike_id,
        key=body.key,
    )
    if prior:
        if (prior["start_at"], prior["end_at"], prior["reason"]) != (
            body.start,
            body.end,
            body.reason,
        ):
            raise HTTPException(
                409, "Idempotency key belongs to another maintenance block"
            )
        return prior
    identifier = uid()
    expire_bike(db, body.bike_id)
    block(
        db,
        identifier,
        body.bike_id,
        body.tenant_id,
        body.start,
        body.end,
        "maintenance",
        body.reason,
        body.key,
    )
    audit(db, identifier, body.actor_id, "maintenance.scheduled", request)
    db.commit()
    return {"id": identifier}


@router.get("/internal/maintenance/{tenant}/{bike}", dependencies=private)
def maintenance_list(tenant: str, bike: str, db=Depends(database)):
    return many(
        db,
        """
        SELECT * FROM calendar WHERE tenant_id=:tenant AND bike_id=:bike AND kind='maintenance' AND active
        ORDER BY start_at
    """,
        tenant=tenant,
        bike=bike,
    )


@router.delete(
    "/internal/maintenance/{tenant}/{bike}/{identifier}", dependencies=private
)
def cancel_maintenance(
    tenant: str, bike: str, identifier: str, request: Request, db=Depends(database)
):
    user = actor(request)
    staff(user, tenant)
    result = execute(
        db,
        """
        UPDATE calendar SET active=false WHERE id=:id AND tenant_id=:tenant AND bike_id=:bike AND kind='maintenance'
    """,
        id=identifier,
        tenant=tenant,
        bike=bike,
    )
    if not result.rowcount:
        raise HTTPException(404, "Maintenance block not found")
    audit(db, identifier, user["id"], "maintenance.cancelled", request)
    db.commit()
    return {"cancelled": True}


@router.get(
    "/internal/media-target/{tenant}/{identifier}/{stage}", dependencies=private
)
def inspection_target(
    tenant: str,
    identifier: str,
    stage: Literal["pickup", "return"],
    request: Request,
    db=Depends(database),
):
    user = actor(request)
    staff(user, tenant)
    item = read(db, identifier)
    expected = "confirmed" if stage == "pickup" else "picked_up"
    if item["tenant_id"] != tenant or item["status"] != expected:
        raise HTTPException(403, "Inspection upload is unavailable")
    return {"allowed": True}


@router.get(
    "/internal/media/{tenant}/{identifier}/{stage}/{file_id}", dependencies=private
)
def evidence_file(
    tenant: str,
    identifier: str,
    stage: Literal["pickup", "return"],
    file_id: str,
    request: Request,
    db=Depends(database),
):
    user = actor(request)
    item = read(db, identifier)
    if item["tenant_id"] != tenant:
        raise HTTPException(404, "Evidence unavailable")
    require_operations_access(user, item)
    record = one(
        db,
        "SELECT evidence FROM inspections WHERE booking_id=:id AND stage=:stage",
        id=identifier,
        stage=stage,
    )
    if not record or file_id not in record["evidence"]["photos"]:
        staff(user, tenant)
    return {"public": False}


@router.get(
    "/internal/media-reference/{tenant}/{identifier}/{stage}/{file_id}",
    dependencies=private,
)
def evidence_reference(
    tenant: str,
    identifier: str,
    stage: Literal["pickup", "return"],
    file_id: str,
    db=Depends(database),
):
    row = one(
        db,
        """
        SELECT i.evidence FROM inspections i JOIN reservations r ON r.id=i.booking_id
        WHERE i.booking_id=:id AND i.stage=:stage AND r.tenant_id=:tenant
    """,
        id=identifier,
        stage=stage,
        tenant=tenant,
    )
    return {"attached": bool(row and file_id in row["evidence"]["photos"])}
