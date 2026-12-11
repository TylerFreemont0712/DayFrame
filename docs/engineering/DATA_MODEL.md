# Persistent Data Model

Status: complete-product logical model. The current normalized foundation schema is implemented in dayframe/data/schema.sql and dayframe/data/store.py, migration version 9. Entity families listed here include future features; [CURRENT_STATUS.md](../status/CURRENT_STATUS.md) identifies what is delivered. The hub stores validated canonical entity revisions separately from client projections.

## Global conventions

Use stable globally unique IDs suitable for offline creation. Human ticket keys are display identifiers, not primary keys. Prefer a device-safe project key scheme until a hub can allocate canonical numbers; never derive identity from a mutable title.

Every synchronized entity carries workspace ID, creation/update metadata, revision information, originating device, and recoverable deletion metadata. Network ordering uses authoritative revisions/change sequences rather than trusting wall-clock timestamps.

Store instants in UTC with timezone context where relevant; date-only fields remain calendar dates. Durations use integer units. Money/billing is outside current scope.

## Entity families

| Entity | Important fields / relationships |
|---|---|
| Account | Stable ID, login identifier, display name, auth version, disabled state |
| Credential verifier | Password algorithm, salt, parameters, verifier; held only at intended authentication boundary |
| Device | ID, account, display name, registered/revoked times, last seen, credential/key reference |
| Workspace | ID, kind personal/team, owner, name |
| Membership | Account, workspace, role, active state; owner only initially if appropriate |
| Project | Workspace, name, key, description, archive state, defaults |
| Workflow status | Project/default workflow, stable internal code, display label, ordering |
| Ticket | Project, parent ticket, title/body, status, priority, component, milestone, due date, estimate, ordering |
| Label / TicketLabel | Scoped label definitions and many-to-many membership |
| ChecklistItem | Ticket, body, complete flag, ordering |
| TicketDependency | Prerequisite ticket, dependent ticket, relationship metadata |
| TicketRelation | Non-blocking related link |
| Goal / Milestone | Project, title, dates, hierarchy/relationships |
| MapSection | Project, name, rule expression, rule priority, display metadata |
| MapPlacement | Ticket, primary section, position, manual/automatic flag, layout revision |
| MapReference | Ticket, target section, display position; no copied ticket workflow |
| Event | Workspace, title, start/end or date, timezone, major flag, reminder preference |
| Recurrence / Exception | Rule, applicable timezone, occurrence overrides/completions |
| WorkBlock | Ticket, start/end, timezone, planning state; independent of due date |
| PriorityPin | Account/day or persistent focus policy, ticket, rank |
| CountdownPin | Account, major event/occurrence, rank |
| TimeEntry | Account, device, ticket optional, start/end, manual/session origin, correction metadata |
| TimerSession / Segment | Active/pause state, association, persisted segment timestamps |
| Note | Workspace, optional project/ticket link, title, Markdown body |
| Attachment | Workspace/object association, content hash, size, media type, managed file reference |
| RepoConnection | Project, provider/repo identity, credential reference; checkout paths device-local (implemented as `repo`) |
| Changeset | Repository, ticket, branch, base commit, stored diff (implemented as `changeset`) |
| RepoSnapshot | Branch, commit, release/check summary, observation time, remote/local source |
| Preference | Scope account/workspace/device, key, typed value |
| Activity | Actor/device, affected object, action, redacted field changes |
| OutboxOperation | Unique operation ID, entity, base revision, changed fields, pending/ack state |
| ChangeLog | Authoritative sequence, accepted operation, entity revision, tombstone/data reference |
| Conflict | Entity/field, base/local/remote versions, resolution state |
| SyncCursor | Device/workspace, last committed pull sequence |
| SchemaMigration | Applied version, timestamp, application compatibility |
| BackupManifest | Schema/app version, account/workspace IDs, attachments/checksums, creation time |

## Integrity and ownership

Enforce foreign keys and workspace consistency in the data layer. A ticket cannot refer to an unauthorized project's private data. Parent-ticket and dependency cycles are rejected. Map primary placement is unique per ticket/project; references have explicit separate identity.

Time entries require nonnegative durations and valid time intervals. Manual corrections preserve history. Handle deleted/archived ticket display without orphaning time totals.

