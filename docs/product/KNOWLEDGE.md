# Knowledge

How DayFrame's own notes work: what writes them, how they are organized, how they are edited, and how the local AI and Claude use them. The owner's decisions behind it are D-120 to D-127 in [DECISIONS.md](DECISIONS.md); the storage details are in [DATA_MODEL.md](../engineering/DATA_MODEL.md).

## Purpose

Knowledge is a "Brain": one place where everything DayFrame knows about the owner's work can be read as notes, by the owner and by AI. Most notes write themselves from tickets, the calendar and time tracking; the owner adds what only a person knows (decisions, how-tos, context, people). The local AI and Claude read the same notes to answer with the facts rather than guesses.

## Notes and where they come from

Every note has a type. Some exist on their own because the records behind them exist; others are written by the owner or proposed by an AI.

| Type | Exists when | Written by DayFrame | Kept from the owner |
|---|---|---|---|
| Ticket | Every ticket, from creation | Facts block and timeline | Your notes, the summary |
| Meeting | Every Meeting event (Outlook imports included) | Time, place, ticket, related meetings | Attendees, agenda, notes, decisions, action items |
| Daily | Every working day, and every day with activity | Plan, work done, tickets, meetings, notes of the day | Your lines for the day |
| Weekly | Every week with a daily note (Sunday-first) | The week's days, hours, finished tickets, What I did summary | Your review |
| Monthly | Every month with a daily note | The month's weeks, hours, finished tickets, decisions | Your review |
| Project | Every project | Open tickets by stage, finished, upcoming deadlines, meetings, notes | Goals and context |
| Person or client | Each translation client, each name in a meeting's attendees, and each one the owner adds | Tickets, jobs, meetings and notes that mention them | Contact details, preferences, history |
| Reference | The owner (or an accepted AI proposal) writes it | — | How-tos, procedures, glossaries |
| Note | The owner (or an accepted AI proposal) writes it | — | Anything else |

Notes that exist on their own are drawn from the records each time they are shown, so they are always up to date and two devices never make two copies of the same note. The owner's text, an AI summary, tags, the private switch and pins are stored, under a fixed id for the subject (`ticket:<id>`, `event:<id>`, `day:2026-12-11`, `week:2026-12-06`, `month:2026-12`, `project:<id>`, `person:<name>`). Reference and free notes are stored records with their own id.

### Ticket notes

A ticket note shows:

- **Facts:** key, project, kind and its details, stage, priority, due date, estimate and time tracked, labels, PJCD and 業務CD, parent, child tickets, blockers, related tickets, references, the description and the checklist.
- **Summary:** when a ticket is finished, the local AI can draft a short summary of what was done and learned; it is a proposal the owner applies.
- **Timeline:** dated entries that only grow: created; stage, priority, due date, title and project changes; comments (first line); sessions with their minutes and notes; work blocks; files added; completion. Changes to stage, priority, due date, title and project are recorded from schema 19 on; earlier ones are not known.
- **Your notes:** the owner's own text. DayFrame never changes it.

Deleting a ticket keeps its note, marked as belonging to a deleted ticket; restoring the ticket reconnects it. Delete permanently asks whether to remove the note too.

### Daily notes

A day's note exists from the morning and stays live: the plan (events, work blocks, tickets due that day and overdue), the work done (clock in and out, sessions grouped by ticket with their notes and totals, General work), tickets created, finished and moved between stages, the day's meetings with links to their notes, and notes written or changed that day. The owner's lines for the day are below. Every day from the first recorded activity up to today has a note when it is a working day or has activity; days ahead have one when something is planned in the next two weeks.

Weekly notes list each day with its hours and links, the tickets finished, the hours per project and the week's What I did summary; monthly notes list the weeks, the hours, the tickets finished and the decisions written in meeting notes.

### Meeting notes

Every Meeting event has a note. When the meeting is a ticket (D-110), the meeting note is that ticket's note with the meeting layout. The owner's part starts from a template: Attendees, Agenda, Notes, Decisions and Action items. Each name on the Attendees line gets a person page. An action item can become a ticket.

### People and clients

Person and client pages come from translation clients (the Client field of Translation tickets) and the Attendees line of meeting notes, and the owner can add more. A page lists the tickets, translation jobs, meetings and notes that name the person, with the owner's own text (contact details, preferences). Two pages can be merged into one with Merge into…; the merged name is kept as an alias so the same name never makes a new page, and Other names… edits a page's aliases.

## Organization

The side pane of the Knowledge page has a search field and four views:

