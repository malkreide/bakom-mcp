"""Prüft den Live-Workflow ohne Netz, echte Wartezeit oder GitHub-Schreibzugriff."""

import asyncio
import json
import os
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import live_metrics as metrics
import pytest

from bakom_mcp import server

ROOT = Path(__file__).resolve().parents[1]


async def test_ckan_timeout_recovery_and_gateway_error(monkeypatch, tmp_path):
    samples = []
    replies = iter([httpx.ReadTimeout("secret"), 200, 502])

    def handle(request):
        reply = next(replies)
        if isinstance(reply, Exception):
            raise reply
        return httpx.Response(reply, json={"success": True, "payload": "secret"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        metrics.instrument(client, monkeypatch, samples, "test_rtv")
        monkeypatch.setattr(metrics, "monotonic", iter([0, 20, 22, 22.5, 23, 24]).__next__)
        result = await server._ckan_get(client, "package_search", {"q": "secret"})
        assert result["success"]
        with pytest.raises(httpx.HTTPStatusError) as exc:
            await server._ckan_get(client, "package_search", {})
        assert exc.value.response.status_code == 502
    assert [(s.outcome, s.attempt, s.seconds) for s in samples] == [
        ("ReadTimeout", 1, 20),
        ("200", 2, 0.5),
        ("502", 1, 1),
    ]
    metrics.report(tmp_path, samples, 120)
    raw = (tmp_path / "sources.json").read_text()
    assert "secret" not in raw
    assert json.loads(raw)["ckan_test_seconds"] == 120
    md = (tmp_path / "sources.md").read_text()
    assert "| ckan.opendata.swiss | 3 | 1 | 1× 200, 1× 502, 1× ReadTimeout | 20.00 s |" in md
    assert "Auffällig" in md


async def test_parallel_sparql_calls_and_geo_are_independent(monkeypatch, tmp_path):
    samples = []
    monkeypatch.setattr(server, "_sleep", AsyncMock())
    attempts = {}

    async def handle(request):
        key = request.content
        attempts[key] = attempts.get(key, 0) + 1
        status = 503 if key and attempts[key] == 1 else 200
        await asyncio.sleep(0)
        return httpx.Response(status, json={"results": {"bindings": []}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        metrics.instrument(client, monkeypatch, samples, "test_media")
        await asyncio.gather(server._sparql(client, "a"), server._sparql(client, "b"))
        await client.get("https://api3.geo.admin.ch/")
        await client.get("https://api3.geo.admin.ch/")
    assert sorted((s.outcome, s.attempt) for s in samples if s.host == "lindas.admin.ch") == [
        ("200", 2),
        ("200", 2),
        ("503", 1),
        ("503", 1),
    ]
    metrics.report(tmp_path, samples, 0)
    md = (tmp_path / "sources.md").read_text()
    assert "| api3.geo.admin.ch | 2 | 0 |" in md
    assert "| lindas.admin.ch | 4 | 2 |" in md
    assert "CKAN-Tests" not in md


@pytest.mark.parametrize(("first", "last", "count"), [(0, 0, 1), (1, 0, 2), (1, 1, 2), (1, 4, 2)])
def test_attempts_are_separate(tmp_path, first, last, count):
    # Echte Shell-Pipeline mit lokalem pytest-Ersatz. Exit 4 erzeugt kein XML.
    script = r"""
    sleep() { echo "$1" >> pauses; }
    pytest() {
        echo "attempt $attempt"
        echo "source $attempt" > "$LIVE_REPORT_DIR/sources.md"
        local code=$FIRST report=${!#}
        if [[ $attempt == 2 ]]; then code=$LAST; fi
        if [[ $code != 4 ]]; then
            echo "<testsuite tests='$attempt' failures='$code'/>" > "${report#--junitxml=}"
        fi
        return "$code"
    }
    source "$1"
    """
    output = tmp_path / "output"
    summary = tmp_path / "summary"
    env = dict(
        os.environ,
        GITHUB_OUTPUT=str(output),
        GITHUB_STEP_SUMMARY=str(summary),
        FIRST=str(first),
        LAST=str(last),
    )
    subprocess.run(
        ["bash", "-c", script, "test", str(ROOT / "scripts/run_live_tests.sh")],
        cwd=tmp_path,
        env=env,
        check=True,
    )
    results = tmp_path / "live-results"
    assert len(list(results.iterdir())) == count
    outputs = dict(line.split("=") for line in output.read_text().splitlines())
    assert outputs == {"attempt": str(count), "pytest_exit": str(last)}
    if count == 2:
        assert (tmp_path / "pauses").read_text() == "60\n"
    else:
        assert not (tmp_path / "pauses").exists()
    for n in range(1, count + 1):
        path = results / f"attempt-{n}"
        code = first if n == 1 else last
        assert (path / "live-output.txt").read_text().strip() == f"attempt {n}"
        assert (path / "pytest-exit.txt").read_text().strip() == str(code)
        assert f"source {n}" in summary.read_text()
        xml = path / "live-report.xml"
        if code == 4:
            assert not xml.exists()
        else:
            assert f"tests='{n}' failures='{code}'" in xml.read_text()


async def test_timeout_then_gateway_error_has_no_third_attempt(monkeypatch):
    samples = []
    responses = [httpx.ReadTimeout("timeout"), httpx.Response(502)]

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(AsyncMock(side_effect=responses))
    ) as client:
        metrics.instrument(client, monkeypatch, samples, "test_timeout")
        with pytest.raises(httpx.HTTPStatusError) as error:
            await server._ckan_get(client, "package_search", {})
        assert error.value.response.status_code == 502
        assert [s.attempt for s in samples] == [1, 2]
