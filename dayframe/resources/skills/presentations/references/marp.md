# Marp Markdown in short

Marp turns one Markdown file into slides. The file starts with front matter that switches
Marp on, and `---` on a line of its own starts a new slide.

```markdown
---
marp: true
theme: default
paginate: true
size: 16:9
header: "Q1 delivery plan"
footer: "2026-12-11"
---

<!-- _class: lead -->
<!-- _paginate: false -->

# Q1 delivery plan

Ship the Acme manual on time by doing the glossary first

---

## Glossary first saves two weeks

- Terms agreed before translation starts
- Fewer review rounds
- Reviewer time moves to January

<!--
Speaker notes: mention that Ben agreed to review the glossary by 2026-12-18.
-->

---

## Next steps

- [ ] Glossary draft to Ben by 2026-12-18
- [ ] Translation starts 2027-01-05
```

## Directives

Global, in the front matter:

- `theme:` one of Marp's built-in themes: `default`, `gaia` or `uncover`.
- `paginate: true` numbers the slides.
- `size: 16:9` (the default) or `4:3`.
- `header:` and `footer:` repeat text on every slide.
- `class: invert` gives dark slides with the default theme.

For one slide only, put a comment with an underscore at the top of that slide:
`<!-- _class: lead -->` centres a title slide, `<!-- _paginate: false -->` hides its number,
`<!-- _backgroundColor: #f5f5f5 -->` sets its background.

## Speaker notes

Any other HTML comment on a slide, such as `<!-- Say why the date moved -->`, becomes that
slide's speaker notes in the exported deck and in presenter view.

## Pictures

- `![w:600](picture.png)` sets the width in pixels; `h:` sets the height.
- `![bg](picture.png)` makes a picture the slide's background.
- `![bg right:40%](picture.png)` puts it on the right 40% of the slide, with the text on the
  left; `left:` works the same way.
- Pictures are files next to the Markdown file, or web addresses.

## Text

Headings, bold, italic, lists, numbered lists, quotes, code and tables are ordinary
Markdown. Keep to one heading per slide: `#` for title slides, `##` for the rest.

## Exporting

`npx @marp-team/marp-cli@latest deck.md --pptx` writes `deck.pptx`; `--pdf` and `--html`
write those instead, and `--allow-local-files` lets the export read local pictures. The Marp
for VS Code extension shows the slides while editing and exports them from the editor.
