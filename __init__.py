"""card-relay: kanban workers near the context limit hand off on the card and re-queue.

Public surfaces only: hooks via ``ctx.register_hook``, settings via ``ctx.get_config``, the card is
read with the ``kanban_show`` tool through ``ctx.dispatch_tool``, and the re-queue is the documented
``hermes kanban show --json`` / ``hermes kanban reclaim`` CLI, run by a detached helper (requeue.py).
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from .core import Relay, Settings, parse_show

logger = logging.getLogger(__name__)
HERE = Path(__file__).resolve().parent


def _data_dir() -> Path:
    home = Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes")
    return home / "plugin-data" / "card-relay"


def _log(event: str, **kw) -> None:
    try:
        d = _data_dir()
        d.mkdir(parents=True, exist_ok=True)
        with (d / "events.log").open("a") as f:
            f.write(json.dumps({"t": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "event": event,
                                "pid": os.getpid(), **kw}, default=str) + "\n")
    except Exception:
        pass


def register(ctx):
    task_id = os.environ.get("HERMES_KANBAN_TASK", "")
    # This worker's own run. The card's current run can already belong to a replacement worker.
    run = {"id": os.environ.get("HERMES_KANBAN_RUN_ID", "")}

    def card(tid: str):
        title, body, comments, run_id = parse_show(ctx.dispatch_tool("kanban_show", {"task_id": tid}))
        if run_id and not run["id"]:
            run["id"] = run_id
        return title, body, comments

    def requeue(tid: str, reason: str, hop: int) -> None:
        hermes = shutil.which("hermes")
        if not hermes:
            raise RuntimeError("hermes CLI not found on PATH")
        if not run["id"]:
            raise RuntimeError("current run id unknown")
        d = _data_dir()
        d.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ, CARD_RELAY_HERMES=hermes)
        with open(d / "helper.out", "ab") as out:
            subprocess.Popen([sys.executable, str(HERE / "requeue.py"), tid, run["id"], str(hop), reason],
                             env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                             start_new_session=True, close_fds=True)

    def settings() -> Settings:
        return Settings.from_getter(lambda k, d: ctx.get_config(k, d))

    relay = Relay(settings, task_id, card, requeue, _log)

    def wrap(fn):
        def h(**kw):
            if not task_id:
                return None  # only kanban worker processes relay
            try:
                return fn(**kw)
            except Exception:
                logger.debug("card-relay hook failed", exc_info=True)
                return None
        return h

    ctx.register_hook("pre_api_request", wrap(relay.on_pre_api_request))
    ctx.register_hook("post_api_request", wrap(relay.on_post_api_request))
    ctx.register_hook("transform_tool_result", wrap(relay.on_transform_tool_result))
