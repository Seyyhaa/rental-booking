# MotoKh Booking

Independent FastAPI service. Owns `booking_db` and its migrations. Set the variables listed in `.env.example` before starting.

```sh
python -m pip install -r requirements.lock
alembic upgrade head
uvicorn app.main:app --port 8003 --no-access-log
ruff check .
pytest -q
```

The service exposes `/health/live`, `/health/ready` and `/metrics`. APIs are versioned under `/v1`. See the sibling rental-global repository for integration and release instructions.

Availability and maintenance share a PostgreSQL exclusion constraint. The transactional outbox is stored even while Kafka is disabled. Run `python -m app.worker publisher` and `python -m app.worker consumer` as separate processes when Kafka is available. The consumer resolves verified mailboxes through Identity and sends receipt links through SMTP.
