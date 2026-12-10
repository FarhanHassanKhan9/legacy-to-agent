import sys
from pathlib import Path

import httpx
import pytest
import pytest_asyncio

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "legacy_dispatch"))

from nv_dispatch.main import Chaos, create_app as create_legacy  # noqa: E402

from gateway.config import Settings  # noqa: E402
from gateway.main import create_app  # noqa: E402

TOKEN = "test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
PRICEBOOK = ROOT / "legacy_dispatch" / "data" / "pricebook.csv"


def make_settings(tmp_path, **overrides) -> Settings:
    base = dict(
        legacy_base_url="http://legacy",
        legacy_api_key="k",
        legacy_backoff_base_s=0.0,
        breaker_failure_threshold=50,
        pricebook_path=str(PRICEBOOK),
        database_url=f"sqlite+aiosqlite:///{tmp_path}/gw.db",
        api_token=TOKEN,
        slot_signing_key="sign",
    )
    base.update(overrides)
    return Settings(**base)


@pytest.fixture
def legacy_app():
    return create_legacy(db_path=":memory:", chaos=Chaos(seed=7), api_key="k")


async def _client(settings, transport):
    app = create_app(settings, legacy_transport=transport)
    ctx = app.router.lifespan_context(app)
    await ctx.__aenter__()
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw", headers=AUTH)
    return app, ctx, client


@pytest_asyncio.fixture
async def gw(tmp_path, legacy_app):
    app, ctx, client = await _client(make_settings(tmp_path), httpx.ASGITransport(app=legacy_app))
    client.legacy = legacy_app
    yield client
    await client.aclose()
    await ctx.__aexit__(None, None, None)


@pytest_asyncio.fixture
async def gw_factory(tmp_path):
    opened = []

    async def factory(transport, **overrides):
        app, ctx, client = await _client(make_settings(tmp_path, **overrides), transport)
        opened.append((ctx, client))
        return client

    yield factory
    for ctx, client in opened:
        await client.aclose()
        await ctx.__aexit__(None, None, None)
