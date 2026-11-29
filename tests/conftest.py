import os

os.environ.setdefault("SERVICE_NAME", "booking")
os.environ.setdefault(
    "DATABASE_URL", "postgresql+psycopg://test:test@localhost/booking_db"
)
