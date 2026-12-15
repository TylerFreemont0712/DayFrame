# DayFrame native design system

The app identity is DayFrame; the image-generated open-frame D icon and wordmark are defined in [BRANDING.md](../operations/BRANDING.md). Current UI references are in [docs/screenshots/current/](../screenshots/current/).

Graphite with the Cyan scheme is the default theme.

## Geometry

Normal window 1280×800, minimum 980×640; respect Qt/OS scaling and restore bounds. The 1920×1200 monitor is not the application size.

48px rail, ~34px masthead, ~36px footer, 164px project pane, 280px inspector, 9px margins and ~6px gaps. Home has no contextual pane. From about 1090px of free width it shows tasks, the week strip with Day Agenda, and Coming up side by side; below that Day Agenda and Coming up share tabs; below about 840px it uses Tasks/Week/Coming up tabs. The week strip is 132px tall, 108px in windows shorter than 720px. Kanban uses five lanes with horizontal scrolling and 105–120px cards.

Native forms scroll content with a fixed Save/Cancel footer. Keep them inside the screen and retain fields on errors. Plain-text labels and editors.

Calendar: month/Upcoming column and flexible Sunday-first week, sticky header, 48px/hour. The all-day band sizes its rows from the current font (one text line plus padding), shows up to four rows and turns the fourth into a "+N more" marker per day when more events overlap; hovering it lists the hidden events. Hour labels and the time gutter also follow the font. Month caps at 290px and contracts; dates upper right, event marks 3px.

Map: 180×74px cards, nested containers, preserved manual coordinates, optional 220px Unsorted tray.

## Visual profiles

Base design size 8.5pt with an independent text scale of 75–140%; **90% is the default**. Heading size (80–160%) scales page and section titles separately. Density is Compact, Comfortable or Spacious, and a corner style (theme default, square, slight, rounded, soft, round) can override each theme's radius. Style-sheet font sizes scale with text size, and fixed-width labels (timer, totals, estimates, countdowns, the bottom-bar type selector) are measured from the active font so nothing clips at large sizes.

| Theme | Windows / Linux type | Shape and surface | Color schemes (first is the default) |
|---|---|---|---|
| Graphite | Segoe UI / Noto Sans | Slate, crisp 3px corners | Cyan, Azure, Mint, Orange, Rose |
| Terminal | Consolas / DejaVu Sans Mono | Near-black, square controls, ruled rows | Amber, Green, Ice, Magenta, Mono |
| Paper | Trebuchet MS + Georgia headings / Noto Sans + DejaVu Serif | Ivory, 8px corners, editorial headings | Sage, Clay, Ocean, Plum |
| Midnight | Bahnschrift / DejaVu Sans | Deep surfaces, 11px cards, pill controls | Lavender, Ocean, Forest, Wine, Ember |
| Nord | Segoe UI Variable / Noto Sans | Flat arctic surfaces, 6px corners, underlined tabs | Polar Night, Frost, Aurora, Dusk, Snow Storm (light) |
| Catppuccin | Segoe UI Variable / Cantarell | Pastel, 10px corners, pill tabs and roomy buttons | Mocha, Macchiato, Frappé, Latte (light), Mocha Blue, Mocha Peach |
| Editor | Segoe UI + Cascadia Code headings / Ubuntu + monospace headings | Code-editor tabs, gutter-lined rows, monospace badges | Dracula, Tokyo Night, One Dark, Monokai, Gruvbox Dark, Gruvbox Light, Solarized Dark, Solarized Light, Rosé Pine, Everforest |
| Washi | Yu Gothic UI / Noto Sans CJK JP | Rice paper and sumi ink, 6px corners, rows ruled by hairlines, underlined tabs, the focus bar marked at its edge like a seal | Shu (vermilion), Ai (indigo), Matcha, Sakura, Sumi (ink, dark) |
| Aurora | Segoe UI Variable / Noto Sans | Night-blue depths, 9px corners; accent buttons, the selected tab, stat tiles, the focus bar and the rail shade from the accent into a second hue turned about 50° from it | Borealis, Nebula, Lagoon, Sunset |
| Ukiyo-e | Yu Gothic UI with Yu Mincho headings / Noto Sans and Noto Serif CJK JP | A woodblock print behind the window (see below), 3px corners, see-through paper surfaces, vermilion underlined tabs and focus edge, headings with wide spacing | Ai-zuri (Prussian blue), Matsu (pine and jade), Sumi-e (ink wash), Yoru (night print, dark), Aka-Fuji (red Fuji) |
| System | Paper for light OS scheme, Graphite for dark | Resolved when applied | Uses the Paper or Graphite choice |

