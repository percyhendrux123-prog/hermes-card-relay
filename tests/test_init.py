"""The Hermes wiring: which processes relay, and what the helper is started with."""
import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("cr_pkg", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
plugin = importlib.util.module_from_spec(spec)
sys.modules["cr_pkg"] = plugin
spec.loader.exec_module(plugin)


class Ctx:
    def __init__(self, run_id=7, comments=()):
        self.hooks = {}
        self.shown = {"task": {"title": "T1 · x", "body": "", "current_run_id": run_id},
                      "comments": [{"body": c} for c in comments]}

    def register_hook(self, name, fn):
        self.hooks[name] = fn

    def get_config(self, key, default):
        return default

    def dispatch_tool(self, name, args):
        return json.dumps(self.shown)


def relay(ctx, monkeypatch, tmp_path, task="t_x", run_env="5"):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_KANBAN_TASK", task)
    if run_env is None:
        monkeypatch.delenv("HERMES_KANBAN_RUN_ID", raising=False)
    else:
        monkeypatch.setenv("HERMES_KANBAN_RUN_ID", run_env)
    started = []
    monkeypatch.setattr(plugin.shutil, "which", lambda n: "/bin/hermes-x")
    monkeypatch.setattr(plugin.subprocess, "Popen", lambda argv, **kw: started.append((argv, kw)))
    plugin.register(ctx)
    h = ctx.hooks
    h["pre_api_request"](session_id="s", platform="kanban", approx_input_tokens=190_000)
    h["post_api_request"](session_id="s", context_length=200_000)
    h["transform_tool_result"](tool_name="terminal", args={}, result="{}", session_id="s")
    out = h["transform_tool_result"](tool_name="kanban_comment", args={"body": "T1hd1 · RELAY\nDone: CARD-TEXT"},
                                     result='{"ok": true, "comment_id": 1}', session_id="s")
    return out, started


def test_helper_gets_this_workers_run_not_the_cards_newest(monkeypatch, tmp_path):
    # the card says run 7 is current; this worker is run 5 and no longer owns it
    _, started = relay(Ctx(run_id=7), monkeypatch, tmp_path, run_env="5")
    argv, kw = started[0]
    assert argv[2:5] == ["t_x", "5", "1"]
    assert kw["start_new_session"] is True and "shell" not in kw


def test_run_id_falls_back_to_the_card(monkeypatch, tmp_path):
    _, started = relay(Ctx(run_id=7), monkeypatch, tmp_path, run_env=None)
    assert started[0][0][3] == "7"


def test_no_run_id_anywhere_means_no_helper(monkeypatch, tmp_path):
    out, started = relay(Ctx(run_id=None), monkeypatch, tmp_path, run_env=None)
    assert not started and "Re-queue could not start" in out


def test_outside_a_kanban_worker_nothing_happens(monkeypatch, tmp_path):
    out, started = relay(Ctx(), monkeypatch, tmp_path, task="")
    assert out is None and not started and not (tmp_path / "plugin-data").exists()


def test_log_never_holds_comment_text(monkeypatch, tmp_path):
    relay(Ctx(), monkeypatch, tmp_path)
    assert "CARD-TEXT" not in (tmp_path / "plugin-data" / "card-relay" / "events.log").read_text()


def test_outside_a_kanban_worker_settings_are_not_even_read(monkeypatch, tmp_path):
    ctx = Ctx()
    read = []
    ctx.get_config = lambda k, d: read.append(k) or d
    relay(ctx, monkeypatch, tmp_path, task="")
    assert not read
