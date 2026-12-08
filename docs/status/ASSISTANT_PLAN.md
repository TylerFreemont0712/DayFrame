# Plan: the Assistant's thinking and chat

Status: approved 2026-12-08 (D-101) and built from source in five waves the same day, unreleased. Each wave is covered by offscreen tests on Windows (see CURRENT_STATUS.md); it was checked against LLMLauncher's real server and model on 2026-12-08 (results in CURRENT_STATUS.md); Linux Mint is still to do. The owner asked for a full overhaul of how the Assistant page shows what the local AI is thinking and doing. This plan covers that and the rest of the chat experience around it. Owner decisions are collected at the end; the work is split into phases that can ship one at a time.

## Goals

1. At every moment, the page says truthfully what the local AI is doing: loading the model, reading the conversation, thinking, using a tool, or writing the answer. It also shows how far along it is and how fast it is going.
2. Every answer can be opened afterwards and read in full: every thought, every tool call with what it asked and what it got back, and what it cost in time and tokens.
3. Long thinking (thousands of tokens) streams smoothly and never makes DayFrame sluggish.
4. The owner can choose how hard the model thinks, and can cut thinking short.
5. Nothing leaves the computer (D-090, D-095), and the stored history stays within sensible limits.

## What exists today

- **Engine** (`integrations/assistant.py`): `Trace` collects steps of three kinds: `think` (reasoning text), `tool` (a one-line activity summary) and `note` (words said before using tools). `view()` gives the page a copy of the steps, the reply so far and the elapsed seconds; `record()` keeps the steps with the answer, each cut to 6,000 characters. `answer()` runs up to 8 model rounds with tools.
- **Stream reader** (`integrations/llm.py`, `_read_events`): keeps `reasoning_content`, `content` and tool calls, and drops everything else the server sends: timings, token usage, `finish_reason`, the model name and prompt progress.
- **Page** (`ui/window/assistant.py`, `ui/views/thinking.py`): a `ThinkingSection` shows each step as a plain, italic label. While live, it shows only the last 1,200 characters of the current thought; afterwards it shows up to 4,000 characters per step. Its title reads "Thinking… 12 s · 3 steps", then "Thought for 41 s · 3 steps". A timer pulls the trace every 250 ms. When an answer arrives, the whole page is rebuilt.
- **What is not shown at all**:
  - Whether the model is still loading.
  - How much of the conversation has been read.
  - Token counts and speed.
  - How close thinking came to its budget.
  - Context use.
  - A tool's arguments and results.
  - Why an answer stopped (budget, length limit, error).
- **Storage**: conversations are device-only rows in `assistant_chats`, the newest 50, each at most 2 MB of JSON (DATA_MODEL.md). Full thinking would quickly reach that limit, so it needs a home of its own (phase 0).
- **The server on the owner's PC**, from LLMLauncher's config and `llama-server --help`, build 12939:
  - Model: Qwen3.8-27B in router mode, one slot. The model unloads after 10 idle minutes.
  - Thinking: on, with a 4,096-token budget and a budget message injected when it runs out. Answers are capped at 8,192 tokens.
  - Context: about 16k tokens.
  - Endpoints: `--metrics` is on, and `/slots` and `/props` are available.
  - Supported options: thinking on, off or auto; a reasoning effort level; a reasoning budget; preserving reasoning in the history.

  Which of these can be changed per request has not been checked against the running server yet; phase 0 checks it.

## Phase 0: the data underneath (engine only)

Everything later depends on the engine knowing more, so this phase changes no screens.

**0.1 Capability check** (`llm.Client.capabilities()`). Run once per server build and model, and again when either changes; cache the result on the device. It:
- reads `/props?model=…`: context size, model name, chat template, build;
- reads `/slots` when allowed: slot context and tokens in use;
- sends three tiny streamed requests to learn which extras come back and which per-request controls take effect:
  - timings and usage (`stream_options.include_usage`, `timings_per_token`);
  - prompt progress (`return_progress`);
  - thinking switched off (`chat_template_kwargs.enable_thinking`), a per-request reasoning budget and a reasoning effort.

Later phases offer only what this check confirmed, and Settings shows its result.

