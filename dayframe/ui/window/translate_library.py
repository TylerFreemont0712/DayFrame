"""Translate page, library tabs (D-133): Termbase, Memory and Rules.

Termbase lists the terms of the chosen project's glossaries, with the starter library, file
import and export, and deletion with a backup. Memory searches the translation memory and the
reference corpora (with their attributions), imports and exports TMX and retires or deletes units.
Rules lists the project's line patterns and tests a rule on the project's lines before saving it.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QLineEdit,
    QListWidget,
    QPlainTextEdit,
    QSpinBox,
    QTreeWidgetItem,
)

from ...translate.errors import TranslateError
from ...translate.workbench.termbase import CATEGORIES
from ..code_dialogs import confirm
from ..widgets import FormDialog, ask_text, button, combo, error, fit_combo_width, label, row
from .translate_review import table

ATTRIBUTIONS = {
    "jlt": "Source: Japanese Law Translation Database System (Ministry of Justice, Japan). Public Data License 1.0.",
    "tatoeba": "Sentences from Tatoeba (https://tatoeba.org), CC BY 2.0 FR.",
}
PAGE = 500


def attribution(name):
    lowered = name.casefold()
    for key, text in ATTRIBUTIONS.items():
        if key in lowered or (key == "jlt" and "ministry of justice" in lowered):
            return text
    return ""


def form_text(concept, lang, usage="preferred"):
    return ", ".join(f["text"] for f in concept["forms"] if f["lang"] == lang and f["usage"] == usage)


def selected_ids(view):
    return [item.data(0, Qt.UserRole) for item in view.selectedItems()]


class TranslateLibrary:
    translate_term_search = ""
    translate_memory_search = ""
    translate_memory_origin = ""

    def library_header(self, *widgets):
        self.work_layout.addWidget(row(label("Project", "muted"), self.project_picker(), *widgets))

    def no_project(self):
        project = self.workbench_project()
        if project is None:
            hint = label(
                "No translation projects yet. Import a job's file on the Jobs tab to start one.", "muted"
            )
            hint.setWordWrap(True)
            self.work_layout.addWidget(hint)
            self.work_layout.addStretch()
        return project

    # Termbase ------------------------------------------------------------------------------------

    def show_translate_termbase(self):
        project = self.no_project()
        if project is None:
            return
        if getattr(self, "translate_term_view", "terms") == "characters":
            self.show_translate_characters(project)
            return
        wb = self.workbench()
        search = QLineEdit(self.translate_term_search)
        search.setPlaceholderText("Find a term (either language, readings and notes)")
        search.setAccessibleName("Find terms")
        search.setClearButtonEnabled(True)
        search.returnPressed.connect(
            lambda: QTimer.singleShot(0, lambda: self.set_term_search(search.text()))
        )
        views = [self.term_view_picker()] if hasattr(self, "term_view_picker") else []
        self.library_header(
            *views, search, None, button("New term…", lambda: self.edit_term(None), "plus", True)
        )
        concepts = wb.search_terms(self.translate_term_search, project=project["id"], limit=PAGE)
        glossaries = {g["id"]: g["name"] for g in wb.list_glossaries(project["id"])}
        count = wb.count_terms(project=project["id"])
        shown = "%d terms" % count if not self.translate_term_search else "%d found" % len(concepts)
        if len(concepts) >= PAGE:
            shown += " (the first %d shown; search to narrow them)" % PAGE
        self.work_layout.addWidget(label(shown, "muted"))
        listing = table(("Japanese", "English", "Category", "Glossary", "Notes"), 4)
        listing.setAccessibleName("Terms")
        listing.setSelectionMode(QAbstractItemView.ExtendedSelection)
        for c in concepts:
            english = form_text(c, "en") or ("(keep as is)" if c["dnt"] else "")
            item = QTreeWidgetItem(
                [
                    form_text(c, "ja"),
                    english,
                    c["category"],
                    glossaries.get(c["glossary_id"], ""),
                    c["notes"] or "",
                ]
            )
            avoid = form_text(c, "en", "forbidden")
            if avoid:
                item.setToolTip(1, "Not: " + avoid)
            if c["status"] != "approved":
                item.setToolTip(0, c["status"])
            item.setData(0, Qt.UserRole, c["id"])
            listing.addTopLevelItem(item)
        listing.itemDoubleClicked.connect(lambda item, _c: self.edit_term(item.data(0, Qt.UserRole)))
        self.work_layout.addWidget(listing, 1)
        self.work_layout.addWidget(
            row(
                button("Edit…", lambda: self.edit_selected_term(listing), "edit"),
                button("Delete…", lambda: self.delete_terms(selected_ids(listing)), "trash"),
                None,
                button("Starter library…", self.starter_library, "book"),
                button("Import terms…", self.import_terms, "file-import"),
                button("Export…", self.export_terms, "file-export"),
            )
        )

    def set_term_search(self, text):
        self.translate_term_search = text.strip()
        self.refresh_page()

    def edit_selected_term(self, listing):
        ids = selected_ids(listing)
        if ids:
            self.edit_term(ids[0])

    def edit_term(self, concept_id):
        wb = self.workbench()
        project = self.workbench_project()
        concept = wb.get_concept(concept_id) if concept_id else None
        dialog = FormDialog(self, "Edit term" if concept else "New term")
        form = QFormLayout()
        japanese = QLineEdit(form_text(concept, "ja") if concept else "")
        english = QLineEdit(form_text(concept, "en") if concept else "")
        avoid = QLineEdit(form_text(concept, "en", "forbidden") if concept else "")
        avoid.setPlaceholderText("Translations not to use, separated by commas")
        category = combo([(c, c) for c in CATEGORIES], concept["category"] if concept else "general")
        keep = QCheckBox("Keep it as it is (do not translate)")
        keep.setChecked(bool(concept and concept["dnt"]))
        notes = QLineEdit((concept or {}).get("notes") or "")
        for name, widget in (
            ("Japanese", japanese),
            ("English", english),
            ("Not", avoid),
            ("Category", category),
            ("", keep),
            ("Notes", notes),
        ):
            widget.setAccessibleName(name or "Do not translate")
            form.addRow(name, widget)
        dialog.layout.addLayout(form)
        dialog.finish_form()
        if dialog.exec() != QDialog.Accepted:
            return
        forms = []
        for lang, text, usage in (("ja", japanese.text(), "preferred"), ("en", english.text(), "preferred")):
            forms += [{"lang": lang, "text": t.strip(), "usage": usage} for t in text.split(",") if t.strip()]
        forms += [
            {"lang": "en", "text": t.strip(), "usage": "forbidden"}
            for t in avoid.text().split(",")
            if t.strip()
        ]
        fields = {
            "category": category.currentData(),
            "dnt": keep.isChecked(),
            "notes": notes.text().strip() or None,
        }
        try:
            if concept:
                wb.update_concept(concept_id, base_revision=concept["revision"], forms=forms, **fields)
            else:
                wb.add_concept(wb.default_glossary(project["id"])["id"], forms, **fields)
        except TranslateError as exc:
            error(self, exc)
            return
        self.toast.setText("Term saved")
        self.refresh_page()

    def delete_terms(self, concept_ids):
        if not concept_ids or not confirm(
            self,
            "Delete terms",
            "Delete %d term%s with their history? The translation database is backed up first."
            % (len(concept_ids), "" if len(concept_ids) == 1 else "s"),
            action="Delete",
        ):
            return
        try:
            report = self.workbench().delete_concepts(concept_ids)
        except TranslateError as exc:
            error(self, exc)
            return
        self.toast.setText(
            "Deleted %d terms. Backup: %s" % (report["counts"].get("terms", 0), report["backup"])
        )
        self.refresh_page()

    def starter_library(self):
        wb = self.workbench()
        project = self.workbench_project()
        packs = wb.starter_packs(project["id"])
        dialog = FormDialog(self, "Starter library")
        intro = label(
            "Common terms, phrases and patterns to start a project with. Installing adds only what the "
            "project does not have yet; your own entries are never changed.",
            "muted",
        )
        intro.setWordWrap(True)
        dialog.layout.addWidget(intro)
        checks = []
        for p in packs:
            text = "%s (%d of %d) · %s" % (p["title"], p["present"], p["entries"], p["kit"])
            check = QCheckBox(text)
            check.setToolTip(p["description"])
            check.setChecked(False)
            check.setEnabled(not p["installed"])
            if p["installed"]:
                check.setText(text + " · installed")
            checks.append((p["id"], check))
            dialog.layout.addWidget(check)
        dialog.finish_form()
        if dialog.exec() != QDialog.Accepted:
            return
        chosen = [pid for pid, check in checks if check.isChecked()]
        if not chosen:
            return
        self.workbench_task(
            "starter",
            "Installing the starter library…",
            lambda: (
                lambda wb: wb.install_starter(project["id"], packs=chosen),
                lambda result: self.toast.setText("Starter library installed."),
            ),
        )

    def import_terms(self):
        wb = self.workbench()
        project = self.workbench_project()
        path, _ = QFileDialog.getOpenFileName(
            self, "Import terms", "", "Term lists (*.xlsx *.csv *.tsv *.txt);;All files (*)"
        )
        if not path:
            return
        glossary = wb.default_glossary(project["id"])["id"]
        try:
            result = wb.import_terms_file(glossary, path)
        except TranslateError as exc:
            error(
                self, "%s\n\nThe first row should name the columns, for example Japanese and English." % exc
            )
            return
        message = "Imported terms: %d new, %d updated, %d skipped" % (
            result["created"], result["updated"], result["skipped"],
        )  # fmt: skip
        if result["errors"]:
            message += ", %d rows could not be read" % len(result["errors"])
        self.toast.setText(message)
        self.refresh_page()

    def export_terms(self):
        wb = self.workbench()
        project = self.workbench_project()
        path, _ = QFileDialog.getSaveFileName(
            self, "Export terms", project["name"] + " terms.xlsx", "Excel workbook (*.xlsx);;CSV (*.csv)"
        )
        if not path:
            return
        try:
            count = wb.export_terms_file(path, project=project["id"])
        except TranslateError as exc:
            error(self, exc)
            return
        self.toast.setText("Exported %s terms to %s" % (count, Path(path).name))

    # Memory --------------------------------------------------------------------------------------

    def show_translate_memory(self):
        project = self.no_project()
        if project is None:
            return
        wb = self.workbench()
        search = QLineEdit(self.translate_memory_search)
        search.setPlaceholderText("Find in the memory (either language)")
        search.setAccessibleName("Find in memory")
        search.setClearButtonEnabled(True)
        search.returnPressed.connect(
            lambda: QTimer.singleShot(0, lambda: self.set_memory_search(search.text()))
        )
        which = combo(
            [("", "Everything"), ("work", "Your work"), ("reference", "Reference corpora")],
            self.translate_memory_origin,
        )
        which.setAccessibleName("Show memory")
        fit_combo_width(which)
        which.currentIndexChanged.connect(
            lambda: QTimer.singleShot(0, lambda: self.set_memory_origin(which.currentData()))
        )
        self.library_header(search, which, None, button("Add a pair…", self.add_memory_pair, "plus", True))
        units = wb.tm_search(
            self.translate_memory_search,
            project=project["id"],
            origin=self.translate_memory_origin or None,
            limit=PAGE,
        )
        total = wb.tm_count(project["id"])
        shown = (
            "%d units in the memory" % total if not self.translate_memory_search else "%d found" % len(units)
        )
        if len(units) >= PAGE:
            shown += " (the newest %d shown)" % PAGE
        self.work_layout.addWidget(label(shown, "muted"))
        listing = table(("Japanese", "English", "From", "Added"), 1)
        listing.setAccessibleName("Memory")
        listing.setSelectionMode(QAbstractItemView.ExtendedSelection)
        for u in units:
            item = QTreeWidgetItem(
                [
                    " ".join(u["ja_text"].split())[:200],
                    " ".join(u["en_text"].split())[:200],
                    u["origin"],
                    str(u["created_at"])[:10],
                ]
            )
            item.setToolTip(0, u["ja_text"])
            item.setToolTip(1, u["en_text"])
            note = attribution(u["origin"])
            if note:
                item.setToolTip(2, note)
            item.setData(0, Qt.UserRole, u["id"])
            listing.addTopLevelItem(item)
        self.work_layout.addWidget(listing, 1)
        corpora = [c for c in wb.list_corpora() if c["active"] or c["retired"]]
        if corpora:
            lines = []
            for c in corpora:
                line = "%s: %d %s" % (
                    c["name"],
                    c["active"],
                    "entries" if c["kind"] == "glossary" else "units",
                )
                credit = attribution(c["name"])
                lines.append(line + (" · " + credit if credit else ""))
            credits = label("Reference corpora · " + " · ".join(lines), "muted")
            credits.setWordWrap(True)
            credits.setTextInteractionFlags(Qt.TextSelectableByMouse)
            self.work_layout.addWidget(credits)
        self.work_layout.addWidget(
            row(
                button("Retire", lambda: self.retire_memory(selected_ids(listing)), "archive"),
                button("Delete…", lambda: self.delete_memory(selected_ids(listing)), "trash"),
                None,
                button("Import a corpus…", self.import_corpus, "book"),
                button("Import TMX…", self.import_tmx, "file-import"),
                button("Export TMX…", self.export_tmx, "file-export"),
            )
        )

    def set_memory_search(self, text):
        self.translate_memory_search = text.strip()
        self.refresh_page()

    def set_memory_origin(self, origin):
        self.translate_memory_origin = origin or ""
        self.refresh_page()

    def add_memory_pair(self):
        project = self.workbench_project()
        dialog = FormDialog(self, "Add to the memory")
        form = QFormLayout()
        japanese = QPlainTextEdit()
        english = QPlainTextEdit()
        for name, widget in (("Japanese", japanese), ("English", english)):
            widget.setAccessibleName(name)
            widget.setMaximumHeight(90)
            form.addRow(name, widget)
        dialog.layout.addLayout(form)
        dialog.finish_form()
        if dialog.exec() != QDialog.Accepted:
            return
        try:
            self.workbench().tm_add(
                project["id"], japanese.toPlainText().strip(), english.toPlainText().strip()
            )
        except TranslateError as exc:
            error(self, exc)
            return
        self.toast.setText("Added to the memory")
        self.refresh_page()

    def retire_memory(self, unit_ids):
        wb = self.workbench()
        for unit_id in unit_ids:
            try:
                wb.tm_retire(unit_id, reason="retired on the Memory tab")
            except TranslateError as exc:
                error(self, exc)
                break
        if unit_ids:
            self.toast.setText("Retired %d units; they are no longer offered." % len(unit_ids))
            self.refresh_page()

    def delete_memory(self, unit_ids):
        if not unit_ids or not confirm(
            self,
            "Delete from the memory",
            "Delete %d unit%s for good? The translation database is backed up first."
            % (len(unit_ids), "" if len(unit_ids) == 1 else "s"),
            action="Delete",
        ):
            return
        try:
            removed = self.workbench().tm_delete(unit_ids)
        except TranslateError as exc:
            error(self, exc)
            return
        self.toast.setText("Deleted %d units; the database was backed up first." % removed)
        self.refresh_page()

    def import_tmx(self):
        project = self.workbench_project()
        path, _ = QFileDialog.getOpenFileName(self, "Import TMX", "", "TMX (*.tmx);;All files (*)")
        if not path:
            return
        self.workbench_task(
            "tmx",
            "Importing " + Path(path).name + "…",
            lambda: (
                lambda wb: wb.import_tmx(path, project["id"]),
                lambda r: self.toast.setText("TMX imported: %s" % r),
            ),
        )

    def export_tmx(self):
        project = self.workbench_project()
        path, _ = QFileDialog.getSaveFileName(self, "Export TMX", project["name"] + ".tmx", "TMX (*.tmx)")
        if path:
            count = self.workbench().export_tmx(path, project["id"])
            self.toast.setText("Exported %d units to %s" % (count, Path(path).name))

    def import_corpus(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Import a reference corpus", "", "Corpora (*.tmx *.tsv *.csv *.xml);;All files (*)"
        )
        if not path:
            return
        name = ask_text(
            self,
            "Corpus name",
            "A short name for it (lowercase letters, digits, dots and dashes), such as tatoeba or jlt:",
            Path(path).stem.lower()[:30],
        )
        if not name:
            return

        def done(result):
            self.toast.setText("Corpus %s imported." % name)

        self.workbench_task(
            "corpus", "Importing the corpus…", lambda: (lambda wb: wb.import_corpus(path, name=name), done)
        )

    # Rules ---------------------------------------------------------------------------------------

    def show_translate_rules(self):
        project = self.no_project()
        if project is None:
            return
        wb = self.workbench()
        self.library_header(None, button("New rule…", lambda: self.edit_rule(None), "plus", True))
        about = label(
            "A rule fills lines that follow a pattern, such as “Obtained {item} x{n}.”. Slots take their "
            "words from the termbase. Rules only fill lines that have no translation yet.",
            "muted",
        )
        about.setWordWrap(True)
        self.work_layout.addWidget(about)
        listing = table(("Name", "Direction", "Pattern", "Becomes", "Active"), 2)
        listing.setAccessibleName("Rules")
        for r in wb.list_rules(project["id"]):
            item = QTreeWidgetItem(
                [
                    r["name"],
                    r["direction"],
                    r["source_regex"],
                    r["target_template"],
                    "yes" if r["active"] else "no",
                ]
            )
            item.setData(0, Qt.UserRole, r["id"])
            listing.addTopLevelItem(item)
        listing.itemDoubleClicked.connect(lambda item, _c: self.edit_rule(item.data(0, Qt.UserRole)))
        self.work_layout.addWidget(listing, 1)
        self.work_layout.addWidget(
            row(
                button(
                    "Edit…",
                    lambda: selected_ids(listing) and self.edit_rule(selected_ids(listing)[0]),
                    "edit",
                ),
                button("Delete", lambda: self.delete_rules(selected_ids(listing)), "trash"),
                None,
            )
        )

    def edit_rule(self, rule_id):
        wb = self.workbench()
        project = self.workbench_project()
        rule = wb.get_rule(rule_id) if rule_id else None
        dialog = FormDialog(self, "Edit rule" if rule else "New rule")
        dialog.resize(620, 520)
        form = QFormLayout()
        name = QLineEdit((rule or {}).get("name", ""))
        direction = combo(
            [("ja>en", "Japanese → English"), ("en>ja", "English → Japanese")],
            (rule or {}).get("direction", "ja>en"),
        )
        direction.setEnabled(rule is None)
        pattern = QLineEdit((rule or {}).get("source_regex", ""))
        pattern.setPlaceholderText(r"(?P<item>.+)を(?P<n>\d+)個手に入れた。")
        becomes = QLineEdit((rule or {}).get("target_template", ""))
        becomes.setPlaceholderText("Obtained {item} x{n}.")
        slots = QLineEdit(", ".join("%s=%s" % kv for kv in ((rule or {}).get("slots") or {}).items()))
        slots.setPlaceholderText("item=termbase, n=number")
        priority = QSpinBox()
        priority.setRange(-1000, 1000)
        priority.setValue(int((rule or {}).get("priority") or 0))
        active = QCheckBox("Use this rule when filling")
        active.setChecked(bool((rule or {"active": True})["active"]))
        for text, widget in (
            ("Name", name), ("Direction", direction), ("Pattern", pattern), ("Becomes", becomes),
            ("Slots", slots), ("Priority", priority), ("", active),
        ):  # fmt: skip
            widget.setAccessibleName(text or "Active")
            form.addRow(text, widget)
        dialog.layout.addLayout(form)
        results = QListWidget()
        results.setAccessibleName("Test results")
        dialog.layout.addWidget(results, 1)

        def parsed_slots():
            out = {}
            for part in slots.text().split(","):
                if "=" in part:
                    key, value = (x.strip() for x in part.split("=", 1))
                    out[key] = value
            return out

        def test():
            results.clear()
            try:
                hits = wb.test_rule(
                    project["id"], direction=direction.currentData(), source_regex=pattern.text(),
                    target_template=becomes.text(), slots=parsed_slots(), limit=30,
                )  # fmt: skip
            except TranslateError as exc:
                results.addItem(str(exc))
                return
            if not hits:
                results.addItem("No line of this project matches.")
            for h in hits:
                results.addItem("%s  →  %s" % (h["source"], h["target"] or "(no match)"))

        dialog.layout.addWidget(row(button("Test on the project's lines", test, "vial"), None))
        dialog.finish_form()
        if dialog.exec() != QDialog.Accepted:
            return
        values = {
            "name": name.text().strip(), "source_regex": pattern.text(), "target_template": becomes.text(),
            "slots": parsed_slots(), "priority": priority.value(), "active": active.isChecked(),
        }  # fmt: skip
        try:
            if rule:
                wb.update_rule(rule_id, base_revision=rule["revision"], **values)
            else:
                wb.create_rule(project["id"], direction=direction.currentData(), **values)
        except TranslateError as exc:
            error(self, exc)
            return
        self.toast.setText("Rule saved")
        self.refresh_page()

    def delete_rules(self, rule_ids):
        if not rule_ids or not confirm(
            self,
            "Delete rules",
            "Delete %d rule%s?" % (len(rule_ids), "" if len(rule_ids) == 1 else "s"),
            action="Delete",
        ):
            return
        wb = self.workbench()
        for rule_id in rule_ids:
            try:
                wb.delete_rule(rule_id)
            except TranslateError as exc:
                error(self, exc)
                break
        self.refresh_page()
