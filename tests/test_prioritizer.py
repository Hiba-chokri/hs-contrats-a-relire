"""Review-queue model on the official challenge-06 data: runs from config,
beats the simple-rule baseline, tunes on the history only, explains ranks."""
import json
import shutil

import pytest

from src import prioritizer

CH = prioritizer.load(prioritizer.CHALLENGES / "c06")
RES = prioritizer.run(CH)


def test_every_evaluation_case_is_ranked_and_explained():
    q = RES.queue
    assert len(q) == len(CH.eval_inputs) == 600 and q[CH.id].is_unique
    assert q["probabilite"].is_monotonic_decreasing
    assert set(q["prediction"]) <= {"yes", "no"}
    assert (q.loc[q["priorite"] == "Haute", "points_de_vigilance"] != "—").all()


def test_model_beats_simple_rule_in_cv_and_on_latest_dates():
    assert RES.cv_macro_f1 > RES.cv_baseline_f1 + 0.03
    assert RES.time_macro_f1 > RES.time_baseline_f1 + 0.03


def test_holdout_is_strictly_later_than_training_part():
    assert RES.time_split > CH.history["observation_date"].min()


def test_exports(tmp_path, monkeypatch):
    monkeypatch.setattr(prioritizer, "OUTPUTS", tmp_path)
    ranked, preds = prioritizer.export(CH, RES)
    assert sum(1 for _ in open(preds)) == 601


def test_wrong_columns_fail_clearly(tmp_path):
    for f in CH.folder.iterdir():
        shutil.copy(f, tmp_path / f.name)
    cfg = dict(CH.config, features=["not_a_column"])
    (tmp_path / "config.json").write_text(json.dumps(cfg))
    with pytest.raises(ValueError, match="not_a_column"):
        prioritizer.load(tmp_path)


def test_priority_levels_are_ordered_by_reliability():
    rates = {b["band"]: b["needed_changes"] for b in RES.band_stats}
    assert rates["Haute"] > rates["Moyenne"] > rates["Basse"]


def test_reviewer_labels_retrain_without_touching_the_holdout():
    ids = list(RES.queue[CH.id][:20])
    extra = prioritizer.extra_labels(CH, {i: True for i in ids})
    r = prioritizer.run(CH, extra)
    # Same hold-out cases (only official history); the threshold may move.
    assert r.n_extra == 20
    assert sum(b["cases"] for b in r.band_stats) == sum(b["cases"] for b in RES.band_stats)
    assert r.time_split == RES.time_split


def test_queue_review_is_role_checked_and_audited(tmp_path, monkeypatch):
    from src import auth, store
    monkeypatch.setenv("HS_DB_PATH", str(tmp_path / "t.db"))
    import secrets
    pw = {u["username"]: secrets.token_urlsafe(12)   # throwaway test passwords
          for u in json.loads(auth.DEMO_USERS_FILE.read_text())["users"]}
    store.init_db(); auth.seed_demo_users(passwords=pw)
    with pytest.raises(auth.AccessDenied):
        store.record_queue_review(auth.authenticate("amina", pw["amina"]), "c06",
                                  "contract-review-1858", True, "review:contract")
    yk = auth.authenticate("youssef", pw["youssef"])
    store.record_queue_review(yk, "c06", "contract-review-1858", True, "review:contract")
    with pytest.raises(ValueError):
        store.record_queue_review(yk, "c06", "contract-review-1858", False, "review:contract")
    assert [a["action"] for a in store.audit_trail("contract-review-1858")] == [
        "access.denied", "queue.review"]
