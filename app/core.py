import os
import secrets
from datetime import UTC, datetime
from uuid import uuid4

import httpx
from fastapi import Header, HTTPException, Request
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

name = os.environ["SERVICE_NAME"]
engine = create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)


def now():
    return datetime.now(UTC)


def uid():
    return uuid4().hex


def database():
    with Session(engine) as db:
        yield db


def execute(db, sql, **values):
    return db.execute(text(sql), values)


def one(db, sql, **values):
    result = execute(db, sql, **values).mappings().first()
    return dict(result) if result else None


def many(db, sql, **values):
    return [dict(row) for row in execute(db, sql, **values).mappings()]


def internal(x_internal_key: str = Header(default="")):
    key = os.environ.get("INTERNAL_KEY", "")
    if not key or not secrets.compare_digest(key, x_internal_key):
        raise HTTPException(403, "Internal access required")


def call(service, method, path, request=None, **kwargs):
    headers = kwargs.pop("headers", {})
    headers["X-Internal-Key"] = os.environ["INTERNAL_KEY"]
    if request is not None:
        headers["X-Request-ID"] = request.state.request_id
        token = request.headers.get("authorization")
        if token:
            headers["Authorization"] = token
    try:
        response = httpx.request(
            method,
            os.environ[f"{service.upper()}_URL"] + "/v1" + path,
            headers=headers,
            timeout=5,
            **kwargs,
        )
    except httpx.RequestError:
        raise HTTPException(
            503, f"{service.capitalize()} temporarily unavailable"
        ) from None
    if response.status_code >= 500:
        raise HTTPException(503, f"{service.capitalize()} temporarily unavailable")
    if response.is_error:
        raise HTTPException(
            response.status_code, response.json().get("detail", "Request rejected")
        )
    return response.json()


def actor(request: Request):
    if not request.headers.get("authorization", "").startswith("Bearer "):
        raise HTTPException(401, "Sign in to continue")
    return call("identity", "GET", "/me", request)


def staff(user, tenant, allowed=("owner", "staff")):
    if not any(
        m["tenant_id"] == tenant and m["role"] in allowed and m["status"] == "approved"
        for m in user["memberships"]
    ):
        raise HTTPException(403, "Shop access denied")


def admin(user):
    if not user["is_admin"]:
        raise HTTPException(403, "Platform administrator required")