Across every theme, panels, rows, lanes and group boxes draw their edge in a softer mix of the border and panel colors, while inputs keep the full border color; controls show a fill under the pointer, inputs a firmer edge under the pointer and the accent when focused. Check boxes and radio buttons are drawn in the theme's colors with a generated check mark, scroll bars are slim rounded handles on a clear track in both directions, and menus have padding with rounded highlights. Kanban cards give a title one line or two as it needs at the lane's width. The status line at the bottom clears 12 seconds after its last message.

Ukiyo-e hangs a real woodblock print behind the pages (ui/scenery.py), one per scheme, from dayframe/resources/prints: public-domain scans from The Met's Open Access collection, credited in docs/operations/THIRD_PARTY.md. Ai-zuri shows Hokusai's Great Wave, Matsu Hodogaya on the Tōkaidō, Sumi-e Reflection in Lake at Misaka in grayscale, Yoru Hiroshige's A Snowy Evening at Kanbara multiplied towards the night palette, and Aka-Fuji South Wind, Clear Sky. Custom colors hang the night print on dark paper and the Great Wave on light. The print is scaled to cover the page area (right of the rail, between the bands) around a focus point per print, cut once per size and scheme and cut again after a resize settles. The chrome is pressed in code with ui/woodblock.py: the navigation rail is indigo with the seigaiha wave pattern and a vermilion seal in place of the logo; the masthead and bottom bar are paper with a double rule, and the masthead carries a title slip with the page's Japanese name (今日, 案件, 暦 and so on), today's date in kanji and a seal. Layering keeps pages readable: the page area lays a light paper wash over the print, panels, rows, lists and the Assistant's conversation use nearly opaque paper, headings, section titles, hints and tabs get a paper backing like a print's cartouche, and painted views (the calendar, month grid and Day Agenda) veil their own ground with nearly opaque paper. A page's content and each block of Home sit in a background window (widgets.background_window): solid paper with an ink outline, whose headings sit on its paper rather than on backings of their own.

A color scheme changes colors only; type, shape and surface treatment belong to the theme. Palettes and schemes are defined in palettes.py, which has no Qt dependency; every preset scheme keeps text at 4.5:1 and accents at 4:1 against its surfaces (tests/test_palettes.py). Presets that adapt published palettes keep their character but adjust secondary text, accent or danger values where the original falls below those ratios.

Every theme also has a **Custom** scheme. It starts from the scheme that was selected and lets the user pick the nine main colors (background, panels, raised surfaces, borders, text, secondary text, accent, danger, navigation rail) with a color wheel, brightness slider and hex entry. **Advanced colors** override single elements: button background, button text, button hover outline, text on accent buttons, headings and bold labels, input fields, selection, warnings and the timer/clocks. An unset advanced color follows its main color. Custom colors are saved per theme (`customColors`) and are not contrast-checked, so a live preview sits above the editor.

Fonts: interface, heading and number/clock fonts can each be left on the theme default or set to any installed family. Suggested families (for example Inter, Segoe UI Variable, Atkinson Hyperlegible, IBM Plex Sans, Cascadia Mono, JetBrains Mono, Fira Code) are listed first when installed. When a theme's preferred font is missing, the next installed fallback is used. Combo and spin chevrons are generated in the scheme's muted color on first use in the system temp folder, not shipped as per-theme files.

Use installed fonts with fallback lists, no runtime downloads or bundled font files. Theme tokens live in theme.py. Event categories/custom colors remain consistent across views.

## Interaction and scope

QtAwesome icons have names/tooltips. Personal/Team stays upper left. Future Code/Team explain their status.

Kanban displays a translucent, dashed ghost card in the destination lane as soon as a ticket enters it. The ghost reserves the ticket's resulting position in the current board order; it is temporary and cannot be selected. Drop saves the status immediately with Undo. Leaving, cancellation and same-column drops do not write. Kanban does not use the Map's hold timer or relationship confirmation.

