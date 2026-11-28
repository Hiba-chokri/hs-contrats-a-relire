"""Hybrid router: front-door triage, cheap path + exit check, escalations."""
from dataclasses import replace

from eval import evaluate, load_sets
from src import extraction, orchestrator
from src.extraction import VLM_COST

SETS = {s.set_id: s for s in load_sets()}


def test_hard_pages_skip_the_cheap_try():
    for ds in SETS.values():
        r = orchestrator.route(ds)
        if ds.source_format in orchestrator.HARD_FORMATS:
            assert r.path == "vlm" and r.cost == VLM_COST
            assert r.reason == "front-door triage sent hard page straight to VLM"
        else:
            assert r.path == "cheap" and r.reason == "cheap output passed exit check"


def test_bad_cheap_read_on_clean_page_escalates(monkeypatch):
    ds = SETS["01"]
    monkeypatch.setattr(orchestrator, "cheap_extract", lambda d: replace(
        extraction.cheap_extract(d), invoice=extraction._degrade(d.invoice)))
    r = orchestrator.route(ds)
    assert r.path == "vlm" and r.cost == extraction.CHEAP_COST + VLM_COST
    assert r.reason.startswith("exit check failed")


def test_low_vlm_confidence_goes_to_human(monkeypatch):
    monkeypatch.setattr(orchestrator, "expensive_extract", lambda d: replace(
        extraction.expensive_extract(d), confidence=0.5))
    r = orchestrator.route(SETS["03"])
    assert r.escalated_to_human
    assert r.reason.endswith("low VLM confidence — escalated to human")


def test_eval_headline():
    by = {r["policy"]: r for r in evaluate()}
    assert by["router"]["accuracy"] == by["always_expensive"]["accuracy"] == 1.0
    saving = 1 - by["router"]["cost"] / by["always_expensive"]["cost"]
    assert round(saving, 2) == 0.46
