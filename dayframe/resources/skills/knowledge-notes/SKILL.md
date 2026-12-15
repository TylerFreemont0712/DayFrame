---
name: knowledge-notes
description: Write clear, well-organized notes in DayFrame's Knowledge - meeting notes, project notes, decisions, how-tos, research and summaries - using the Markdown DayFrame shows (headings, checklists, [[links]], #tags, ticket keys, dates, an Attendees line and pictures). Use when writing, filing, adding to or tidying up a note (メモ, ノート, 議事録, 記録).
license: Part of DayFrame
---

# Writing notes in Knowledge

## First look, then write

1. Find where the note belongs before writing a new one. `search_notes` and `read_note` show
   whether a note on the subject exists; adding to it is usually better than a second note.
2. Add to an existing note with `write_note` and `append_to`: a ticket key (WRK-1A2B3C), a date
   (2026-12-11 is that day's note), a project's or person's name, or a note's title. Give a
   `heading` for the part you add.
3. Make a new note only for something that stands on its own: a decision, a how-to, research,
   a reference. Give it a short, specific title ("Ordering at Acme", not "Notes"), a `folder`
   such as `Work/How-tos` when one fits, and two or three `tags`.
4. Never write passwords, keys or other secrets into a note.

## Shape of a good note

- Start with the point: one or two sentences that say what the note is about or what was
  decided. Someone reading only that should get the gist.
- Then sections under `##` headings, in the order a reader needs them. Keep paragraphs short.
- Use lists for things that are lists (steps, options, people) and plain sentences for
  reasoning. Do not turn every sentence into a bullet.
- Put open work in checklists: `- [ ] Send the forms to Acme by 2026-12-15`. Each item starts
  with a verb, names who does it when that is not the owner, and has a date when there is one.
- Write dates as YYYY-MM-DD: DayFrame links them to that day's note.
- Write ticket keys as they are (WRK-1A2B3C): they become links to the ticket.
- Link related notes with `[[Note title]]`, or `[[Note title|shown text]]`. Link to notes that
  exist; check the title with `search_notes` if unsure.
- Tag with `#tags` in the text or in `tags`; nested tags such as `#clients/acme` group well.
  Reuse tags the owner already has (`list_notes` without filters shows the most used ones).
- Quote someone's exact words with `>`. Put commands, file paths and code in backticks, or in
  a fenced block for several lines.
- Pictures (screenshots or images you looked at) go in with the `pictures` argument of
  `write_note`; DayFrame adds the picture lines itself. Say in the text what the picture shows.

## Markdown DayFrame shows

Headings `#` to `######`, **bold**, *italic*, `code`, ~~struck~~, bulleted and numbered
lists, `- [ ]` and `- [x]` checklists, `>` quotes, fenced code blocks, `[text](https://...)`
links and plain web addresses, `[[links]]`, `#tags`, ticket keys and dates.

Not shown as anything special, so avoid them: callouts (`> [!note]`), `==highlights==`,
embeds (`![[...]]`), `%%comments%%`, footnotes, math and diagrams. Tables stay plain text
with pipes; prefer a list unless the comparison really is a grid.

## Note types

Meeting notes (a meeting's own note, or a note of type meeting):

```markdown
Attendees: Aiko Tanaka, Ben Ross

## Agenda
- Q1 delivery dates

## Notes
- Acme needs the manual by 2026-01-20; the glossary comes first.

## Decisions
- Ship the glossary separately.

## Action items
- [ ] Send the glossary draft to Ben (2026-12-18)
```

The `Attendees:` line matters: DayFrame links each name to that person's page. Separate
names with commas. Record decisions as decisions, not as discussion.

Project notes: what the project is for, its current state and next steps, then decisions
with their dates, then useful links and tickets. Add to the project's own note
(`append_to` the project's name) rather than making a new one.

Decision records: the decision in the first line, then *Context* (why it came up),
*Options* (what was weighed), *Decision* (what and who decided, with the date) and
*Consequences* (what changes now).

How-tos: the goal in one line, what is needed first, then numbered steps that each do one
thing, then what success looks like and common problems.

Research notes: the question, the answer in short, then the findings with their sources
(web addresses or notes), and what is still unknown. Keep facts from sources apart from your
own conclusions.

Summaries (a ticket's summary, a week): what was done, what was decided, what is left, in a
few sentences; no headings.

## Before saving

Read the note back in your head as the owner will: is the point first, does every checklist
item say who and when, are links and tags ones that exist? Then say in one line what you
wrote and where.
