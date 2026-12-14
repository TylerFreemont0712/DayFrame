"""Desktop entry point and isolated packaging smoke check."""

import argparse
import faulthandler
import json
import os
import sys
import time
from pathlib import Path
from PySide6.QtCore import QTimer, QLockFile, QEventLoop
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QApplication, QMessageBox
from .data.store import Store
from .ui.window import DayFrame
from .ui.dialogs import AddDialog
from .ui.theme import apply_theme
from .core.palettes import THEME_ORDER
from .integrations import skills as SK
from . import __version__


def data_directory():
    # Retain the established profile identity across the DayFrame rename.
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "TimeManager"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "TimeManager"


# When the window has not responded for this long, where each thread was is written down.
HANG_SECONDS = 20
BEAT_MS = 2000
CRASH_LOG_BYTES = 512_000


def watch_for_hangs(app, data_dir):
    """Keep crash.log in the profile folder: Python's tracebacks of every thread when DayFrame
    crashes, or when the window stops responding for HANG_SECONDS. They hold file and function
    names only, never data. Returns what must stay alive while the app runs, or None."""
    path = data_dir / "crash.log"
    try:
        if path.exists() and path.stat().st_size > CRASH_LOG_BYTES:
            path.replace(data_dir / "crash.old.log")
        log = open(path, "a", encoding="utf-8")
        log.write("\n=== DayFrame %s started %s ===\n" % (__version__, time.strftime("%Y-%m-%d %H:%M:%S")))
        log.flush()
    except OSError:
        return None
    faulthandler.enable(log)

    # Faulthandler's own thread waits without Python, so it writes even when the window is stuck
    # inside Qt. Every beat starts the wait again.
    def beat():
        faulthandler.dump_traceback_later(HANG_SECONDS, file=log)

    timer = QTimer(app)
    timer.timeout.connect(beat)
    timer.start(BEAT_MS)
    beat()
    return log, timer


def smoke_translate(window, grab):
    """Translate in the packaged app (D-130): the workbench's database, Sudachi's dictionary, the
    starter library, the Office readers and writers, the line's preview and the editor's modes
    all depend on packaged files and libraries. Made-up lines only."""
    import io

    import docx
    import openpyxl
    import pptx

    from .translate.learn import align
    from .ui.window import translate, translate_drafts, translate_editor, translate_library
    from .ui.window import translate_fit, translate_modes, translate_review

    words = [u.text for u in align.units("炎の剣を拾った。", "ja")]
    if "剣" not in words:
        raise RuntimeError("Sudachi did not cut Japanese into words: %r" % words)
    window.navigate("Translate")
    wb = window.workbench()
    if wb is None:
        raise RuntimeError("Translate's workbench did not open.")
    project = wb.create_project("Harbor Tale", direction="ja>en")["id"]
    wb.install_starter(project)
    glossary = wb.default_glossary(project)
    wb.add_concept(
        glossary["id"],
        [
            {"lang": "ja", "text": "炎の剣"},
            {"lang": "en", "text": "Flame Sword"},
            {"lang": "en", "text": "Fire Sword", "usage": "forbidden"},
        ],
    )
    deck = pptx.Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[1])
    slide.shapes.title.text = "港町の朝"
    slide.placeholders[1].text = "炎の剣を拾った。"
    page = docx.Document()
    page.add_paragraph("港に朝日が昇る。")
    book = openpyxl.Workbook()
    book.active.append(["key", "ja", "en"])
    book.active.append(["a", "船が出る。", ""])
    files = {
        "script.csv": (
            "key,speaker,ja,en\nch1.001,ミナ,おはよう、ゴロウ。,\nch1.002,ゴロウ,炎の剣を拾った。,\n"
            "ch1.003,ミナ,港に朝日が昇る。,\n"
        ).encode("utf-8")
    }
    for name, made in (("deck.pptx", deck), ("page.docx", page), ("sheet.xlsx", book)):
        data = io.BytesIO()
        made.save(data)
        files[name] = data.getvalue()
    documents = {}
    for name, data in files.items():
        documents[name] = wb.import_bytes(project, data, name)["document"]["id"]
        if not wb.rows(project, document_id=documents[name]):
            raise RuntimeError("Translate read no lines from " + name)
    wb.run_fill(project)
    first = wb.rows(project, document_id=documents["script.csv"])[0]
    wb.approve(first["id"], base_revision=first["revision"], target="Morning, Goro.")
    for name, document in documents.items():
        out, _filename = wb.export_bytes(document)
        if not out or (name[-4:] in ("pptx", "docx", "xlsx") and not out.startswith(b"PK")):
            raise RuntimeError("Translate could not write " + name)

    # An error on the page would open a message box and stall the check: fail it instead.
    errors = []
    modules = (
        translate,
        translate_drafts,
        translate_fit,
        translate_editor,
        translate_library,
        translate_modes,
        translate_review,
    )
    saved = [module.error for module in modules]
    for module in modules:
        module.error = lambda parent, exc: errors.append(str(exc))
    try:

        def show_line(name, index):
            window.draft_reader = None
            window.open_document(documents[name])
            window.select_segment(wb.rows(project, document_id=documents[name])[index]["id"])

        window.set_translate_tab("Jobs")
        grab("native-translate-jobs")
        show_line("script.csv", 1)
        grab("native-translate-editor")
        for mode in ("chips", "align", "box"):
            window.set_translate_mode(mode)
            grab("native-translate-" + mode)
        window.set_translate_mode("text")
        window.set_translate_view("scene")
        grab("native-translate-scene")
        window.set_translate_view("lines")
        show_line("deck.pptx", 1)
        grab("native-translate-slide")
        window.draft_reader = None
        window.open_fit(documents["deck.pptx"])
        grab("native-translate-fit")
        for tab in ("Proposals", "Termbase", "Learn"):
            window.draft_reader = None
            window.set_translate_tab(tab)
            grab("native-translate-" + tab.lower())
    finally:
        for module, function in zip(modules, saved):
            module.error = function
    if errors:
        raise RuntimeError("Translate: " + "; ".join(errors))
    window.draft_reader = None