**0.2 Typed stream events.** `_read_events` reports each event to an `on_event(kind, data)` callback; the existing `on_delta` keeps working. Events:
- `reasoning` and `content` text;
- `tool_call` name and arguments, as they stream;
- `progress` (prompt tokens processed of total);
- `timings`: prompt and predicted token counts and milliseconds;
- `usage`: prompt, completion, cached and reasoning tokens;
- `finish` with the reason: stop, length or tool_calls;
- `model`.

Unknown fields are ignored, so older servers and other OpenAI-compatible servers keep working.

**0.3 A structured run record.** `Trace` becomes a record of one answer (a *run*):
- **Run**: id, start and end (wall clock for display, monotonic for durations). Outcome: answered, stopped, failed, length limit, or round limit. Model, server build, the thinking settings used, the context size, and an estimate of the system prompt and history sizes.
- **Rounds** (one per model call): when it was sent and when the first byte, first thought and first answer token came. Prompt tokens and how many were cached, prompt time, thinking tokens, answer tokens, tokens per second, the finish reason, and whether the thinking budget ran out. A budget hit is recognised by the budget message appearing in the reasoning text.
- **Steps** within a round:
  - thought: text, start, end, tokens;
  - tool call: name, arguments, start, end, result (full and a preview), result size, error, and the proposals it created;
  - note: words said before using tools;
  - answer text.
- **Live phase**: one of connecting, waiting for the model to load, reading the conversation (with a percentage), thinking, using a tool (which one), writing the answer, or finishing.

The worker writes under the existing lock. `view()` returns what changed since a given version (appended text and new steps) instead of copying everything. `record()` returns the full run.

**0.4 Where runs are kept.** A new device-only table `assistant_runs` (account, chat, run id, created, data) holds full run records, so thinking is no longer cut to 6,000 characters. The chat JSON keeps only a short summary and the run id; older chats keep their stored steps and still open. It follows the same rules as `assistant_chats`: never synced, removed by Clear workspace and when its conversation is deleted, and kept to a per-run limit (proposed 1 MB) with a clear "cut here" note. The schema moves to 14, with a device-only table so the hub needs no update. Thinking is never sent back to the model unless the owner opts in (decision 6).

**0.5 Tests.**
- FakeModel learns to send timings, usage, prompt progress, a finish reason and the budget message, to drop the connection halfway, and to stream tool-call arguments in pieces.
- Unit tests cover the event parser, the run record, the capability check (each feature present or absent), the migration, and reading old stored steps.

## Phase 1: a live status line that tells the truth

The top of the live section becomes a status line with the phase, a timer and numbers. For example:

| Phase | Example |
|---|---|
| Loading | Loading Qwen3.8-27B… 12 s (the first answer after the model was unloaded) |
| Reading | Reading the conversation · 6,240 tokens · 63% |
| Thinking | Thinking · 1,024 of 4,096 tokens · 18 tok/s · 54 s |
| Tool | Looking up the timesheet… 0.2 s |
| Answer | Writing the answer · 220 tokens · 21 tok/s |

- **Thinking budget meter**: a thin bar showing thinking tokens against the budget. It turns amber near the end. When the budget ran out, the step is marked "Cut at the thinking budget".
- **Context meter**: the conversation's size against the model's context (about 16k). It warns before older messages have to be left out, and lists what was left out.
- **Model loading** is detected, not guessed. The router's `/models` list gives each model's status (phase 0 confirms the value it uses while loading), and a long wait before the first byte while the model is unloaded means a load. Detection replaces today's fixed hint.
- **Controls**:
  - Stop (exists), with Esc as a new shortcut for it.
  - **Answer now** ends the thinking and asks for the answer from what was thought so far. It uses a per-request zero budget if phase 0 found one; otherwise it stops and asks again with thinking off and the partial thinking as context. It is labelled accordingly, and the choice is decision 4.

## Phase 2: the thinking timeline

The ladder of labels becomes a timeline that shows the same thing live and afterwards.

