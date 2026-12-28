"""card-relay core: a kanban worker near its context limit hands off on the card and is re-queued.

Pure logic; the Hermes wiring is in ``__init__.py``. Board access goes through small callables so
tests can fake them.

Flow (one worker process = one session, one long turn):
1. pre/post_api_request keep the live input-token count and the model's context length.
2. transform_tool_result: once the count passes the limit, the next tool result gets the relay
   instruction appended (a kanban worker has no second user turn, so pre_llm_call cannot reach it).
3. The worker finishes the step it is on and posts one comment ``<CODE>hd<N> · RELAY`` with
   Done / Open / Next / Files. When that kanban_comment succeeds, a detached helper (requeue.py)
   reclaims the card: the run closes as ``reclaimed`` and the dispatcher starts a fresh session.
4. A fresh session on a card that already has RELAY comments gets a one-line pointer to the latest.
5. After ``max_hops`` relays the worker writes ``RELAY-CAP`` and blocks the card instead.
"""
from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass
from typing import Any, Callable, Optional

MARK = "[card-relay]"
RELAY_RE = re.compile(r"\S{0,64}?hd(\d{1,4}) · RELAY(-CAP)?(?![\w-])")
# Blanks only, never newlines: \s here made a card body full of blank lines take seconds to search.
TEST_RE = re.compile(r"^[ \t]*card-relay-test-budget:[ \t]*(\d{1,9})[ \t\r]*$", re.M)
TERMINAL_TOOLS = frozenset({"kanban_complete", "kanban_block", "kanban_request_review",
                            "kanban_request_changes"})


def relay_marker(body: str) -> Optional[re.Match]:
    """The RELAY marker that opens a comment's first line, or None. A mention further in is not one."""
    line = (body or "").strip().split("\n", 1)[0][:200]
    return RELAY_RE.match(line.lstrip("`*#> \t"))


def succeeded(result: str) -> bool:
    """True when a kanban tool result is a JSON object without an ``error``."""
    try:
        d = json.loads(result)
    except (ValueError, RecursionError):
        return False
    return isinstance(d, dict) and not d.get("error")


@dataclass
class Settings:
    enabled: bool = True
    relay_fraction: float = 0.6   # share of the model's context window; compression runs at 0.85
    max_input_tokens: int = 150_000  # used when the context window is unknown (0 = off)
    max_hops: int = 4
    nudge_every: int = 4          # re-append the instruction every N tool results until it is done

    @classmethod
    def from_getter(cls, get: Callable[[str, Any], Any]) -> "Settings":
        d = cls()

        def g(k, cast):
            try:
                v = get(k, None)
                return cast(v) if v is not None else getattr(d, k)
            except Exception:
                return getattr(d, k)

        return cls(enabled=g("enabled", lambda v: str(v).lower() not in ("0", "false", "no", "off")),
                   relay_fraction=g("relay_fraction", float), max_input_tokens=g("max_input_tokens", int),
                   max_hops=g("max_hops", int), nudge_every=max(1, g("nudge_every", int)))


def parse_show(raw) -> tuple[str, str, list[str], str]:
    """``kanban_show`` tool output -> (title, body, [comment bodies], current run id)."""
    d = json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(d, dict) or not isinstance(d.get("task"), dict):
        raise RuntimeError("kanban_show returned no task")  # never repeat card text into the log
    t = d["task"]
    comments = [str(c.get("body") or "") for c in (d.get("comments") or []) if isinstance(c, dict)]
    run = t.get("current_run_id")
    return (t.get("title") or "", t.get("body") or "", comments, "" if run is None else str(run))


def card_code(title: str, task_id: str) -> str:
    head = (title or "").split(" · ", 1)[0].strip()
    # The code is repeated inside the instruction to the worker: letters, digits and ._#/- only.
    return head if re.fullmatch(r"[\w.#/-]{1,24}", head) else task_id


