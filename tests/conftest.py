"""Pytest-Fixtures fuer bakom-mcp.

Die Live-Tests stehen in `test_live.py` und tragen dort `pytestmark =
pytest.mark.live`. Die CI ruft `pytest -m "not live"`,
`.github/workflows/live-tests.yml` ruft `pytest -m live`.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from time import monotonic
from unittest.mock import AsyncMock, MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

import live_metrics  # noqa: E402

from bakom_mcp.server import lifespan, mcp  # noqa: E402


@pytest.fixture(scope="session")
def live_measurements():
    directory = os.environ.get("LIVE_REPORT_DIR")
    samples, durations = [], []
    yield samples, durations
    if directory:
        live_metrics.report(Path(directory), samples, sum(durations))


@pytest.fixture
async def live_ctx(request, monkeypatch, live_measurements):
    """Context fuer einen Live-Test, aus dem echten `lifespan(mcp)`.

    Bewusst nicht handgeschrieben: Timeout, User-Agent und die
    Egress-Allowlist kommen so aus derselben Quelle wie im Betrieb. Der Client
    wird pro Test geoeffnet und wieder geschlossen.
    """
    samples, durations = live_measurements
    first = len(samples)
    start = monotonic()
    async with lifespan(mcp) as app_ctx:
        if os.environ.get("LIVE_REPORT_DIR"):
            live_metrics.instrument(app_ctx.http, monkeypatch, samples, request.node.originalname)
        ctx = MagicMock()
        ctx.request_context.lifespan_context = app_ctx
        ctx.report_progress = AsyncMock()
        yield ctx
    if any(s.host == live_metrics.CKAN for s in samples[first:]):
        durations.append(monotonic() - start)