Use join tables for sets and normalized relations. Do not make comma-separated label strings the authoritative model. JSON is suitable for validated optional settings/rule expressions, not a substitute for all relationships.

## Transactions

Ticket creation + default map placement/Unsorted + activity + outbox is one transaction. Status move + ordering + activity + outbox is one transaction. Section drag + field classification + placement + undo record is one transaction. Applying a sync batch and advancing its cursor is one transaction.

## Migrations

Version migrations sequentially, verify preconditions, back up before irreversible schema changes, and fail without partially updated state. Define compatible client/server protocol and schema ranges. A newer schema should produce an actionable message rather than silently opening with old code.

## Backup and restore

Use a supported database snapshot/backup facility, not a casual copy of a live database and missing WAL files. SQLite's [Backup API](https://www.sqlite.org/backup.html) is the reference for consistent snapshots.

Bundle a manifest and attachment inventory. A restore is a deliberate operation with a pre-restore backup, integrity checks, explicit account/device handling, and a sync-reconciliation policy. Restore must not casually replay stale data as new writes or erase newer hub data.

## Retention

Deletion uses tombstones for synchronization and recovery. Garbage collection waits for an explicit retention policy and safe device/cursor conditions. Removing a long-offline device from the supported sync set requires user action before pruning history it may need.


## Implemented work blocks in schema2

work_blocks stores account_id, id, ticket_id, date, start_time and end_time. Ticket ownership is validated locally and at the hub; blocks synchronize independently and cannot rewrite deadlines. Existing v1 databases migrate transactionally. The device-local .local-session.json is outside SQLite and backups; it contains account/device IDs only.


## Implemented 0.4 fields

Events add end_date, description, location, color, recurrence and archived. Empty end_date means start date; all-day end dates are inclusive. Recurrence currently accepts empty/yearly.
Tickets add parent_id; sections add parent_id and JSON predecessor_ids. Parent/dependency/sequence cycles and scope are checked locally/on hub. Classification and placement commit atomically. Notes remain stored with no current UI. Versions 1–3 migrate to 4. Roadmap activity/revision/attachment fields are not all implemented.


## Implemented code records in schema 5

`repositories` (kind `repo`) holds one active version-control connection per project: provider (`git`, or `svn` reserved for later), display name, remote URL, GitHub `owner/name` and default branch, with an archive flag. Creating a second active repository for a project is refused locally; a duplicate that arrives through sync is kept and the Code page uses the first.

`changesets` (kind `changeset`) holds a ticket's saved working-tree changes: repository, ticket (from the same project), title, branch, base commit, the unified diff, a short stat line, `updated_at` and an archive flag. The diff is the shared, synchronized copy; a local git stash entry is only a device backup. Its JSON-encoded size is limited to 200 KB so a sync operation carrying the new diff and its merge base stays under the hub's 500 KB limit. Snapshots replace the diff with `diff_size`; views read the full record when they show it.

Checkout folders (`repoPaths`), the changeset applied on this device (`activeChangesets`), the GitHub API address and the signed-in GitHub user are device preferences and never sync. The GitHub token lives only in the OS credential store under `DayFrame.github` (or in memory for the session). Version 4 profiles migrate to 5 by adding the two tables.


## Implemented ticket history and discussion in schema 6

Tickets gain `created_at` and `completed_at` (milliseconds; 0 when unknown, as for tickets made before schema 6). The Store sets them on local edits only: `created_at` when a ticket is first saved, `completed_at` when its status becomes Complete, and 0 again when it leaves Complete. Synced records keep the values the originating device set, so two devices editing other fields never conflict over them. An explicit value in a save (imports, demo data) is kept.

`posts` (kind `post`) are ticket comments: ticket, Markdown body (required, up to 100,000 characters), author name, `created_at`, `edited_at` and an archive flag. `attachments` (kind `attachment`) are screenshots: ticket, optional post on the same ticket, file name, media type (PNG or JPEG), base64 data, byte size, width, height, `created_at` and an archive flag. Encoded data is limited to 300,000 characters (about 220 KB of image) so a sync operation stays under the hub limit; the page shrinks and recompresses larger images before saving. Snapshots replace the data with `data_size`; views read the full record when they draw an image. Version 5 profiles migrate to 6 by adding the two columns and tables.


