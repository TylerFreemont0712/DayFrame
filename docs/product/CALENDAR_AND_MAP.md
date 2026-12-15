# Calendar and project-map behavior

## Calendar and Home

Calendar has three areas: an event-marked month above Upcoming with a resizable divider on the left, and a Sunday–Saturday week timeline on the right. The normal window defaults to 1280×800 and supports 980×640.

Month dates are upper right. Marks are 3px high, ordered all-day first then by start time. Timed lengths scale with duration; all-day marks fill the available width and tint the cell. Work blocks and deadlines also appear. Overflow has a count and hover details. Select a date to change week; double-click to add an all-day event.

The weekly timeline has a sticky header, a 48–96px all-day band, and all 24 hours in a scroll area initially near 08:00. Simultaneous timed items use separate lanes. All-day end dates are inclusive; midnight endings do not create zero-length blocks on the next day.

Click events in Home, Upcoming, Day Agenda or Week to edit the same record. Fields include title, start/end dates, optional times, type, location, description, color, yearly repeat, major-event and pin choices. Archive preserves the record and supports Undo.

Drag single-day timed events/work blocks to move; drag the bottom edge to resize. Scheduling uses 15-minute steps and Ctrl+Z Undo. Double-click blank timeline time to create an event. Multi-day and yearly events use the editor; yearly edits affect the whole series.

Presets include Appointment, Meeting, Birthday, Trip, Personal plan, Routine, Holiday, Work session and Other event. Birthdays default to all day/yearly; trips and holidays default to all day. February 29 yearly events are observed February 28 in non-leap years. Other recurrence rules, exceptions and reminders remain future work.

Work blocks reference tickets, so titles/details stay current. Moving work never changes the ticket deadline. Click a deadline to open its ticket. Recorded time remains separate and editable in Time.

Home shares the same calendar projection. It includes priorities, due/overdue, in-progress and up to five recent ungrouped tickets, three major countdowns (pinned first) drawn as tiles, ordinary upcoming events, all-day items and Day Agenda. A week strip of seven day cards (Sunday first) shows each day filled in with its all-day chips and a small timeline; clicking a card points the Day Agenda at that day and double-clicking adds an event there. Events shown as countdown tiles are not repeated in Upcoming. Every event type has a symbol. Focus shows the current timer's ticket/duration/pause control, including while an unrelated inspector draft is open.

## Nested map and inherited rules

Sections have optional parents, rendered as containers such as Frontend > Calendar > Ticket. Section context menu → Add subsection and the editor's Inside section field offer alternatives to dragging. Manual coordinates remain relative to the owning section.

Label rules add labels without removing existing ones. Rules inherit along the section path; innermost scalar rules win. Automatic placement chooses the deepest matching rule-bearing section, then sort order and stable ID. Rule-free sections accept manual placement.

Reparenting a section previews inherited changes for contained tickets. Manual placement remains manual. Undo restores hierarchy, ticket fields and placements.

## Deliberate gestures

Hold in one target zone for 1.5 seconds. A ghost shows progress and the proposed action. Changing zones resets the hold. The hold arms the operation; release opens a confirmation. Early release, Cancel, or leaving a target changes no classification/link data. Ctrl+Z reverses a confirmed operation.

| Dragged item | Target | Confirmed result |
|---|---|---|
| Ticket | Section center | Place inside; apply ancestor/section rules |
| Section | Section center | Nest inside target |
| Section | Target right edge | Dragged section comes after target |
| Section | Target left edge | Dragged section comes before target |
| Ticket | Target ticket right edge | Dragged ticket becomes target's child |
| Ticket | Target ticket left edge | Dragged ticket becomes target's parent |
| Card link handle | Another card | Choose the link: blocks, is blocked by, related, child, parent |
| Link handle of a selected card | Another card | The same for every selected ticket; parent is not offered |
| Selected tickets | Target ticket right edge | Every selected ticket becomes the target's child (one confirmation, one Undo) |
| Selected tickets | Section center | All placed inside; apply rules (inside their own section they move at once) |