def last_hop(comments: list[str]) -> int:
    n = 0
    for body in comments:
        m = relay_marker(body)
        if m:
            n = max(n, int(m.group(1)))
    return n


def relay_instruction(code: str, hop: int, task_id: str, why: str) -> str:
    return (
        f"\n\n{MARK} This session is near its context limit ({why}). Do not start new work. "
        "Finish only the step you are on (a few tool calls at most). If the whole card can be "
        "finished and closed in about 3 more tool calls, finish and close it normally instead. "
        f"Otherwise post ONE kanban_comment on {task_id} whose first line is exactly "
        f"`{code}hd{hop} · RELAY`, then these lines:\n"
        "Done: what this session finished, with proof (commands, exit codes, ids).\n"
        "Open: every unfinished item, carried from earlier RELAY comments too; drop nothing.\n"
        "Next step: the single next action, concrete enough to start without re-reading.\n"
        "Files+SHAs: files changed, commits, branches, anything uncommitted.\n"
        "Never put secret values in it. That comment is the handoff: do not promise or write a "
        "separate handoff file. After the comment succeeds this session is stopped and the card "
        "is re-queued automatically; a fresh session continues from your comment. Make no tool "
        "call after it; reply with one line."
    )


def cap_instruction(code: str, hop: int, task_id: str, why: str, max_hops: int) -> str:
    return (
        f"\n\n{MARK} This session is near its context limit ({why}) and the card has already "
        f"relayed {max_hops} times (the cap). Finish only the step you are on. Then post ONE "
        f"kanban_comment on {task_id} whose first line is exactly `{code}hd{hop} · RELAY-CAP`, "
        "with Done / Open / Next step / Files+SHAs lines (no secrets), then call kanban_block "
        f"with kind=needs_input and reason \"card relay cap ({max_hops} hops) reached: a human to "
        "split the card or allow more hops; handoff is the RELAY-CAP comment\"."
    )


def resume_note(code: str, prev: int) -> str:
    return (f"\n\n{MARK} This card is on relay hop {prev + 1}. Resume from the latest comment "
            f"`{code}hd{prev} · RELAY`: start at its Next step, keep its Open items, and do not redo "
            "its Done items. Verify cheaply only if something looks off.")


