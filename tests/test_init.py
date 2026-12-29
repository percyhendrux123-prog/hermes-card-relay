"""The Hermes wiring: which processes relay, and that the plugin never touches the board."""
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("cr_pkg", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
plugin = importlib.util.module_from_spec(spec)
sys.modules["cr_pkg"] = plugin
spec.loader.exec_module(plugin)


class Ctx:
    def __init__(self, comments=()):
        self.hooks = {}
        self.dispatched = []
        self.shown = {"task": {"title": "T1 · x", "body": "", "current_run_id": 7},
                      "comments": [{"body": c} for c in comments]}

    def register_hook(self, name, fn):
        self.hooks[name] = fn

    def get_config(self, key, default):
        return default

    def dispatch_tool(self, name, args):
        self.dispatched.append(name)
        return json.dumps(self.shown)


def relay(ctx, monkeypatch, tmp_path, task="t_x", run_env="5"):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_KANBAN_TASK", task)
    if run_env is None:
        monkeypatch.delenv("HERMES_KANBAN_RUN_ID", raising=False)
    else:
        monkeypatch.setenv("HERMES_KANBAN_RUN_ID", run_env)
    started = []
    for name in ("Popen", "run"):
        monkeypatch.setattr(subprocess, name, lambda argv, **kw: started.append(argv))
    monkeypatch.setattr(os, "system", started.append)
    plugin.register(ctx)
    h = ctx.hooks
    h["pre_api_request"](session_id="s", platform="kanban", approx_input_tokens=190_000)
    h["post_api_request"](session_id="s", context_length=200_000)
    h["transform_tool_result"](tool_name="terminal", args={}, result="{}", session_id="s")
    out = h["transform_tool_result"](tool_name="kanban_comment", args={"body": "T1hd1 · RELAY\nDone: CARD-TEXT"},
                                     result='{"ok": true, "comment_id": 1}', session_id="s")
    return out, started


def test_a_relay_never_reclaims_or_starts_a_process(monkeypatch, tmp_path):
    # The card says run 7 is current; this worker is run 5, or doesn't know its run.
    for run_env in ("5", "7", None):
        ctx = Ctx()
        out, started = relay(ctx, monkeypatch, tmp_path, run_env=run_env)
        assert started == [] and set(ctx.dispatched) == {"kanban_show"}
        assert "kanban_block" in out and "not re-queued automatically" in out


def test_outside_a_kanban_worker_nothing_happens(monkeypatch, tmp_path):
    ctx = Ctx()
    out, started = relay(ctx, monkeypatch, tmp_path, task="")
    assert out is None and not started and not ctx.dispatched and not (tmp_path / "plugin-data").exists()


def test_log_never_holds_comment_text(monkeypatch, tmp_path):
    relay(Ctx(), monkeypatch, tmp_path)
    assert "CARD-TEXT" not in (tmp_path / "plugin-data" / "card-relay" / "events.log").read_text()


def test_outside_a_kanban_worker_settings_are_not_even_read(monkeypatch, tmp_path):
    ctx = Ctx()
    read = []
    ctx.get_config = lambda k, d: read.append(k) or d
    relay(ctx, monkeypatch, tmp_path, task="")
    assert not read
