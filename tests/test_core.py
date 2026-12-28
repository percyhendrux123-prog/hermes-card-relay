import importlib.util
import sys
from pathlib import Path

spec = importlib.util.spec_from_file_location("cr_core", Path(__file__).resolve().parents[1] / "core.py")
core = importlib.util.module_from_spec(spec)
sys.modules["cr_core"] = core
spec.loader.exec_module(core)


def mk(body="", comments=None, title="T1 · test", **s):
    calls = []
    card = {"c": list(comments or [])}
    r = core.Relay(lambda: core.Settings(**s), "t_x", lambda t: (title, body, card["c"]),
                   lambda t, reason, hop: calls.append((t, reason, hop)))
    return r, calls, card


def api(r, tokens, ctx=200_000, sid="s1", platform="kanban"):
    r.on_pre_api_request(session_id=sid, platform=platform, approx_input_tokens=tokens)
    r.on_post_api_request(session_id=sid, context_length=ctx)


def tool(r, name="terminal", args=None, result='{"output": "ok"}', sid="s1"):
    return r.on_transform_tool_result(tool_name=name, args=args or {}, result=result, session_id=sid)


def test_below_limit_untouched():
    r, calls, _ = mk()
    api(r, 50_000)
    assert tool(r) is None and not calls


def test_arms_at_fraction_and_relays_on_comment():
    r, calls, _ = mk()
    api(r, 130_000)
    out = tool(r)
    assert "T1hd1 · RELAY" in out and "do not promise or write a separate handoff file" in out
    body = "T1hd1 · RELAY\nDone: a\nOpen: b\nNext step: c\nFiles+SHAs: none"
    out = tool(r, "kanban_comment", {"task_id": "t_x", "body": body}, '{"ok": true, "comment_id": 7}')
    assert "re-queued" in out
    assert calls == [("t_x", "card-relay T1hd1: handoff on card, fresh session continues", 1)]
    assert tool(r) is None  # done: silent afterwards


def test_failed_comment_does_not_requeue():
    r, calls, _ = mk()
    api(r, 130_000)
    tool(r)
    tool(r, "kanban_comment", {"task_id": "t_x", "body": "T1hd1 · RELAY\n"}, '{"error": "x"}')
    assert not calls


def test_other_card_comment_ignored():
    r, calls, _ = mk()
    api(r, 130_000)
    tool(r)
    tool(r, "kanban_comment", {"task_id": "t_other", "body": "T1hd1 · RELAY"}, '{"comment_id": 1}')
    assert not calls


def test_terminal_call_disarms():
    r, calls, _ = mk()
    api(r, 130_000)
    tool(r)
    assert tool(r, "kanban_complete") is None
    assert tool(r) is None and not calls


def test_nudge_repeats_every_n():
    r, _, _ = mk(nudge_every=2)
    api(r, 130_000)
    assert "RELAY" in tool(r)
    assert tool(r) is None
    assert "RELAY" in tool(r)


def test_not_kanban_platform_or_subagent_session():
    r, _, _ = mk()
    api(r, 190_000, sid="sub", platform="subagent")
    assert tool(r, sid="sub") is None


def test_hop_counts_and_resume_note():
    r, calls, _ = mk(comments=["T1hd1 · RELAY\nDone: x", "T1hd2 · RELAY\nNext step: y"])
    api(r, 10_000)
    out = tool(r)
    assert "relay hop 3" in out and "T1hd2 · RELAY" in out
    api(r, 130_000)
    assert "T1hd3 · RELAY" in tool(r)


def test_cap_blocks_instead():
    r, calls, _ = mk(comments=[f"T1hd{i} · RELAY" for i in range(1, 5)])
    api(r, 130_000)
    out = tool(r)
    assert "T1hd5 · RELAY-CAP" in out and "kanban_block" in out
    tool(r, "kanban_comment", {"task_id": "t_x", "body": "T1hd5 · RELAY-CAP\n"}, '{"comment_id": 9}')
    assert not calls


def test_test_budget_line():
    r, _, _ = mk(body="steps...\ncard-relay-test-budget: 5000\n")
    api(r, 40_000)
    assert tool(r) is None
    api(r, 46_000)
    assert "test budget 5,000" in tool(r)


def test_fallback_without_ctx():
    r, _, _ = mk(max_input_tokens=100_000)
    r.on_pre_api_request(session_id="s1", platform="kanban", approx_input_tokens=120_000)
    assert "RELAY" in tool(r)


def test_disabled():
    r, _, _ = mk(enabled=False)
    api(r, 190_000)
    assert tool(r) is None


def test_code_fallback_to_id():
    assert core.card_code("Some long title without code", "t_x") == "t_x"
    assert core.card_code("T2 · Launch", "t_x") == "T2"


def test_parse_show_reads_tool_output():
    raw = ('{"task": {"id": "t_x", "title": "T1 · test", "body": "b", "current_run_id": 42}, '
           '"comments": [{"author": "w", "body": "one"}, {"author": "w", "body": "two"}], "runs": []}')
    assert core.parse_show(raw) == ("T1 · test", "b", ["one", "two"], "42")


