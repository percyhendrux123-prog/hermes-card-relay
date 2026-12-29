# card-relay

A Hermes plugin for Kanban workers. When a worker session gets close to its context limit, it
finishes the step it is on, writes its handoff as one comment on the card, and parks the card as
blocked. Unblock it and a fresh session picks up from that comment. Nobody has to notice the long
session or write the handoff by hand. It does not re-queue the card by itself; see Known limits.

## What it does

- Watches the worker's input tokens against the model's context window.
- Past a set share of the window (default 60%; Hermes compression runs at 85%), it appends an
  instruction to the next tool result: finish the current step, then post one comment whose first
  line is `<CODE>hd<N> · RELAY`, followed by `Done:`, `Open:`, `Next step:` and `Files+SHAs:`.
- When that comment posts, the worker is asked to call `kanban_block` with `kind=needs_input`. The
  run ends there and the card waits for `hermes kanban unblock <id>`. The card's comment thread is
  the record; no handoff file is written.
- The next session on the card gets a one-line pointer to the latest RELAY comment: start at its
  Next step, keep its Open items, don't redo its Done items.
- After `max_hops` relays (default 4) the worker is asked to write `RELAY-CAP` and block the card for
  a human to split it or allow more hops.
- A handoff with the wrong hop number is sent back; the worker is told the exact first line.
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
3. The card (title, body, comments) is read with the `kanban_show` tool through
   `ctx.dispatch_tool`.
4. When the worker's `kanban_comment` with the RELAY first line succeeds, the plugin appends the last
   step to that result: call `kanban_block`. Hermes checks the worker's own run id in the same write
   that blocks the card, so a worker whose card was taken over can't park the new run. The reminder
   repeats every `nudge_every` tool results until the block succeeds.

It uses only public plugin surfaces: `ctx.register_hook`, `ctx.get_config`, `ctx.dispatch_tool`.
No Hermes internals are imported; standard library only.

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
| `enabled` | `true` | Off = workers run as before (no relay instruction). |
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
- Starts no process and never changes the board. The worker itself comments on and blocks its card.
- Writes only `<HERMES_HOME>/plugin-data/card-relay/events.log` (task id, hop, token counts,
  decisions; never comment text).
- No network calls, no credentials, no telemetry.

## Known limits

- The plugin only asks. A worker that ignores the instruction keeps running until Hermes compression
  or its own limits apply.
- **A person or a script has to unblock the card.** `hermes kanban reclaim` takes no run id, so a
  plugin can't tell the board "only if this is still my run" and could stop another worker's run.
  Until Hermes has a reclaim that checks the run id in the same step, this plugin doesn't reclaim.
- Unblocking and blocking a card several times for the same reason can make Hermes move it to triage.
- If the worker posts the handoff and then stops without blocking, Hermes handles the run as it
  handles any worker that ends without closing its card. The RELAY comment stays on the card.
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
cd tests && uv run --no-project --with pytest python -m pytest -q --rootdir=. -p no:cacheprovider test_core.py test_init.py
```

`hermes plugins validate .` needs a Hermes host.

## License

MIT. Copyright (c) 2026 P. K. Stewart.
