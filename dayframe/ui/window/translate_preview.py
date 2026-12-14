"""Translate page, the line's preview (D-135): where the edited text lands in the file.

The editor's line panel asks line_preview for a widget: a live sketch (translate/preview.py,
painted by views/sketch.py) of the slide, Word paragraph, Excel cell, subtitle or game text box,
redrawn as the text is typed and marking what does not fit. For PowerPoint, Word and Excel files,
Exact preview has Office draw the document with the text written in, in a worker.
"""

from __future__ import annotations

import time

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QFrame, QLabel, QVBoxLayout

from ...integrations import exact as EX
from ...integrations import workbench as W
from ...translate import preview as PV
from ...translate.errors import TranslateError
from ...translate.formats.registry import render_document
from ..views.sketch import SketchView
from ..widgets import button, label, row

# Lines whose translations a slide sketch shows beside the line being edited.
MAX_OTHERS = 400


def box_key(document_id):
    """The workbench setting holding a document's game text box, {"columns", "lines"}."""
    return "text_box:%s" % document_id


class TranslatePreview:
    def preview_inputs(self, bundle):
        """What the sketch needs besides the text: the stored file, the lines around, the other
        lines' text on the same slide and the document's text box. Cached per document version."""
        wb = self.workbench()
        seg = bundle["segment"]
        cache = self.__dict__.setdefault("_preview_files", {})
        version = wb.latest_version(seg["document_id"])
        content = profile = None
        if version is not None:
            known = cache.get(seg["document_id"])
            if not known or known[0] != version["id"]:
                cache.clear()
                cache[seg["document_id"]] = known = (
                    version["id"],
                    version["content"],
                    dict(version["profile"] or {}),
                )
            content, profile = known[1], known[2]
        profile = profile or {"format": seg.get("format")}
        locator = seg.get("locator") or {}
        others = {}
        if profile.get("format") == "pptx" and "slide" in locator:
            prefix = "S%s." % locator["slide"]
            rows = wb.rows(seg["project_id"], document_id=seg["document_id"], search=None, limit=5000)
            others = {r["key"]: r["target"] or r["source"] for r in rows if str(r["key"]).startswith(prefix)}
            others = dict(list(others.items())[:MAX_OTHERS])
        neighbours = bundle.get("neighbours") or []
        around = (
            [n["target"] or n["source"] for n in neighbours if n["offset"] < 0],
            [n["target"] or n["source"] for n in neighbours if n["offset"] > 0],
        )
        with wb.db.read() as db:
            box = db.setting(box_key(seg["document_id"]))
        segment = {**seg, "context_class": (bundle.get("context") or {}).get("class")}
        return {
            "content": content,
            "profile": profile,
            "segment": segment,
            "around": around,
            "others": others,
            "box": box,
        }

    def line_preview(self, bundle):
        self.__dict__.pop("_preview", None)  # the last line's widgets are gone with its panel
        try:
            inputs = self.preview_inputs(bundle)
        except TranslateError:
            return None
        text = (bundle.get("translation") or {}).get("target") or ""
        sketch = self.make_sketch(inputs, text)
        fmt = inputs["profile"].get("format")
        exact = EX.available(fmt)
        if sketch["kind"] == "text" and not exact:
            return None
        frame = QFrame()
        frame.setObjectName("translatePreview")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(4)
        title = label("", "muted")
        draw = None
        if exact:
            draw = button("Exact preview", self.exact_preview, "eye")
            draw.setToolTip("Have %s draw the document with this text written in" % EX.FORMATS[fmt])
        layout.addWidget(row(title, None, draw) if draw else title)
        view = SketchView()
        layout.addWidget(view)
        notes = label("", "muted")
        notes.setWordWrap(True)
        notes.setAccessibleName("What the preview found")
        layout.addWidget(notes)
        picture = QLabel()
        picture.setAccessibleName("Exact preview")
        picture.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        picture.hide()
        caption = label("", "muted")
        caption.setWordWrap(True)
        caption.hide()
        layout.addWidget(picture)
        layout.addWidget(caption)
        self.__dict__["_preview"] = {
            "inputs": inputs, "view": view, "title": title, "notes": notes, "picture": picture,
            "caption": caption, "button": draw, "text": text, "drawn": None,
        }  # fmt: skip
        self.show_sketch(sketch)
        return frame

    def make_sketch(self, inputs, text):
        return PV.sketch(
            inputs["content"], inputs["profile"], inputs["segment"], text,
            around=inputs["around"], others=inputs["others"], box=inputs["box"],
        )  # fmt: skip

    def show_sketch(self, sketch):
        state = self.__dict__.get("_preview")
        if not state:
            return
        state["view"].set_sketch(sketch if sketch["kind"] != "text" else None)
        state["view"].setVisible(sketch["kind"] != "text")
        state["title"].setText(sketch.get("label") or "Where the line lands")
        view = state["view"]
        notes = view.notes if sketch["kind"] != "text" else []
        state["notes"].setText(" ".join(notes))
        state["notes"].setVisible(bool(notes))
        kind = "warning" if view.over else "muted"
        if state["notes"].property("kind") != kind:
            state["notes"].setProperty("kind", kind)
            state["notes"].style().unpolish(state["notes"])
            state["notes"].style().polish(state["notes"])

    def update_preview(self, text):
        """Redraw the sketch for the text as typed (the editor calls this after its checks)."""
        state = self.__dict__.get("_preview")
        if not state or text == state["text"]:
            return
        state["text"] = text
        self.show_sketch(self.make_sketch(state["inputs"], text))
        if state["drawn"] is not None and state["drawn"] != text:
            state["caption"].setText(
                "Drawn before your last change: draw it again to see the text as it is now."
            )

    def exact_preview(self):
        state = self.__dict__.get("_preview")
        if not state or state.get("busy"):
            return
        inputs = state["inputs"]
        seg, fmt = inputs["segment"], inputs["profile"].get("format")
        editor = getattr(self, "line_editor", None)
        text = editor.toPlainText() if editor is not None else state["text"]
        root, signed_in, actor = self.store.root, dict(self.store.account), self.workbench_actor()
        app = EX.FORMATS[fmt]
        state["busy"] = True
        state["button"].setEnabled(False)
        state["caption"].setText("%s is drawing the page…" % app)
        state["caption"].show()
        started = time.monotonic()

        def work():
            wb = W.open_workbench(root, signed_in, actor)
            try:
                overrides = {seg["id"]: text} if text.strip() else {}
                content, profile, _doc, targets = wb.export_targets(seg["document_id"], overrides=overrides)
            finally:
                wb.close()
            data = render_document(content, profile, targets)
            return EX.picture(data, fmt, seg.get("locator") or {}, text or seg["source"])

        def done(png):
            current = self.__dict__.get("_preview")
            if current is not state:
                return  # another line is open now
            state["busy"] = False
            state["button"].setEnabled(True)
            state["drawn"] = text
            image = QPixmap()
            image.loadFromData(png, "PNG")
            shown = image.scaledToWidth(max(200, state["view"].width()), Qt.SmoothTransformation)
            state["picture"].setPixmap(shown)
            state["picture"].show()
            state["caption"].setText("Drawn by %s in %.0f s." % (app, time.monotonic() - started))

        def failed(message):
            if self.__dict__.get("_preview") is not state:
                return
            state["busy"] = False
            state["button"].setEnabled(True)
            state["caption"].setText(str(message))

        self.run_task(work, done, failed)
