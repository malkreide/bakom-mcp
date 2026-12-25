"""Messung nur im Live-Test. Keine URLs, Parameter, Header oder Antworttexte speichern."""

from __future__ import annotations

import json
from collections import Counter
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from functools import wraps
from math import ceil
from pathlib import Path
from time import monotonic

import httpx

from bakom_mcp import server

CKAN = "ckan.opendata.swiss"


@dataclass
class Sample:
    host: str
    outcome: str
    seconds: float
    attempt: int
    test: str


def instrument(client, monkeypatch, samples, test):
    """Zähle nur Versuche innerhalb desselben CKAN- oder SPARQL-Aufrufs.

    Verschiedene SPARQL-Abfragen eines Tests sind keine Wiederholungen.
    Ein eigener Kontext pro Aufruf hält parallele Anfragen auseinander.
    """
    attempt = ContextVar("attempt", default=None)

    def scoped(fn):
        @wraps(fn)
        async def call(*args, **kwargs):
            token = attempt.set(0)
            try:
                return await fn(*args, **kwargs)
            finally:
                attempt.reset(token)

        return call

    for name in ("_ckan_get", "_sparql"):
        monkeypatch.setattr(server, name, scoped(getattr(server, name)))

    send = client.send

    @wraps(send)
    async def measured(request, **kwargs):
        number = attempt.get()
        if number is not None:
            attempt.set(number + 1)
        outcome = None
        start = monotonic()
        try:
            response = await send(request, **kwargs)
        except httpx.RequestError as exc:
            outcome = type(exc).__name__
            raise
        else:
            outcome = str(response.status_code)
            return response
        finally:
            if request.url.host in server.ALLOWED_EGRESS_HOSTS and outcome is not None:
                samples.append(
                    Sample(request.url.host, outcome, monotonic() - start, (number or 0) + 1, test)
                )

    monkeypatch.setattr(client, "send", measured)


def report(directory: Path, samples: list[Sample], ckan_seconds: float):
    directory.mkdir(parents=True, exist_ok=True)
    data = {"ckan_test_seconds": ckan_seconds, "requests": [asdict(s) for s in samples]}
    (directory / "sources.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    if not samples:
        return
    lines = [
        "| Quelle | Anfragen inkl. Wiederholungen | Davon wiederholt | HTTP / Fehler | p95 | Maximum |",
        "|---|---:|---:|---|---:|---:|",
    ]
    hosts = {s.host for s in samples}
    for host in sorted(hosts):
        group = [s for s in samples if s.host == host]
        counts = Counter(s.outcome for s in group)
        outcomes = ", ".join(f"{n}× {key}" for key, n in sorted(counts.items()))
        times = sorted(s.seconds for s in group)
        p95 = times[ceil(0.95 * len(group)) - 1]
        retries = sum(s.attempt > 1 for s in group)
        lines.append(
            f"| {host} | {len(group)} | {retries} | {outcomes} | {p95:.2f} s | {times[-1]:.2f} s |"
        )
    if CKAN in hosts:
        lines += ["", f"CKAN-Tests zusammen {ckan_seconds:.2f} s (Richtwert unter 120 s)."]
        if ckan_seconds >= 120:
            lines.append("**Auffällig lange Laufzeit. Bitte mit den vorigen Läufen vergleichen.**")
    (directory / "sources.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