Project colors appear on the project prefix in Kanban ticket keys and matching project folder icons. A lightly tinted prefix chip and colored text identify the project without tinting the ticket body or its identifier suffix. Stable project UUIDs determine hue; Paper uses a darker shade for readable contrast. Names, ticket status and project list order do not affect the color.

Keep lanes at least 180px wide, increasing that minimum to fit headers and a six-character project key/identifier at the current font size. Scroll horizontally in narrow windows. Titles show complete lines within their reserved area and elide the last line; full text stays available on hover.

Calendar clicks edit actual records. Map changes require a 1.5-second target hold, ghost/progress and release confirmation. Line patterns distinguish parentage, dependencies and sequence. Context menus and inspector fields offer alternatives.

Preserve drafts through refresh; navigation uses Save/Discard/Cancel. Timer stays live. Theme changes must not duplicate status widgets.

Appearance/geometry/density/text scale/panel widths/fonts/custom colors/world clocks are device-local. Project/account entities sync; future repository paths stay device-local. Exact interactions are in [CALENDAR_AND_MAP.md](CALENDAR_AND_MAP.md).

Settings uses a 168px category menu beside one scrollable page: View, Theme, Local data, Sync or Account. Forms stop at 820px wide. View and Theme have separate Apply actions; the Theme page's Colors section lists the schemes of whichever theme is selected, remembers one choice per theme, and hides its selector for System; switching categories keeps field entries. The selected section survives appearance changes and navigation during the session. Sync shows its unresolved conflict count in the menu. Keep section controls reachable at the minimum window size and 125% text scale.

View holds text size, heading size, density, the Projects pane and inspector widths, window-size presets (1280×800, 1440×900, 1600×1000, Maximize; applied immediately and limited to the screen), the planning time zone and up to three world clocks. The time zone and world clock pickers are searchable drop-downs sorted by UTC offset; each entry shows the offset, zone and its current time, and whole-hour fixed offsets (UTC−12 to UTC+14) are listed too. World clocks appear in the bottom bar after the daily total as "City HH:MM" and update every second. Theme holds the theme, corners, color scheme with the Custom editor, and fonts.


## Assistant page

The Assistant follows the same tokens as every other page, so it works in every theme and scheme without colors of its own. The header holds the connection dot and state, the thinking level, the conversation button (the conversation's name, elided at 250px) and the ⋯ conversation menu. Messages from the owner sit in a post card indented 60px from the left; answers use the full width with Copy (and its arrow) in the card's heading, the muted footer line (model, time, first-word delay, tokens) under the text, and the turn's actions below it.

Thinking uses muted text and icons with the accent for what is live: the status line's phase icon, the meters (amber near their end) and the writing mark. The timeline's rows are one line each with an icon per kind (light bulb for a thought, magnifier for a tool, comment for a note, pen nib for the answer, warning triangle for a problem) and their time and tokens on the right; an open row shows its text in a quiet inset (tool data monospaced on the input color). Finished thinking folds to one raised line above its answer.

Ticket keys and dates in answers are links in the accent color (the palette's link color, also used by Markdown in ticket threads); code stays unlinked. Incomplete answers and failures use the warning and danger colors with a text label, never color alone. The find bar sits above the transcript; matches are highlighted with a translucent accent. The conversation list is a 460×420px popup with grouped, indented entries and a thumbtack icon for pinned ones. The Inspector is a resizable dialog (760×560px) with a Context tab of two tables and monospaced text tabs.

## Controls and labels

Combo/calendar/spin subcontrols use SVG chevrons generated for the active scheme and transparent embedded editors. Tab bases must not draw a bright native separator. Fixed-width identifiers and project badges reserve their layout space and elide with full hover text.

Quick Add has title-first capture, preset/context controls, optional detail tabs and a fixed footer with batch capture. Label inputs commit on Enter without submitting the form; removable colored chips wrap in narrow layouts. Bug is red, Feature teal, with stable colors for other presets/custom names. Color accompanies visible text.

Windows captions/text/borders use supported native theme attributes; unsupported platforms retain OS decoration. See [QUICK_ADD_AND_LABELS.md](QUICK_ADD_AND_LABELS.md).