class Relay:
    def __init__(self, settings_fn: Callable[[], Settings], task_id: str,
                 card_fn: Callable[[str], tuple[str, str, list[str]]],
                 requeue_fn: Callable[[str, str, int], None],
                 log_fn: Callable[..., None] = lambda *a, **k: None):
        self.settings_fn = settings_fn
        self.task_id = task_id
        self.card_fn = card_fn          # task_id -> (title, body, [comment bodies])
        self.requeue_fn = requeue_fn    # (task_id, reason, hop)
        self.log = log_fn
        self.lock = threading.RLock()
        self.s: dict[str, dict] = {}
        self._card: Optional[tuple[str, str, list[str]]] = None

    def _st(self, sid: str) -> dict:
        return self.s.setdefault(sid, {"tokens": 0, "ctx": 0, "platform": "", "first": 0,
                                       "armed": False, "since": 0, "done": False, "noted": False})

    def card(self, refresh: bool = False):
        if self._card is None or refresh:
            try:
                self._card = self.card_fn(self.task_id)
            except Exception as e:  # board unreadable: relay stays off for this call
                self.log("card_read_failed", error=str(e))
                return None
        return self._card

    # ---- hooks ----------------------------------------------------------------
    def on_pre_api_request(self, session_id: str = "", platform: str = "", approx_input_tokens: Any = 0,
                           **_: Any) -> None:
        if not session_id:
            return
        with self.lock:
            st = self._st(session_id)
            try:
                st["tokens"] = int(approx_input_tokens or 0)
            except (TypeError, ValueError):
                pass
            if platform:
                st["platform"] = platform
            if not st["first"]:
                st["first"] = st["tokens"]

    def on_post_api_request(self, session_id: str = "", context_length: Any = 0, **_: Any) -> None:
        if not session_id:
            return
        with self.lock:
            try:
                c = int(context_length or 0)
            except (TypeError, ValueError):
                c = 0
            if c > 0:
                self._st(session_id)["ctx"] = c

    def limit(self, st: dict, s: Settings) -> tuple[int, str]:
        card = self.card()
        if card:
            m = TEST_RE.search(card[1] or "")
            if m:
                return st["first"] + int(m.group(1)), f"test budget {int(m.group(1)):,} tokens over the session start"
        if st["ctx"] and s.relay_fraction > 0:
            return int(st["ctx"] * s.relay_fraction), f"{round(100 * s.relay_fraction)}% of the {st['ctx']:,}-token context"
        if s.max_input_tokens > 0:
            return s.max_input_tokens, f"{s.max_input_tokens:,}-token limit"
        return 0, ""

    def on_transform_tool_result(self, tool_name: str = "", args: Any = None, result: Any = None,
                                 session_id: str = "", **_: Any) -> Optional[str]:
        s = self.settings_fn()
        if not s.enabled or not self.task_id or not session_id or not isinstance(result, str):
            return None
        with self.lock:
            st = self.s.get(session_id)
            if not st or st["platform"] != "kanban" or st["done"]:
                return None
            args = args if isinstance(args, dict) else {}
            if tool_name in TERMINAL_TOOLS:
                if succeeded(result):  # a refused close leaves the card open: keep watching
                    st["done"] = True
                return None
            card = self.card()
            if not card:
                return None
            title, _body, comments = card
            code = card_code(title, self.task_id)
            # A RELAY comment on our own card: hand off and re-queue.
            if tool_name == "kanban_comment" and st["armed"]:
                body = str(args.get("body") or "")
                tid = str(args.get("task_id") or self.task_id)
                m = relay_marker(body)
                if tid == self.task_id and m and not m.group(2) and '"comment_id"' in result:
                    hop = st["hop"]
                    if hop > s.max_hops:
                        return result + cap_instruction(code, hop, self.task_id, st["why"], s.max_hops)
                    if int(m.group(1)) != hop:  # a repeated number would never reach the cap
                        return result + (f"\n\n{MARK} Not re-queued: post the handoff again with the first "
                                         f"line exactly `{code}hd{hop} · RELAY`.")
                    st["done"] = True
                    reason = f"card-relay {code}hd{hop}: handoff on card, fresh session continues"
                    try:
                        self.requeue_fn(self.task_id, reason, hop)
                    except Exception as e:
                        self.log("requeue_launch_failed", error=str(e))
                        return result + f"\n\n{MARK} Re-queue could not start ({e}). Close or block the card normally."
                    self.log("relayed", task=self.task_id, hop=hop, tokens=st["tokens"])
                    return result + (f"\n\n{MARK} Handoff recorded. The card is being re-queued and this "
                                     "session stopped. Make no more tool calls; reply with one line.")
                return None
            prev = last_hop(comments)
            note = ""
            if prev and not st["noted"]:
                st["noted"] = True
                note = resume_note(code, prev)
            lim, why = self.limit(st, s)
            if not st["armed"]:
                if not lim or st["tokens"] < lim:
                    return result + note if note else None
                st["armed"], st["since"] = True, 0
                st["hop"] = prev + 1
                st["why"] = f"{st['tokens']:,} input tokens; limit {why}"
                self.log("armed", task=self.task_id, hop=st["hop"], tokens=st["tokens"], limit=lim)
            else:
                st["since"] += 1
                if st["since"] % s.nudge_every:
                    return result + note if note else None
            hop = st["hop"]
            if hop > s.max_hops:
                text = cap_instruction(code, hop, self.task_id, st["why"], s.max_hops)
            else:
                text = relay_instruction(code, hop, self.task_id, st["why"])
            return result + note + text
