import json
import logging
import time
from uuid import UUID, uuid4

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.core import engine, name, now
from app.reservations.router import router

logging.basicConfig(level=logging.INFO, format="%(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logger = logging.getLogger("motokh")
app = FastAPI(title=f"MotoKh {name}", version="1.0.0")
app.include_router(router, prefix="/v1")
requests = Counter(
    "motokh_requests_total", "HTTP requests", ["method", "operation", "status"]
)
latency = Histogram("motokh_request_duration_seconds", "HTTP duration", ["operation"])


@app.exception_handler(RequestValidationError)
async def invalid_request(request, exc):
    problems = [
        {key: problem[key] for key in ("type", "loc", "msg")}
        for problem in exc.errors()
    ]
    return JSONResponse({"detail": problems}, status_code=422)


@app.middleware("http")
async def observe(request: Request, call_next):
    started = time.monotonic()
    candidate = request.headers.get("x-request-id")
    try:
        request.state.request_id = UUID(candidate).hex if candidate else uuid4().hex
    except ValueError:
        request.state.request_id = uuid4().hex
    error_type = None
    try:
        response = await call_next(request)
    except SQLAlchemyError as error:
        error_type = type(error).__name__
        response = JSONResponse(
            {"detail": "Database temporarily unavailable"}, status_code=503
        )
    except Exception as error:
        error_type = type(error).__name__
        response = JSONResponse(
            {"detail": "Unexpected service failure"}, status_code=500
        )
    status = response.status_code
    response.headers["X-Request-ID"] = request.state.request_id
    operation = getattr(request.scope.get("route"), "path", "unmatched")
    if operation not in {"/metrics", "/health/live", "/health/ready"} or status >= 400:
        elapsed = time.monotonic() - started
        requests.labels(request.method, operation, status).inc()
        latency.labels(operation).observe(elapsed)
        record = {
            "timestamp": now().isoformat(),
            "service": name,
            "severity": "error" if status >= 500 else "info",
            "operation": operation,
            "duration_ms": round(elapsed * 1000, 2),
            "outcome": status,
            "request_id": request.state.request_id,
        }
        if error_type:
            record["error_type"] = error_type
        for key in ("booking_id", "event_id"):
            if identifier := getattr(request.state, key, None):
                record[key] = identifier
        logger.log(logging.ERROR if status >= 500 else logging.INFO, json.dumps(record))
    return response


@app.get("/health/live")
def live():
    return {"status": "live"}


@app.get("/health/ready")
def ready(response: Response):
    try:
        with engine.connect() as connection:
            connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
    except SQLAlchemyError:
        response.status_code = 503
        return {"status": "unavailable"}
    return {"status": "ready"}


@app.get("/metrics")
def metrics():
    return Response(generate_latest(), headers={"Content-Type": CONTENT_TYPE_LATEST})
