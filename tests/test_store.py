"""Tests for the storage layer. Run: python -m pytest tests -q"""
import sqlite3

import pytest

from eval import load_sets
from src import store


@pytest.fixture
def db(tmp_path, monkeypatch):
    p = tmp_path / "t.db"
    monkeypatch.setenv("HS_DB_PATH", str(p))
    store.init_db()
    return p


def _set(set_id):
    return next(s for s in load_sets() if s.set_id == set_id)


def test_process_persists_flags_with_evidence(db):
    ext_id = store.process_docset(_set("02"))
    ext = store.latest_extraction("02")
    assert ext["id"] == ext_id and ext["path"] == "cheap"
    flags = store.get_discrepancies(ext_id)
    assert [f["kind"] for f in flags] == ["price_mismatch"]
    assert isinstance(flags[0]["expected"], float) and flags[0]["delta"] > 0


def test_every_set_matches_ground_truth_through_the_store(db):
    for ds in load_sets():
        ext_id = store.process_docset(ds)
        kinds = {f["kind"] for f in store.get_discrepancies(ext_id)}
        assert kinds == set(ds.ground_truth), ds.set_id


def test_hard_docs_go_to_vlm(db):
    store.process_docset(_set("03"))
    assert store.latest_extraction("03")["path"] == "vlm"


def test_review_is_recorded_once_and_audited(db):
    ext_id = store.process_docset(_set("01"))
    store.record_review(ext_id, "approve", "Amina", "RAS")
    assert store.get_review(ext_id)["decision"] == "approve"
    with pytest.raises(ValueError):
        store.record_review(ext_id, "reject", "Amina")
    actions = [a["action"] for a in store.audit_trail("01")]
    assert actions == ["extraction", "reconciliation", "awaiting_human_review",
                       "review.approve"]


def test_review_validation(db):
    ext_id = store.process_docset(_set("01"))
    with pytest.raises(ValueError):
        store.record_review(ext_id, "pay", "Amina")
    with pytest.raises(ValueError):
        store.record_review(ext_id, "approve", "  ")


def test_audit_log_is_append_only(db):
    store.process_docset(_set("01"))
    conn = sqlite3.connect(db)
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("UPDATE audit_log SET actor = 'x'")
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("DELETE FROM audit_log")
    conn.close()


def test_fixtures_are_not_touched(db):
    before = [s.model_dump_json() for s in load_sets()]
    for ds in load_sets():
        store.process_docset(ds)
    assert [s.model_dump_json() for s in load_sets()] == before