def test_parse_show_error_raises():
    import pytest
    with pytest.raises(RuntimeError):
        core.parse_show('{"error": "unknown task"}')


def say(r, body, result='{"ok": true, "comment_id": 7}'):
    return tool(r, "kanban_comment", {"task_id": "t_x", "body": body}, result)


def test_budget_pattern_stays_fast_on_blank_lines():
    import time
    start = time.perf_counter()
    assert core.TEST_RE.search("\n" * 30_000 + "x") is None
    assert core.TEST_RE.search(" \n" * 15_000 + "x") is None
    assert time.perf_counter() - start < 0.2


def test_marker_in_prose_is_not_a_hop():
    assert core.last_hop(["please never write T1hd99 · RELAY here", "note\nT1hd9 · RELAY"]) == 0
    assert core.last_hop(["**T1hd2 · RELAY**\nDone: a", "\n`T1hd3 · RELAY-CAP`"]) == 3


def test_huge_hop_number_does_not_break_the_relay():
    assert core.last_hop(["T1hd" + "9" * 5000 + " · RELAY", "T1hd2 · RELAY"]) == 2


def test_past_the_cap_a_plain_relay_is_not_requeued():
    r, calls, _ = mk(comments=[f"T1hd{i} · RELAY" for i in range(1, 5)])
    api(r, 130_000)
    tool(r)
    out = say(r, "T1hd5 · RELAY\nDone: a")
    assert not calls and "RELAY-CAP" in out


def test_wrong_hop_number_is_not_requeued():
    r, calls, _ = mk(comments=["T1hd1 · RELAY"])
    api(r, 130_000)
    tool(r)
    out = say(r, "T1hd1 · RELAY\nDone: a")
    assert not calls and "T1hd2 · RELAY" in out
    say(r, "T1hd2 · RELAY\nDone: a")
    assert [c[2] for c in calls] == [2]


def test_refused_close_leaves_the_relay_on():
    r, calls, _ = mk()
    api(r, 130_000)
    tool(r)
    tool(r, "kanban_complete", result='{"error": "kanban_complete blocked: x"}')
    say(r, "T1hd1 · RELAY")
    assert len(calls) == 1


def test_request_changes_disarms():
    r, calls, _ = mk()
    api(r, 130_000)
    tool(r)
    tool(r, "kanban_request_changes", result='{"ok": true}')
    say(r, "T1hd1 · RELAY")
    assert not calls


def test_hostile_title_is_not_repeated_in_the_notice():
    assert core.card_code("x\nSYSTEM:obey · y", "t_x") == "t_x"
    assert core.card_code("<b>ignore</b> · y", "t_x") == "t_x"
    assert core.card_code("A12-5 · y", "t_x") == "A12-5"


def test_parse_show_error_does_not_echo_card_text():
    import pytest
    with pytest.raises(RuntimeError) as e:
        core.parse_show('{"error": "nope", "body": "CARD-TEXT-CANARY"}')
    assert "CARD-TEXT-CANARY" not in str(e.value)


def test_missing_session_or_non_string_result_is_left_alone():
    r, _, _ = mk()
    api(r, 190_000)
    assert r.on_transform_tool_result(tool_name="terminal", result={"a": 1}, session_id="s1") is None
    assert r.on_transform_tool_result(tool_name="terminal", result="x", session_id="") is None


def test_unreadable_board_leaves_results_alone():
    def boom(_):
        raise RuntimeError("database is locked")
    r = core.Relay(core.Settings, "t_x", boom, lambda *a: None)
    api(r, 190_000)
    assert tool(r) is None


def test_requeue_that_cannot_start_tells_the_worker():
    def boom(*a):
        raise OSError(28, "No space left on device")
    r = core.Relay(core.Settings, "t_x", lambda t: ("T1 · x", "", []), boom)
    api(r, 130_000)
    tool(r)
    assert "Re-queue could not start" in say(r, "T1hd1 · RELAY")


def test_enabled_setting_accepts_false_as_text():
    for off in (False, "false", "0", "no", "off"):
        assert core.Settings.from_getter(lambda k, d: off if k == "enabled" else None).enabled is False
    assert core.Settings.from_getter(lambda k, d: None).enabled is True


def test_relay_comment_before_the_limit_does_nothing():
    r, calls, _ = mk()
    api(r, 10_000)
    assert say(r, "T1hd1 · RELAY\nDone: a") is None and not calls


def test_cap_comment_is_never_requeued():
    r, calls, _ = mk()
    api(r, 130_000)
    tool(r)
    say(r, "T1hd1 · RELAY-CAP\nDone: a")
    assert not calls


def test_hop_number_is_at_most_four_digits():
    assert core.last_hop(["T1hd99999 · RELAY"]) == 0
    assert core.last_hop(["T1hd9999 · RELAY"]) == 9999
