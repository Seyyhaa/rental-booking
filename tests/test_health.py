import asyncio

from httpx import ASGITransport, AsyncClient

from app.main import app


def test_liveness_and_correlation():
    async def probe():
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.get("/health/live")
        assert response.json() == {"status": "live"}
        assert response.headers["x-request-id"]

    asyncio.run(probe())
