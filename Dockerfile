FROM python:3.13-slim
WORKDIR /opt/motokh
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 SERVICE_NAME=booking
COPY requirements.lock .
RUN pip install --no-cache-dir -r requirements.lock && useradd --create-home --uid 10001 motokh
COPY --chown=motokh:motokh app app
COPY alembic.ini .
COPY migrations migrations
USER motokh
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