## Implemented foundations in schema 7

Schema 7 adds the storage that the [feature plan](../status/FEATURE_PLAN.md) builds on. Version 6 profiles migrate by adding the columns and tables below; existing records get the defaults.

Events gain `details` and `reminders`; tickets gain `ticket_type` (default `task`), `details` and `reminders`. `details` is a JSON object of type-specific fields (at most 20,000 characters, keys up to 60 characters); each kind in `core/kinds.py` decides which keys it uses. Types are short lowercase names and are open-ended, so a newer device can add one without a hub update; views treat an unknown type as a plain event or task. `reminders` lists minutes before the event or deadline (at most five, up to 60 days, no repeats). Sync merges `details` key by key: two devices editing different keys never conflict, and the same key changed on both is a `details` conflict.

Map sections gain `x`, `y`, `width`, `height` and `placed` for free layout; `placed` 0 keeps today's automatic layout.

`ticket_relations` (kind `relation`) are non-blocking related links between two tickets of one project (D-022). A pair has one record whose id joins the two ticket ids in sorted order, so two devices that link the same pair converge; removing a link archives it.

`ticket_templates` (kind `template`) hold a name, optional project, ticket type, title, description, priority, labels, estimate, checklist, details and up to 50 child tickets (title and estimate).

`files` (kind `file`) and `file_parts` (kind `file_part`) store files of any type: a record with owner (ticket or event), optional comment, name, media type, size, SHA-256, part count, role (`source`, `reference`, `glossary`, `output`, `delivered`, `receipt`, `other`), the file it replaces, creation time, device-only flag and archive flag, and the content split into parts of 222,000 bytes (296,000 base64 characters), so each part fits one sync operation like a screenshot. Files are limited to 50 MB. Part ids are `sha256:index`, so identical content is stored once and two devices produce the same parts. Content, owner, hash, size and device-only flag never change after saving. Snapshots leave the parts out; `Store.read_file` joins them and checks the hash, and reports a file whose parts have not arrived yet as still syncing.

Device-only files (`device_only = 1`) and their parts are written without outbox rows, so nothing about them reaches the hub; their parts use the id prefix `local:`, so content shared with a synced file can never carry a device-only file to the hub. The hub refuses a device-only record if one is pushed anyway.

Removing a file archives its record (Undo restores it); its parts stay, like other archived records. To open or drag a file out, `Store.file_copy` writes a copy to `<profile>/files/<first 16 hash characters>/<name>`, reuses it while its content still matches the hash, and rewrites it otherwise. These copies are a cache outside the database: they are not backed up or synced, and Clear workspace deletes the folder.

`notices` is this device's notification history (reminders and system messages). It is not a sync kind, has no outbox rows, and keeps 30 days.

The hub pages `/pull` responses at about 2.5 MB, so a page of file parts and screenshots stays under the client's 4 MB response limit; a page always carries at least one change.

## Knowledge in schema 19