- **By date:** Year › Month › Day. A day opens its daily note and lists the notes of that day: meetings, and the tickets and notes created that day. A week and a month open their notes.
- **By project:** each project opens its overview and lists its ticket notes (open first) and the notes filed under it.
- **Types:** Meetings, People and clients, Reference (by the owner's folders), Notes (by folder) and Inbox.
- **Tags:** every tag with its count; a tag lists its notes.

No note has to live in one place: a ticket note is under its project and under the day it was created. Owner folders hold reference and free notes. Tags are written as #tags in the text or chosen on the note, and share colors with ticket labels of the same name.

The Knowledge page opens on today's note.

## Editing

The owner's part of a note is a live Markdown editor: headings, bold, italic, code, lists, checkboxes, links and tags are styled as they are typed, and the text is stored as Markdown. Typing `[[` offers note titles to link. Ctrl+click follows a link. Text saves itself a moment after typing stops and when the note is left; Ctrl+Z inside the editor undoes typing.

Links that work in every note:

- `[[Note title]]` links a note; every note lists the notes that link to it.
- Ticket keys (`WRK-1A2B3C`) open their tickets, dates (`2026-12-11`) open daily notes, and the names of people, clients and projects open their pages.
- `#tags` group notes.

A ticket's page shows its note: the owner's section edited in place and Open in Knowledge. The inspector shows the first lines.

## Private notes

A note can be marked Private, and every note with a private tag (`#private` by default; Settings › Integrations › Knowledge lists them) is private too. Claude never sees private notes. The local AI does, since it runs on this computer. Text that looks like a password, token or key is never sent to Claude.

## The local AI

With Let the local AI read notes on (the default), the assistant searches notes (short snippets), reads a note a section or a piece at a time, lists notes by type, date, project or tag, and proposes new notes or additions to the owner's part of any note, a ticket's or a day's included. Proposals are applied with Apply and undone with Ctrl+Z, like every other proposal. On a finished ticket, Draft summary asks it for the ticket's summary.

## Claude through MCP

`python -m dayframe.notes_mcp` runs a Model Context Protocol server over standard input and output for Claude Code, Claude Desktop and other MCP clients. It opens DayFrame's database read-only (it never migrates it; a database from another DayFrame version is refused with a note to update) and offers:

- `search_notes`, `read_note`, `list_notes`: the Brain, without private notes.
- `overview`, `find_tickets`, `get_ticket`, `calendar`, `time_report`: today's state, tickets, the calendar and time, read-only.

It takes `--data-dir` (the profile folder; the usual one by default) and `--account` when a profile has several accounts, otherwise it uses the account the profile remembers. Settings › Integrations › Knowledge shows the command and copies a setup for Claude Code or Claude Desktop.

It can also propose notes and ticket changes with write_note, create_ticket and update_ticket. It never writes the database: proposals are left in the profile's `review-inbox` folder, and DayFrame moves them into its Review queue (Knowledge › Review, with the count in the rail button's tooltip) until the owner applies or skips them. A note Claude writes starts in the Inbox.

## The Inbox, Review, templates and files

Quick note to the Inbox drops a note there to file later. The Inbox suggests a project, folder or tag for each note from what it mentions and which tags it shares with filed notes, and says why; Filed takes it out. The Review queue holds what Claude proposes and the summaries the local AI drafts when a ticket is finished (only while it is in use: the Assistant has found its model loaded this session). Templates are notes in the Templates folder, filled in with {{date}}, {{time}}, {{weekday}}, {{week}}, {{month}} and {{title}}; ones named Meeting or Person replace DayFrame's. Notes hold files, and a pasted picture is kept as one. History… shows a note's kept versions and restores one.

## Importing the Obsidian vault

Knowledge › Import a Markdown folder… reads a folder of Markdown notes once: each note becomes a free note in the same folder path, with its title, tags (front matter and inline), creation time and text. Notes DayFrame wrote into its own Tickets folder are added to their ticket's notes instead. Dot folders and anything named like a password, secret or credential are skipped, as before. The import is one change with Undo. Vault support is removed after this update.

## Phases

| Phase | Contents |
|---|---|
| 1 | Database notes and change log, notes that exist on their own (ticket, meeting, daily, weekly, monthly, project, person), the Knowledge page with its views and the live editor, notes on the ticket page, private notes, the import, the local AI's notes tools and the MCP server on the database |
| 2 | Inbox with filing suggestions, the owner's templates, images and files in notes, version history, the Review queue for Claude's proposals and the summaries drafted when a ticket is finished |
| 3 | Graph view, merging people and clients |

All three phases are in. The graph shows the notes linked with the open one (one or two steps away) or every note the owner linked, colored by type; a click opens a note.

Semantic search with a local embedding model is an idea for later ([IDEAS.md](../status/IDEAS.md)).
