---
name: presentations
description: Plan and write presentations, slide decks, talks and pitches - a storyline, one message per slide, speaker notes - as Marp Markdown slides that open in VS Code or export to PowerPoint, PDF or HTML. Use when the owner asks for a presentation, slides, a deck, a talk, a pitch or a briefing for a meeting (プレゼン, スライド, 発表資料).
license: Part of DayFrame
---

# Making presentations

A good deck is a short argument: each slide makes one point, and the titles alone tell the
story. Work in this order and do not skip the plan.

## 1. Understand the brief

Find out, from the request, the ticket, its files and notes (`get_ticket`, `read_file`,
`search_notes`), or by asking in one short question if it is truly unclear:

- Audience: who, what they know already, what they care about.
- Goal: what the audience should think or do afterwards. Write it as one sentence.
- Setting: length in minutes (about one slide a minute; 10 minutes means 8 to 12 slides),
  live talk or read alone, language (Japanese or English).
- Material: facts, numbers, dates and decisions it must carry. Use only what the sources say;
  never invent figures. Mark anything missing as `[to confirm]`.

## 2. Plan the storyline

Write the outline before any slide:

1. Title slide: the topic and the one-sentence goal as a subtitle.
2. The situation and why it matters now.
3. Three to five main points, each one slide or a short run of slides.
4. What it means: the decision, the request or the next steps, with owners and dates.
5. Close: one line to remember, and questions.

Use one of these shapes when it fits: situation, complication, resolution (for a proposal);
before, now, next (for a status update); problem, options, recommendation (for a decision).

## 3. Write the slides

- Title each slide with its point as a short sentence ("Glossary first saves two weeks"),
  not a topic ("Glossary").
- At most five bullets of a few words each, or one short paragraph, or one picture or
  number. If a slide needs more, it is two slides.
- One big number beats a table; a short comparison of two or three things beats a list.
- Put what the speaker says in speaker notes, not on the slide.
- Keep wording, tense and date format (YYYY-MM-DD) the same throughout.
- Pictures: screenshots you took with `take_screenshot` or images from the ticket can go on a
  slide in the saved note (`pictures` of `write_note`); name what the picture shows.

## 4. Deliver it

Write the deck as Marp Markdown (see `references/marp.md` for the syntax), then:

- Save it as a note with `write_note`: type `reference`, a title such as
  "Deck - Q1 delivery plan", folder `Presentations`, and tags for the project. If the deck is
  for a ticket, also add a line to the ticket's note linking the deck with `[[Deck title]]`.
- In a Coding conversation the deck can also be written to a file, such as `deck.md`, with
  `write_file`, and exported with a command the owner runs:
  `npx @marp-team/marp-cli@latest deck.md --pptx` (or `--pdf`, `--html`). This needs Node.js;
  say so, and offer the note alone when the owner does not use Node.js.
- Marp's PowerPoint files are for showing, not for editing slide by slide in PowerPoint; to
  change the deck, change the Markdown and export again.

End with the outline in a few lines and where the deck was saved.

## Check before saving

- Do the titles alone tell the story?
- Is every number and date from a source, and every gap marked `[to confirm]`?
- Is any slide crowded? Split it.
- Is the last slide the ask or the next steps, with owners and dates?