- **Rows**: each step is a row with an icon, a title, a meta line (duration · tokens) and a body that opens and closes. Thoughts, tool calls, notes and the answer each have their own icon and colour from the theme.
- **Titles for thoughts**: a headline taken from the thought itself: its first bold phrase or heading, otherwise its first sentence, cut at about 80 characters. Live, the title follows the newest finished paragraph. No extra model calls are made (decision 7 covers optional summaries).
- **Thought bodies**:
  - The full text is rendered as Markdown in a read-only text view, with code in monospace and the Japanese font fallback the Timesheet uses.
  - Paragraphs are visibly separated, and very long thoughts open at the first and last paragraphs with "Show all" between them.
- **Tool-call bodies**:
  - The tool's plain-language summary.
  - The arguments and the result as formatted JSON, folded, with the result's size and "Show full" for long results.
  - How long the call took, and the error in the warning colour if there was one.
  - Links to the proposal cards it created (clicking scrolls to the card), and Copy.
- **Rounds**: when the model calls tools and thinks again, a thin divider marks the round ("Round 2"), so it is clear which thought led to which tool.
- **Following live text**: the live view follows the newest text with smooth scrolling. If the owner scrolls up to read, it stops following and shows a "Jump to latest" chip.
- **Folded summary**: "Thought for 41 s · 3 thoughts · 2 tools · 1,820 thinking tokens · 14 tok/s". It opens with a click, and the open or closed choice is remembered per answer (as today).
- **Answer footer**: a muted line under each answer reads "Qwen3.8-27B · 41 s · first word after 6 s · 310 tokens". Hovering shows the full numbers per round.
- **Stopped or failed answers**: the timeline shows how far the answer got, marks where it ended ("Stopped while thinking", "Lost the connection during round 2") and offers Retry.
- **Keyboard and screen readers**:
  - Every row can be focused and is named for screen readers ("Thought: checking which tickets are due, 12 seconds").
  - Enter or Space opens a row; Ctrl+Shift+T opens or closes all thinking on the page.

## Phase 3: speed with long thinking

- **Worker**: the worker keeps adding text as it arrives; the page asks every 100–250 ms for what changed since its last version and appends only that. Today the whole text is copied and set again on every tick.
- **Live text widget**: the live thought body is an append-only text view, with no `setText` of a growing string.
- **Transcript**:
  - A finished answer appends its widgets instead of rebuilding the whole page.
  - Folded steps build their bodies only when opened.
  - Very long conversations show the latest messages first and load older ones when scrolled to.
- **Stress test**: 30,000 tokens of thinking, 8 tool rounds and a 200-message conversation. Each page update must take well under a frame, and the widget count must not grow while text streams.

## Phase 4: choosing how hard it thinks

