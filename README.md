# card-relay

A Hermes plugin for Kanban workers. When a worker session gets close to its context limit, it
finishes the step it is on, writes its handoff as one comment on the card, and the card is
re-queued. The dispatcher starts a fresh session, which picks up from that comment. Nobody has to
notice the long session or restart the card by hand.

## What it does

- Watches the worker's input tokens against the model's context window.
- Past a set share of the window (default 60%; Hermes compression runs at 85%), it appends an
  instruction to the next tool result: finish the current step, then post one comment whose first
  line is `<CODE>hd<N> · RELAY`, followed by `Done:`, `Open:`, `Next step:` and `Files+SHAs:`.
- When that comment posts, a helper checks the card and, if this run still holds it, reclaims it so
  it goes back to the queue. The card's comment
  thread is the record; no handoff file is written.
- The next session on the card gets a one-line pointer to the latest RELAY comment: start at its
  Next step, keep its Open items, don't redo its Done items.
- After `max_hops` relays (default 4) the worker is asked to write `RELAY-CAP` and block the card for
  a human. The plugin starts no further re-queue, even if the worker writes a plain `RELAY`.
- A handoff with the wrong hop number is not re-queued; the worker is told the exact first line.
- Once a worker has closed, blocked, requested review or requested changes (and the call succeeded),
  it is left alone.

`<CODE>` is the first word of the card title when the title looks like `CODE · title` (letters,
digits and `._#/-` only, 24 characters or fewer); otherwise it is the task id.

## How

1. `pre_api_request` and `post_api_request` record the session's `approx_input_tokens` and the
   model's `context_length`.
2. `transform_tool_result` appends the relay instruction once the limit is passed. A Kanban worker
   runs one long turn with no second user message, so `pre_llm_call` can't reach it mid-run; a tool
   result can. The instruction repeats every `nudge_every` tool results until the comment is posted.
3. The card (title, body, comments, current run id) is read with the `kanban_show` tool through
   `ctx.dispatch_tool`.
4. When the worker's `kanban_comment` with the RELAY first line succeeds, the plugin starts
   `requeue.py` as a detached process. It waits 4 seconds, runs `hermes kanban show <id> --json`,
   checks the card is still running on the worker's own run (`HERMES_KANBAN_RUN_ID`) and its newest
   comment is a RELAY for that hop, then runs
   `hermes kanban reclaim <id> --reason "card-relay <CODE>hdN: handoff on card, fresh session continues"`.
   The run closes as `reclaimed` and the dispatcher picks the card up on its next tick.

It uses only public plugin surfaces: `ctx.register_hook`, `ctx.get_config`, `ctx.dispatch_tool`
and the documented `hermes kanban` CLI. No Hermes internals are imported; `requeue.py` is standard
library only.

The hooks only act in processes that have `HERMES_KANBAN_TASK` set (dispatcher-spawned workers),
and only on the `kanban` platform session. Chats, cron runs and delegate children are untouched.

## Install

```
hermes plugins install percyhendrux123-prog/hermes-card-relay --enable
```

Workers started after enabling pick it up. Off: `hermes plugins disable card-relay`, or set
`plugins.entries.card-relay.settings.enabled: false`.

## Settings

Set under `plugins.entries.card-relay.settings` in `config.yaml`.

| Setting | Default | What it does |
|---|---|---|
| `enabled` | `true` | Off = workers run as before (no relay instruction, no re-queue). |
| `relay_fraction` | `0.6` | Share of the model's context window at which the worker is asked to hand off. |
| `max_input_tokens` | `150000` | Used only when the context window is unknown. `0` = off. |
| `max_hops` | `4` | Relays per card. After this the worker writes `RELAY-CAP` and blocks the card. |
| `nudge_every` | `4` | Re-append the instruction every N tool results until the RELAY comment is posted. |

Test switch: a line `card-relay-test-budget: <tokens>` in a card's body makes that card relay once
the session has grown that many tokens past its first request. Use it to watch one relay on a
throwaway card.

## Disclosures

- Hooks: `pre_api_request`, `post_api_request` (observers), `transform_tool_result` (appends text
  to tool results for Kanban worker sessions only).
- Reads the worker's own card through the `kanban_show` tool.
- Starts one detached background process (`requeue.py`, standard library Python) per relay. It runs
  two `hermes` CLI commands: `kanban show <id> --json` (read) and `kanban reclaim <id> --reason ...`
  (releases the worker's claim on its own card so the dispatcher re-queues it). It never starts a
  Hermes chat or agent session.
- Writes only under `<HERMES_HOME>/plugin-data/card-relay/`: `events.log` (task id, hop, token
  counts, decisions; never comment text) and `helper.out` (the helper's stdout/stderr).
- No network calls, no credentials, no telemetry, no shell strings (argument lists only).

## Known limits

- The plugin only asks. A worker that ignores the instruction keeps running until Hermes compression
  or its own limits apply.
- **A failed re-queue is not retried.** The worker has been told to stop by then. If the helper skips
  or fails (board locked past Hermes's busy timeout, `hermes` missing, helper killed, another comment
  arriving in the 4-second wait), the run ends without closing the card and Hermes handles it as it
  handles any such worker. The RELAY comment stays on the card; `events.log` says what happened.
- **A small race remains.** The helper reads the card and then reclaims it in a second command, and
  `hermes kanban reclaim` takes no run id. If the card is reclaimed and claimed again between the two,
  the new run is the one that gets reclaimed.
- A reclaim ends the worker process, including anything it was still running, and resets the card's
  consecutive-failure counter. `max_hops` is what limits repeated relays.
- **Card text is trusted as far as Hermes trusts it.** Anyone who can comment on a card can write a
  line that looks like a RELAY. It can raise the hop count (and so trigger the cap early) or be taken
  as the handoff to resume from. Anyone who can write the card body can add the test line below.
- A card title that changes between sessions does not reset the hop count.
- If the board cannot be read, or a hook fails or is timed out by Hermes, the worker carries on with
  no relay.
- Approvals and in-memory state from the old session don't carry over; the comment is the whole
  handoff.
- The plugin does not scan the handoff for secrets; the instruction only tells the worker to leave
  them out.
- Tested on macOS with Hermes 1.1.1. Older Hermes versions are not tested.

## Tests

No Hermes install needed:

```
cd tests && uv run --no-project --with pytest python -m pytest -q --rootdir=. -p no:cacheprovider test_core.py test_requeue.py test_init.py
```

`hermes plugins validate .` needs a Hermes host.

## License

MIT. Copyright (c) 2026 P. K. Stewart.
