import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

spec = importlib.util.spec_from_file_location("cr_requeue", Path(__file__).resolve().parents[1] / "requeue.py")
rq = importlib.util.module_from_spec(spec)
sys.modules["cr_requeue"] = rq
spec.loader.exec_module(rq)


def show(status="running", runs=((1, "reclaimed"), (2, "running")), last="T1hd1 · RELAY\nDone: a"):
    return {"task": {"id": "t_x", "status": status},
            "runs": [{"id": i, "status": s} for i, s in runs],
            "comments": [{"author": "w", "body": "earlier"}, {"author": "w", "body": last}]}


def test_decide_reclaims_same_run_with_relay_comment():
    assert rq.decide(show(), "2", 1) == "reclaim"


def test_decide_skips_other_run_or_status():
    assert rq.decide(show(), "1", 1) == "skip_not_same_claim"
    assert rq.decide(show(status="ready"), "2", 1) == "skip_not_same_claim"
    assert rq.decide(show(runs=((2, "reclaimed"),)), "2", 1) == "skip_not_same_claim"


def test_decide_skips_without_relay_comment_or_wrong_hop():
    assert rq.decide(show(last="ordinary comment"), "2", 1) == "skip_no_relay_comment"
    assert rq.decide(show(), "2", 2) == "skip_no_relay_comment"


def run_main(tmp_path, monkeypatch, show_out, reclaim_rc=0):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("CARD_RELAY_HERMES", "hermes-x")
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        if cmd[2] == "show":
            return SimpleNamespace(returncode=0, stdout=json.dumps(show_out), stderr="")
        return SimpleNamespace(returncode=reclaim_rc, stdout="", stderr="")

    rc = rq.main(["t_x", "2", "1", "card-relay T1hd1: handoff"], run=fake_run, sleep=lambda s: None)
    log = [json.loads(line)["event"] for line in rq.log_path().read_text().splitlines()]
    return rc, calls, log


def test_main_calls_public_cli(tmp_path, monkeypatch):
    rc, calls, log = run_main(tmp_path, monkeypatch, show())
    assert rc == 0 and log == ["reclaimed"]
    assert calls == [["hermes-x", "kanban", "show", "t_x", "--json"],
                     ["hermes-x", "kanban", "reclaim", "t_x", "--reason", "card-relay T1hd1: handoff"]]


def test_main_skip_does_not_reclaim(tmp_path, monkeypatch):
    rc, calls, log = run_main(tmp_path, monkeypatch, show(status="done"))
    assert rc == 0 and log == ["skip_not_same_claim"] and len(calls) == 1


def test_main_logs_refused(tmp_path, monkeypatch):
    _, _, log = run_main(tmp_path, monkeypatch, show(), reclaim_rc=1)
    assert log == ["reclaim_refused"]


def test_decide_does_not_reclaim_a_cap_comment():
    assert rq.decide(show(last="T1hd1 · RELAY-CAP\nDone: a"), "2", 1) == "skip_no_relay_comment"


def test_decide_wants_the_marker_at_the_start():
    assert rq.decide(show(last="do not post T1hd1 · RELAY yet"), "2", 1) == "skip_no_relay_comment"


def test_decide_skips_finished_blocked_and_empty_cards():
    for status in ("done", "blocked", "review", "archived", None):
        assert rq.decide(show(status=status), "2", 1) == "skip_not_same_claim"
    assert rq.decide({}, "2", 1) == "skip_not_same_claim"


def test_second_helper_after_the_reclaim_does_nothing(tmp_path, monkeypatch):
    rc, calls, log = run_main(tmp_path, monkeypatch, show(status="ready", runs=((2, "reclaimed"),)))
    assert rc == 0 and len(calls) == 1 and log == ["skip_not_same_claim"]


def test_show_failure_does_not_reclaim(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    calls = []

    def locked(cmd, **kw):
        calls.append(cmd)
        return SimpleNamespace(returncode=1, stdout="", stderr="database is locked")

    assert rq.main(["t_x", "2", "1", "r"], run=locked, sleep=lambda s: None) == 1
    assert len(calls) == 1