- **Thinking levels**: Off, Quick, Normal and Deep. These map to thinking switched off, a budget of about 512 tokens, the server's budget (4,096), and no budget or the highest effort. Only levels the capability check confirmed are offered; if none can be set per request, the control is replaced by a note pointing to LLMLauncher's settings.
- **Where they are set**: a default in Settings > Integrations > Local AI, and a level per conversation in the Assistant header. A one-off level for the next message sits next to Send.
- **Think harder**: on an answer, asks the same question again at a higher level. Both answers are kept, with "1 / 2" arrows to switch between them; proposals stay with the answer that made them.
- **Regenerate, and edit and resend**: Regenerate asks again at the same level. Editing your last message and resending replaces the answers after it, with Undo.
- **Display options**: thinking open while live and folded afterwards (today's behaviour), always open, or always folded.

## Phase 5: reading, finding and reusing

- **Copy**: copy an answer, one step, all thinking, or a tool call's data. "Copy with thinking" gives Markdown with the thoughts as quoted blocks.
- **Export**: save a conversation to a Markdown file, with or without thinking and tool calls.
- **Find** (Ctrl+F): search the conversation, including inside folded thinking, with highlighting and next/previous.
- **Conversation list**: search titles, rename, pin, group by date, and delete with Undo.
- **Inspector** (opt-in, decision 5): for the last few answers, shows exactly what was sent:
  - the system message;
  - the history after trimming;
  - the size of the tool list;
  - the raw server responses.

  It also shows a breakdown of where the context went (system, tools, history, notes). It is for understanding why the model did something, and it stays on the device like the rest.

## Phase 6: when things go wrong

- **Connection lost mid-answer**: keep the thinking and text received so far and mark the answer "Interrupted"; Retry asks again.
- **Hit the length limit** (`finish_reason: length`): say that the answer reached the 8,192-token limit and offer Continue.
- **Thinking budget ran out**: mark the thought "Cut at the thinking budget" so a short or odd answer is explained.
- **Inline `<think>` tags** from servers without a reasoning parser keep working (they do today), including a tag that is never closed.
- **Broken tool-call arguments**: show the raw text in the tool row. The model is already told about the error; also count repeated failures and stop with a clear message after three.
- **Round limit** (8 rounds): show it in the timeline ("Stopped using tools after 8 rounds and answered from what it found").
- **The model changes during a conversation**: a note appears in the transcript.
- **DayFrame closes during an answer**: the request is aborted (as today) and the partial run is saved, marked "Closed".
- **Storage near its limits**: the conversation list shows each conversation's size. Settings gets "Remove thinking older than…" to free space without deleting the conversations.

## Phase 7: finishing touches

- Answers render tables, lists and code properly. Ticket keys and dates in answers become links that open the ticket or the calendar day.
- The answer streams in with a cursor while it is written, then turns into the normal answer card.
- When an answer that took longer than about 30 seconds finishes while DayFrame is minimised or on another page, the notification bell and tray toast say so (the reminder notifications already provide this).
- Colours, spacing and icons follow DESIGN_SYSTEM.md in every theme, and screenshots in docs/screenshots/current are updated when the page changes.

## Privacy and storage

- Everything stays on this computer: thinking, tool data and run records are device-only, like conversations today. Thinking can quote work data, so it gets the same care: no sync, no examples, removed by Clear workspace.
- New Settings options:
  - "Keep full thinking with conversations": on by default, or off to keep only the folded summary.
  - A retention period for thinking (proposed: none by default).

## Delivery

| Wave | Phases | Size | What the owner sees |
|---|---|---|---|
| 1 | 0, 1 | Medium | A truthful live status line: loading, reading, thinking with token counts, budget and speed |
| 2 | 2, 3 | Large | The full timeline: titled thoughts, tool calls with data, rounds, per-answer stats, smooth with long thinking |
| 3 | 6 | Medium | Clear handling of every way an answer can end badly, with Retry and Continue |
| 4 | 4 | Medium | Thinking levels, Think harder, Regenerate, Edit and resend |
| 5 | 5, 7 | Medium | Copy, export, find, conversation list, Inspector, polish |

Each wave updates SPEC.md (section 14b), DATA_MODEL.md (wave 1), CODE_MAP.md, CURRENT_STATUS.md and the changelog. Each needs offscreen UI tests and a check against the real server on the owner's PC, and CURRENT_STATUS records the capability check's result.

## Decisions needed from the owner

1. **Keeping thinking**: keep the full thinking of every answer (up to about 1 MB per answer, device-only), or only a shortened copy?
2. **Default display**: open while live and folded afterwards (today), always open, or always folded?
3. **Thinking levels**: are Off / Quick / Normal / Deep the right steps, and which is the default?
4. **Answer now**: acceptable if, on this server, it has to restart the request with thinking off (it loses a few seconds)?
5. **Inspector**: show the raw requests and responses (opt-in, device-only), or leave them out?
6. **Thinking in the history**: never send earlier thinking back to the model (recommended for Qwen), or use the server's "preserve reasoning" option?
7. **Thought titles**: headlines taken from the text only (no extra cost), or also an optional short summary written by the model after the answer (costs GPU time)?

## Risks

- **Per-request controls**: they vary by llama.cpp build. The capability check keeps the page honest, but some controls may only be available through LLMLauncher's settings.
- **Model behaviour**: Qwen's thinking style can change with the model. Titles taken from the text can be clumsy, so they must degrade to the first sentence.
- **Rendering**: Markdown in Qt widgets can be slow for very long texts. Phase 3's append-only views and lazy bodies address it, and the stress test guards it.
- **Storage**: more stored detail means more disk use. The per-run limit, retention and the size display keep it visible and bounded.