Position changes within the same section save manual coordinates without a classification hold and support Undo.

Section layout is the same kind of change. Dropping a section header on empty canvas, or inside its own parent, moves the section at once; it snaps to an 8 px grid (Alt turns snapping off) and moves to the nearest free space rather than cover a neighbour. A nested section dropped outside its parent goes back, with a hint to use Move to root. The corner handle resizes a section, never smaller than its contents. Section menu: Tidy section and Fit to contents; the Map's Layout menu: Tidy layout for the whole map. Tidy keeps every card in its section and gives manually placed cards the automatic coordinates. Each is one Undo step. Stored section coordinates are relative to the parent section, like card coordinates.

Parentage is separate from dependencies and does not change status/blocking. The child inherits parent tags and fills empty component/milestone values; confirmation explains this. An unsorted child may be placed beside its parent so the connection is visible.

Solid accent lines show parent → child; dashed amber lines show prerequisites; dotted purple lines show section sequence; thin grey dotted lines without arrows show related tickets. When a card has several blockers, their links meet at one arrowhead on a side of the card with room outside it, marked by a junction dot; the card's footer reads "Blocked · 2 of 5 open" and its tooltip, like the junction's, lists the blockers. While a card or section is dragged, links are redrawn at most once a frame. A link starts at a dot on its source and ends in an arrowhead on its target, meeting both at a right angle; links that share a side of a card are spread along it. Routes are smooth curves where the way is clear and rounded steps along the channels between columns and rows where a card is in the way. Borders show containment. Parent and sequence cycles/cross-project links are rejected locally and on the Python hub.

Ticket context actions: Open, Start timer, Schedule, Create child, Complete, Remove parent. Section context actions: Rename, Rules…, Add subsection, Color, Tidy section, Fit to contents, Move to root, Clear sequence, Remove section…. Card context actions add Group into new section, and Add blockers…, Blocks… and Add related…, which open a searchable list to tick (the ticket page's Edit links menu opens the same lists). A link saved from a list or the link handle replaces the ticket's whole list of that kind in one step (`ticket.set_links`), so Undo saves the previous list back. Double-click empty canvas (or the empty part of a section) to name a new section in place; double-click a header or press F2 after clicking it to rename. Enter saves the name, Escape cancels. The inspector exposes parent and child navigation.

## Selecting several tickets

Shift- or Ctrl-drag on empty canvas draws a selection band, Ctrl+click toggles a card, Ctrl+A selects all and Escape clears. A plain canvas drag pans. Dragging a selected card carries the selection; the confirmation lists every ticket it changes. A selection cannot be dropped on a ticket's left edge, since that would give one ticket several parents.

## Collapsing and hiding

The header arrow collapses a section to a strip: name, ticket count, cards per stage and blocked count. Links to its cards end on the strip, grouped with a count. Layout menu: Collapse all, Expand all, Collapse finished sections, Show hidden sections. Section menu: Collapse/Expand, Focus on this section, Hide section. Hidden sections are listed in the Unsorted tray (the tray button shows how many). These are device-local view preferences per project (`mapCollapsed`, `mapHidden`), like panel widths, and are not synchronized.

## Unsorted and compatibility

Unsorted is a collapsible 220px project tray. Its button has a red nonzero count, otherwise muted (0). Select tickets or drag them onto the map using the same guarded gesture.

Schema 3 adds event metadata; schema 4 adds ticket parent_id and section parent_id/predecessor_ids. Versions 1–3 migrate, and import migrates only a read-only source's copy. Notes UI is hidden while stored notes remain in SQLite, backups and sync.

Update all clients and the Python hub to 0.4 for new fields. Older binaries reject newer databases; preserve earlier backups independently. UI Undo is session-local.