`notes` (kind `note`) gain `note_type` (note, reference, ticket, meeting, daily, weekly, monthly, project, person), `folder` (slash-separated, up to 200 characters, for the owner's notes), `tags`, `subject_id` and `date`, `summary`, `details` (JSON: `aliases` on a person, `source_path` on an imported note), `private`, `pinned`, `inbox`, `created_at`, `updated_at` and `deleted_at`. Notes about a record or a period have fixed ids, `ticket:<id>`, `event:<id>` (a meeting without a ticket), `day:YYYY-MM-DD`, `week:<Sunday>`, `month:YYYY-MM`, `project:<id>` and `person:<name in one form>`, so two devices that write the same day's or ticket's note converge on one record; the Store and the hub refuse a keyed type under another id, and free notes may not use those prefixes. Only the owner's text, summary, tags and flags are stored: the generated part is drawn from the records (core/knowledge.py). `body` is heavy (left out of the snapshot; `Store.note_texts()` reads the texts). `note.save` and `note.append` write a note (made on first write; an archived fixed-id note starts again empty), `note.import` saves an import in one transaction and `note.unimport` undoes it. When an event gains or loses its ticket, its meeting note moves between `event:` and `ticket:` ids. Notes go to the Trash like tickets.

`activity` (kind `activity`, not in the snapshot) keeps a ticket's changes to stage, priority, due date, title, project, archive and Trash state: `ticket_id`, `at`, `field`, `old_value`, `new_value`. Only local edits write it; it syncs, so a change from another device arrives with its rows. `trash.purge` of a ticket forgets its rows, and its note only when asked.

`note_versions` (device-only) keeps up to 60 earlier texts per note: one per sitting of typing (10 minutes apart) and one before every change from sync, an AI, an import, a move or a restore, with `source`. `review_items` (device-only) is the Review queue: each item has its `source` (Claude or Local AI), a `summary`, its `proposals` as JSON (`note.save`, `note.append`, `ticket.save` or `ticket.capture` with their payloads), a `state` (pending, applied, skipped, undone), `decided_at` and, once applied, the undo plans in `result`; the 200 newest decided items are kept. Files can belong to notes (`owner_kind` note) and go with a note deleted permanently. Version 18 profiles migrate by adding the columns and tables. The note fields and `activity` sync, so the hub must be updated before a client sends them.

## Event tickets in schema 18

`events` gain `ticket_id`: the ticket a work event is (D-110), or empty. Such a ticket has `ticket_type` `event` and usually lives in the project with the fixed id `calendar` (named Calendar, key CAL), which `event.capture` and `event.make_tickets` create the first time; a fixed id lets two devices that create it converge on one project. `event.capture` saves a new event and, for the types meeting, appointment, work and event, its ticket in one transaction; `event.make_tickets` does the same for existing work events (ended ones become Complete with `completed_at` at the event's end) and `event.unmake_tickets` undoes it. `event.save` keeps the ticket's title with the event's and `ticket.save` the event's with the ticket's. `event.complete_ended` completes the tickets of one-off events that have ended and records `ticket_completed_for` (the end, `YYYY-MM-DDTHH:MM`) in the event's `details`, so it happens once per end; an event saved with a later end that is still to come reopens a ticket that completed itself. `trash.delete`, `trash.restore` and `trash.purge` treat an event and its ticket as one, with one `deleted_at`; `Store.trash()` lists them once, as the ticket. The field syncs, so the hub must be updated before a client sends it. Version 17 profiles migrate by adding the column.

`work.complete` (D-112) books a timed work event or a work block as an `entry` of its ticket from the planned start to the planned end, or to now. It refuses all-day and yearly events, anything that has not started, and an entry already booked from the same start. It moves the running timer past the booked span: the part run before the start is saved as an entry, `session_ms` grows by it, and `start_at` becomes the span's end. A completed event's ticket becomes `done` with `completed_at` at the span's end, and the event's `ticket_completed_for` is set; a completed block is archived. The result carries what `work.uncomplete` needs to archive those entries, restore the timer while its run is unchanged, and restore the ticket or block. `event.edit` saves an event and its ticket's project, status, priority and labels in one transaction; a project change clears the ticket's parent, dependencies and manual placement, takes it out of other tickets' dependencies, and is refused while it has children. No schema change.

## Ticket references and related links across projects in schema 17

`tickets` gain `refs`, a JSON list of up to 50 references (D-107): `{"kind", "target", "title"}` where kind is `path` (a file or folder on disk, kept by its path and never copied; a path from another device shows as not found), `note` (a note's path in the vault) or `url` (an `http://` or `https://` address); targets are up to 2,000 characters and titles up to 200. Related links (`ticket_relations`) may now join tickets in different projects; the hub's link check accepts any two existing tickets for them, while blockers, parentage and Map relations stay inside one project. The Map draws only the related links inside its project. Both changes sync, so the hub must be updated first. Version 16 profiles migrate by adding the column.

## Ticket PJCDs and label codes in schema 16

`tickets` gain `pj_code`, a PJCD `workcode` id or empty, which comes before the project's PJCD (D-106). `work_codes` gain `labels`, a JSON list of up to 20 label names (60 characters each) whose tickets book the code. A session books its own codes, else its ticket's own, else the code of the first of its ticket's labels (in the alphabetical order a ticket keeps them in) that a code names, then the ticket kind's work type and the project's defaults; among a label's 業務CD codes the one in the booked PJCD's 開発 or なし variant wins. Removed codes book nothing through their labels. Both fields sync, so the hub must be updated before a client sends them. Version 15 profiles migrate by adding the two columns.

## Trash in schema 15

`projects`, `tickets` and `events` gain `deleted_at` (0, or the moment of deletion). `trash.delete` stamps the record and everything it takes along (a project's tickets, a ticket's child tickets) with one value, and `trash.restore` clears exactly the records carrying that value; a ticket whose project is still deleted cannot be restored on its own. A timer on a deleted ticket stops first, so its session is kept. The snapshot keeps deleted records, so sessions booked to them keep their ticket, project and codes, but marks them `archived`, so every view, count and lookup that leaves archived records out leaves them out too; it also drops the work blocks and related links of deleted tickets, and deleted blockers no longer block. `Store.trash()` lists what is in the Trash. The field syncs, so the hub needs the update before a client sends it. `trash.purge` deletes a record in the Trash from this device only, without outbox rows: the ticket rows, labels, dependencies, placements, work blocks, comments, screenshots, files (and file parts no other file uses), changesets and related links, and for a project also its sections, templates, notes and repository connections. Sessions on a purged ticket stay, as General work with the codes they booked and the ticket's title as their note (those edits sync). Version 14 profiles migrate by adding the three columns.

## Section colors and removal in schema 9

`map_sections` gains `color` (empty, or one of red, orange, yellow, green, teal, blue, purple, pink, grey; each theme picks the shade) and `archived`. Removing a section archives it in one transaction: its nested sections move up to its parent and return to automatic position, before/after links to it are dropped, and its cards go back to automatic placement (Unsorted unless a rule matches). A removed section's rule no longer places cards, and this device refuses to place a card in it; a placement synced from a device that had not heard of the removal is kept and shows the card in Unsorted. Undo restores the saved records. Version 8 profiles migrate by adding the two columns.

Layout-only map edits use `map.save`, which accepts only section `x`, `y`, `width`, `height`, `placed` and placement `x`, `y`, so a move or resize can never reclassify a ticket. `section.group` creates a section and places the chosen tickets in it in one step.

## Assistant runs in schema 14

`assistant_runs` keeps one record per Assistant answer (D-101): `account_id`, `id`, `chat_id`, `created_at`, `size` and `data`, a JSON object with the answer's rounds and steps (each thought with its text and tokens, each tool call with its arguments, result and size, notes, the answer), the per-round numbers the server reported (prompt, cached and generated tokens and their times), the thinking level, the model, the outcome and any error. With the Inspector on, `inspect` also holds what was sent and received (the system message, the conversation after trimming, the tool names and size, the per-request fields and the raw responses); `Store.drop_inspected` clears it from all but the newest five runs, and from all of them when the Inspector is turned off. The conversation's transcript keeps only a small summary of each run (time, counts, tokens, speed and one row per step), so the page opens without reading the runs; a row's full text is read when it is opened. A run is cut to 1 MB before it is saved (long thoughts keep their start and end, long tool results their start) and refused above that. The table is device-only like `assistant_chats`: `Store.save_run`, `remove_runs` and `remove_chat` write it without outbox rows, removing a conversation or pruning old ones removes their runs, and Clear workspace removes it. Version 13 profiles migrate by adding the table; the hub needs no update.

## Work codes in schema 13

`work_codes` (kind `workcode`) is the code library for the company timesheet (D-098): `code_type` (`project` for a PJCD, `task` for a 業務CD), `code` (up to 20 characters, no spaces around it), `name` (PJ名 or 業務内容, required), `note`, `variant` (`dev` for 開発, `other` for なし, empty for either), `work_type` (shared by a work's 開発 and なし codes, such as Translation), `pinned` and `archived`. A device refuses a second active code with the same code and type; removed codes stay in the snapshot so sessions keep their label. No codes ship with DayFrame: the owner's codes exist only as these records. Profiles that ran the earlier starter list keep those records (ids `seed-<type>-<code>`) like any other code.

`projects` gain `pj_code` and `task_code`, `tickets` gain `task_code`, and `time_entries` gain `pj_code` and `task_code`, each a `workcode` id or empty to follow the defaults. Local edits must name a code of the right type that exists; synced records are taken as they come. `time.codes` sets only these two fields on several sessions in one transaction. General work's codes are device preferences (`generalPjCode`, `generalTaskCode`). Everything else syncs, so the hub must be updated before a client sends it. Version 12 profiles migrate by adding the table and the five columns.

## Removing sessions and work blocks in schema 12

`time_entries` (kind `entry`) and `work_blocks` (kind `block`) gain `archived`. `time.remove` and `time.restore` archive or bring back sessions by id in one transaction; a block is removed with `block.save` and `archived: 1`. The snapshot leaves archived entries and blocks out, so no view, total or sheet counts them, while the records stay for Undo and for other devices. The flag syncs, so the hub must be updated before a client sends it. Version 11 profiles migrate by adding the two columns.

## Assistant conversations in schema 11

`assistant_chats` keeps the local AI assistant's conversations (D-095) per account: `id`, `title`, `created_at`, `updated_at` and `data`, a JSON object with the messages sent to the model, the transcript shown on the page, the proposals with their status and undo plans, and `pinned` when the owner pinned it. Like notices, the table is device-only: it is written by `Store.save_chat` and `remove_chat` without outbox rows, never synced, kept to the newest 50 unpinned conversations (pinned ones are never pruned) of up to 2 MB each; renaming or pinning saves with `touch=False` so `updated_at` stays, and removed by Clear workspace. Version 10 profiles migrate by adding the table; the hub needs no update.

## Work hours in schema 10

Three synced kinds hold work hours (D-092 to D-094):

- `work_schedules` (kind `schedule`, one record with id `work`): `enabled`, `days` (seven day plans, Sunday first; each is null for a day off or `{"start", "end", "breaks": [[start, end], ...]}` with HH:MM times, up to four breaks in order inside the hours), `hard_stop` (HH:MM, at or after every day's end), `warn_minutes` (0–120) and `auto_stop`.
- `work_days` (kind `workday`, id = the date): `spans`, the clock-in periods `[[in, out], ...]` in milliseconds and in order, with `out = 0` only on the last one while clocked in; `late` (Working late chosen that day), `auto_out` (the day was closed automatically) and `note`. Periods leave gaps, so clocking out at noon and back in at 19:00 counts neither the gap nor scheduled breaks.
- `work_weeks` (kind `workweek`, id = the Sunday): `week_start`, `summary` (the written part of the weekly sheet, up to 100,000 characters) and `updated_at`.

`timer.action` with `start` clocks in when work hours are on. `workday.clock` (in, out, late, on_time) and `workday.save` edit a day; clocking out also stops the timer. `work.auto_stop` stops the timer and closes open days whose cut-off has passed, using the persisted start times. The entry it writes has the id `auto-<device>-<start>`, so two devices that both stop the same timer write the same record and sync without a conflict. `time.split` turns one entry into several laid end to end (the first keeps the original id). The Store and the hub both refuse a schedule, work day or week stored under any other id than `work`, its date or its Sunday. Version 9 profiles migrate by adding the three tables; the hub must be updated before a client syncs them. Clear workspace removes them.

## Receipts in schema 8

`receipts` (kind `receipt`) hold receipts for 楽楽精算 (D-091): date, amount, payee, category, purpose, invoice registration number (`T` and 13 digits, shape only), payment method, notes, an optional link to a ticket, event or project (`link_kind`, `link_id`), status (`to_submit`, `submitted`, `reimbursed`), the 楽楽精算 slip number, the submitted date, `created_at`, `device_only` and an archive flag. A receipt's files are `file` records with owner kind `receipt`, role `receipt` and `device_only = 1`.

Receipts are always device-only: `device_only` must be 1, they are written without outbox rows, a receipt arriving through sync is refused, and the hub refuses one pushed by hand. Files owned by a receipt must be device-only too. Removing a receipt archives it (Undo restores it); Clear workspace deletes receipts with the rest of the workspace. Version 7 profiles migrate by adding the table. Because nothing is synced, the hub needs no update for schema 8.