def main():
    parser = argparse.ArgumentParser(description="DayFrame native desktop")
    parser.add_argument("--data-dir", type=Path, default=data_directory())
    parser.add_argument(
        "--smoke-test",
        action="store_true",
        help="Create isolated example data, capture native screens, then exit.",
    )
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    if args.smoke_test and "--data-dir" not in sys.argv:
        parser.error("--smoke-test requires an explicit, empty --data-dir")
    app = QApplication(sys.argv[:1])
    app.setOrganizationName("DayFrame")
    app.setApplicationName("DayFrame")
    if sys.platform == "win32" and os.environ.get("QT_QPA_PLATFORM") == "offscreen":
        # Qt's offscreen plugin does not enumerate Windows system fonts.
        for name in (
            "segoeui.ttf",
            "segoeuib.ttf",
            "consola.ttf",
            "consolab.ttf",
            "georgia.ttf",
            "georgiab.ttf",
            "trebuc.ttf",
            "trebucbd.ttf",
            "bahnschrift.ttf",
        ):
            font = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / name
            if font.exists():
                QFontDatabase.addApplicationFont(str(font))
    app.setApplicationVersion(__version__)
    args.data_dir.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(args.data_dir / "native-desktop.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(100):
        QMessageBox.information(
            None, "DayFrame", "This workspace is already open in another DayFrame window."
        )
        return 1
    watch = None if args.smoke_test else watch_for_hangs(app, args.data_dir)
    store = Store(args.data_dir)
    if args.smoke_test and store.status()["configured"]:
        parser.error("--smoke-test must use an empty data directory")
    window = DayFrame(store)
    if args.smoke_test:
        store.register("preview", "tyler")
        store.load_examples()
        tracked = next(t for t in store.list("ticket") if t["status"] == "doing")
        store.command("timer.action", {"action": "start", "ticket_id": tracked["id"]})
        window.signed_in()
        window.resize(1280, 800)
        captures = args.screenshots or args.data_dir / "screenshots"
        captures.mkdir(parents=True, exist_ok=True)

        def capture():
            try:
                screens = []

                def grab(name):
                    app.processEvents()
                    settle = QEventLoop()
                    QTimer.singleShot(80, settle.quit)
                    settle.exec()
                    path = captures / (name + ".png")
                    if not window.grab().save(str(path)):
                        raise RuntimeError("Could not save smoke screenshot: " + str(path))
                    screens.append(str(path))

                grab("native-today")
                window.navigate("Calendar")
                grab("native-calendar")
                window.resize(980, 640)
                grab("native-calendar-small")
                window.resize(1280, 800)
                window.navigate("Projects")
                grab("native-kanban")
                selected = next(t for t in window.data["ticket"] if t["status"] == "doing")
                from .ui.views.kanban import TicketList

                lane = next(lane for lane in window.findChildren(TicketList) if lane.status == "review")
                lane.show_preview(selected)
                grab("native-kanban-ghost")
                lane.clear_preview()
                window.change_project_view("Details")
                grab("native-details")
                window.change_project_view("Kanban")
                window.select_ticket(selected["id"])
                grab("native-inspector")
                project = next(p for p in window.data["project"] if p["project_key"] == "WEB")
                window.choose_project(project["id"])
                grab("native-project-map")
                window.map_unsorted_open = True
                window.refresh_page()
                grab("native-unsorted")
                window.map_unsorted_open = False
                window.refresh_page()
                target = next(
                    (rect for section, rect in window.map.regions if section["name"] == "Calendar"), None
                )
                if target:
                    window.map.begin_hover("ticket", selected["id"])
                    window.map.consider_hover("ticket", selected["id"], target.center())
                    hold = QEventLoop()
                    QTimer.singleShot(1600, hold.quit)
                    hold.exec()
                    grab("native-map-ghost")
                    window.map.clear_hover()
                window.select_ticket(selected["id"])
                grab("native-map-inspector")
                window.store.settings({"theme": "light"})
                apply_theme(window.store.settings())
                window.build_shell()
                window.navigate("Today")
                grab("native-light")
                for theme in (
                    "terminal",
                    "studio",
                    "nord",
                    "catppuccin",
                    "editor",
                    "washi",
                    "aurora",
                    "ukiyoe",
                ):
                    window.store.settings({"theme": theme})
                    apply_theme(window.store.settings())
                    window.build_shell()
                    window.navigate("Calendar")
                    grab("native-" + theme)
                # Light variants of the new themes, world clocks and the custom color editor.
                window.store.settings(
                    {
                        "theme": "catppuccin",
                        "themeColors": {"catppuccin": "latte", "editor": "solarized_light"},
                        "worldClocks": ["Europe/London", "America/New_York"],
                    }
                )
                apply_theme(window.store.settings())
                window.build_shell()
                window.navigate("Today")
                grab("native-catppuccin-latte")
                window.store.settings({"theme": "editor"})
                apply_theme(window.store.settings())
                window.build_shell()
                window.navigate("Projects")
                grab("native-editor-solarized-light")
                window.store.settings(
                    {
                        "theme": "nord",
                        "themeColors": {"nord": "custom"},
                        "customColors": {"nord": {"accent": "#d08770", "heading_text": "#ebcb8b"}},
                    }
                )
                apply_theme(window.store.settings())
                window.build_shell()
                window.navigate("Settings")
                window.settings_panel.navigation.setCurrentRow(1)
                window.settings_panel.advanced_toggle.setChecked(True)
                grab("native-settings-custom-colors")
                window.store.settings({"themeColors": {}, "customColors": {}, "worldClocks": []})
                window.store.settings({"theme": "graphite"})
                apply_theme(window.store.settings())
                window.build_shell()
                window.navigate("Today")
                dialog = AddDialog(window, window.data, "event")
                dialog.title.setText("Weekly planning")
                dialog.show()
                app.processEvents()
                dialog_path = captures / "native-event-dialog.png"
                dialog.grab().save(str(dialog_path))
                screens.append(str(dialog_path))
                dialog.reject()
                window.store.command(
                    "project.save", {"id": project["id"], "name": "DayFrame", "project_key": "DAYFR"}
                )
                window.store.command("ticket.save", {"id": selected["id"], "labels": ["bug", "frontend"]})
                calendar_ticket = next(
                    t for t in window.store.list("ticket") if t["title"] == "Build week timeline"
                )
                window.store.command(
                    "ticket.save", {"id": calendar_ticket["id"], "labels": ["feature", "calendar"]}
                )
                window.store.settings({"theme": "studio"})
                apply_theme(window.store.settings())
                window.build_shell()
                window.navigate("Today")
                window.select_ticket(selected["id"])
                grab("native-studio-inspector")
                window.close_inspector()
                grab("native-studio-rows")
                window.navigate("Projects")
                window.choose_project(None)
                grab("native-labels-board")
                # Knowledge: today's note, a ticket's note, its graph, and a search, which needs
                # SQLite's FTS5 trigram tokenizer in the packaged runtime.
                window.navigate("Knowledge")
                grab("native-knowledge-today")
                window.open_ticket_note(selected)
                grab("native-knowledge-ticket")
                window.open_graph()
                grab("native-knowledge-graph")
                window.leave_graph(window.knowledge_graph_center)
                if not window.knowledge_search(selected["title"]):
                    raise RuntimeError("Knowledge search found nothing for a ticket's title.")
                window.close_knowledge()
                # The local AI's built-in skills are packaged files (D-129).
                skills = {s["name"] for s in SK.find(window.skill_folders())}
                if not {"knowledge-notes", "presentations"} <= skills:
                    raise RuntimeError("The built-in skills are missing; found: " + ", ".join(sorted(skills)))
                if window.translate_supported():
                    window.store.settings({"theme": "graphite"})
                    apply_theme(window.store.settings())
                    window.build_shell()
                    smoke_translate(window, grab)
                for theme in ("graphite", "terminal"):
                    window.store.settings({"theme": theme})
                    apply_theme(window.store.settings())
                    window.build_shell()
                    window.navigate("Today")
                    capture = AddDialog(window, window.data, "ticket", project["id"])
                    capture.set_submit_handler(lambda *args: True)
                    capture.title.setText("Refine the calendar interactions")
                    capture.preset.setCurrentIndex(
                        capture.preset.findData("bug" if theme == "terminal" else "feature")
                    )
                    capture.labels.input.setText("frontend")
                    capture.labels.commit_pending()
                    capture.show()
                    app.processEvents()
                    path = captures / ("native-quick-add-" + theme + ".png")
                    capture.grab().save(str(path))
                    screens.append(str(path))
                    if theme == "graphite":
                        # More opens the Add dialog's Advanced tab.
                        capture.more.setChecked(True)
                        capture.preset.setCurrentIndex(capture.preset.findData("feature"))
                        capture.labels.setText("feature, calendar")
                        capture.section.setCurrentIndex(capture.section.count() - 1)
                        app.processEvents()
                        capture.fit_to_contents()
                        app.processEvents()
                        path = captures / "native-quick-add-details.png"
                        capture.grab().save(str(path))
                        screens.append(str(path))
                    capture.reject()
                for theme in THEME_ORDER:
                    for width, height, scale in ((1280, 800, 90), (980, 640, 125)):
                        window.store.settings(
                            {
                                "theme": theme,
                                "textScale": scale,
                                "density": "compact" if width == 1280 else "comfortable",
                            }
                        )
                        apply_theme(window.store.settings())
                        window.build_shell()
                        window.navigate("Settings")
                        window.resize(width, height)
                        for index, (key, *_) in enumerate(window.settings_panel.SECTIONS):
                            window.settings_panel.navigation.setCurrentRow(index)
                            grab("native-settings-" + theme + "-" + key + ("-small" if width == 980 else ""))
                            if window.width() != width:
                                raise RuntimeError("Settings exceeded the requested window width.")
                            if window.settings_panel.pages.currentWidget().horizontalScrollBar().maximum():
                                raise RuntimeError(
                                    "Settings requires horizontal scrolling: " + theme + " / " + key
                                )
                report = {
                    "ok": True,
                    "version": __version__,
                    "runtime": "PySide6 / Qt Widgets",
                    "screenshots": screens,
                    "projects": len(window.data["project"]),
                    "tickets": len(window.data["ticket"]),
                }
                (captures / "smoke-report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
                window.close()
            except Exception:
                import traceback

                (captures / "smoke-error.txt").write_text(traceback.format_exc(), encoding="utf-8")
                app.exit(1)

        QTimer.singleShot(600, capture)
    window.show()
    result = app.exec()
    if watch:
        faulthandler.cancel_dump_traceback_later()
        faulthandler.disable()
        watch[0].close()
    store.close()
    lock.unlock()
    return result


if __name__ == "__main__":
    raise SystemExit(main())
