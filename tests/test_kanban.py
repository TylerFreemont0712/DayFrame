"""Kanban interactions keep previews separate from persisted ticket changes."""

import time
import unittest
from datetime import date, timedelta
import uuid
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QEvent, Qt, QMimeData, QPoint, QPointF, QRect
from PySide6.QtGui import (
    QDragEnterEvent,
    QDragMoveEvent,
    QDragLeaveEvent,
    QDropEvent,
    QImage,
    QPainter,
    QColor,
)
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QStyleOptionViewItem

from dayframe.core import domain as D, planning as P
from dayframe.ui.dialogs import AddDialog
from dayframe.data.store import Store
from dayframe.ui.window import DayFrame
from dayframe.ui.views.kanban import TicketList
from dayframe.ui.dragdrop import TICKET_MIME
from dayframe.ui.views.kanban import project_color
from dayframe.ui.theme import apply_theme, CURRENT

APP = QApplication.instance() or QApplication([])


class KanbanTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(Path("build/test-data") / uuid.uuid4().hex)
        self.store.register("kanban", "tyler")
        self.project = self.store.command(
            "project.save", {"id": "kanban-project", "name": "Calendar", "project_key": "CAL"}
        )
        self.window = None

    # Delete windows rather than only closing them: unittest keeps finished tests (and their
    # windows) alive, and without an event loop deleteLater() needs an explicit flush.
    def tearDown(self):
        if self.window:
            self.window.close()
            self.window.deleteLater()
            self.window = None
        APP.processEvents()
        APP.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.store.close()

    def ticket(self, **fields):
        return self.store.command(
            "ticket.save", {"project_id": self.project["id"], "title": "Calendar ticket", **fields}
        )

    def board(self):
        self.window = DayFrame(self.store)
        self.window.show()
        self.window.navigate("Projects")
        APP.processEvents()
        return {lane.status: lane for lane in self.window.findChildren(TicketList)}

    def test_existing_stages_keep_their_ids_and_use_new_names_in_each_view(self):
        tickets = [self.ticket(status=status) for status in D.STATUSES]
        root = self.store.root
        self.store.close()
        self.store = Store(root)
        self.assertTrue(self.store.restore_session())
        lanes = self.board()
        names = ["Not Started", "In Progress", "Processed", "Review", "Complete"]
        for status, name, ticket in zip(D.STATUSES, names, tickets):
            self.assertEqual(self.store.read("ticket", ticket["id"])["status"], status)
            self.assertEqual(lanes[status].item(0).data(Qt.UserRole), ticket["id"])
            self.assertTrue(any(label.text() == name for label in self.window.workspace.findChildren(QLabel)))
        dialog = AddDialog(self.window, self.store.snapshot(), "ticket", self.project["id"])
        try:
            self.assertEqual([dialog.status.itemText(i) for i in range(dialog.status.count())], names)
        finally:
            dialog.close()
        self.window.select_ticket(tickets[1]["id"])
        status = next(
            b for b in self.window.inspector.findChildren(QPushButton) if b.objectName() == "statusButton"
        )
        self.assertEqual(status.text(), "In Progress")
        self.assertEqual([a.text() for a in status.menu().actions()], names)
        self.window.complete_ticket(tickets[1])
        self.assertEqual(self.store.read("ticket", tickets[1]["id"])["status"], "done")
        self.window.undo()
        self.assertEqual(self.store.read("ticket", tickets[1]["id"])["status"], "ready")

    def test_complete_lane_folds_tickets_finished_over_a_day_ago(self):
        now = int(time.time() * 1000)
        self.assertTrue(D.recently_done({"status": "done", "completed_at": now - 3600_000}, now))
        self.assertFalse(D.recently_done({"status": "done", "completed_at": now - 25 * 3600_000}, now))
        self.assertFalse(D.recently_done({"status": "done", "completed_at": 0}, now))
        self.assertFalse(D.recently_done({"status": "doing", "completed_at": now}, now))
        fresh = self.ticket(title="Finished this morning", status="done")
        old = self.ticket(title="Finished last week", status="done", completed_at=now - 3 * 24 * 3600_000)

        def lane_ids():
            APP.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            done = next(lane for lane in self.window.findChildren(TicketList) if lane.status == "done")
            return [done.item(i).data(Qt.UserRole) for i in range(done.count())]

        def badge():
            return next(
                b for b in self.window.workspace.findChildren(QPushButton) if b.objectName() == "olderTickets"
            )

        self.board()
        self.assertEqual(lane_ids(), [fresh["id"]])
        self.assertEqual(badge().text(), "1 older ticket")
        badge().click()
        APP.processEvents()
        self.assertEqual(set(lane_ids()), {fresh["id"], old["id"]})
        self.assertEqual(badge().text(), "Hide older tickets")
        badge().click()
        APP.processEvents()
        self.assertEqual(lane_ids(), [fresh["id"]])

    def test_every_stage_has_its_own_symbol_on_lanes_menus_and_choices(self):
        from dayframe.ui.status import status_color, status_pixmap

        images = [status_pixmap(status).toImage() for status in D.STATUSES]
        for index, image in enumerate(images):
            self.assertFalse(image.isNull())
            self.assertTrue(all(image != other for other in images[index + 1 :]), D.STATUSES[index])
        # Shape carries the meaning; color only reinforces it, so each stage has its own too.
        self.assertEqual(len({status_color(status).name() for status in D.STATUSES}), len(D.STATUSES))
        ticket = self.ticket(status="review")
        self.board()
        glyphs = [w.accessibleName() for w in self.window.workspace.findChildren(QLabel) if w.pixmap()]
        for status in D.STATUSES:
            self.assertIn(D.STATUS_NAMES[status], glyphs)
        self.window.select_ticket(ticket["id"])
        status = next(
            b for b in self.window.inspector.findChildren(QPushButton) if b.objectName() == "statusButton"
        )
        self.assertFalse(status.icon().isNull())
        self.assertTrue(all(not action.icon().isNull() for action in status.menu().actions()))
        dialog = AddDialog(self.window, self.store.snapshot(), "ticket", self.project["id"])
        try:
            self.assertTrue(all(not dialog.status.itemIcon(i).isNull() for i in range(dialog.status.count())))
        finally:
            dialog.close()

    def test_home_in_progress_group_follows_the_renamed_stage_and_active_timer(self):
        working = self.ticket(title="Working", status="ready")
        processed = self.ticket(title="Processed work", status="doing")
        self.ticket(title="Finished", status="done")
        day = D.day_key(self.store.settings()["timezone"])
        groups = dict(P.home_groups(self.store.snapshot(), day))
        self.assertEqual([t["id"] for t in groups["In Progress"]], [working["id"]])
        self.store.command("timer.action", {"action": "start", "ticket_id": processed["id"]})
        groups = dict(P.home_groups(self.store.snapshot(), day))
        self.assertEqual([t["id"] for t in groups["In Progress"]], [processed["id"], working["id"]])
        self.assertFalse(any(t["status"] == "done" for group in groups.values() for t in group))

    def mime(self, ticket_id):
        mime = QMimeData()
        mime.setData(TICKET_MIME, ticket_id.encode())
        return mime

    def enter(self, lane, mime):
        event = QDragEnterEvent(QPoint(20, 20), Qt.MoveAction, mime, Qt.LeftButton, Qt.NoModifier)
        APP.sendEvent(lane.viewport(), event)
        return event

    def drop(self, lane, mime):
        event = QDropEvent(QPointF(20, 20), Qt.MoveAction, mime, Qt.LeftButton, Qt.NoModifier)
        APP.sendEvent(lane.viewport(), event)
        APP.processEvents()
        return event

    def test_preview_is_immediate_follows_the_destination_and_only_drop_changes_data(self):
        first = self.ticket(title="Already in progress", status="ready")
        ticket = self.ticket(title="Move this", due_date="2026-12-05", labels=["bug"])
        last = self.ticket(title="Also in progress", status="ready")
        lanes = self.board()
        before = self.store.snapshot()["pending"]
        mime = self.mime(ticket["id"])
        self.assertTrue(self.enter(lanes["ready"], mime).isAccepted())
        preview = lanes["ready"].preview_item
        self.assertIsNotNone(preview)
        self.assertEqual(lanes["ready"].row(preview), 1)
        self.assertIn("In Progress", preview.text())
        move = QDragMoveEvent(QPoint(24, 55), Qt.MoveAction, mime, Qt.LeftButton, Qt.NoModifier)
        APP.sendEvent(lanes["ready"].viewport(), move)
        self.assertIs(lanes["ready"].preview_item, preview)
        self.assertEqual(self.store.snapshot()["pending"], before)
        self.assertEqual(self.store.read("ticket", ticket["id"])["status"], "inbox")
        self.enter(lanes["review"], mime)
        self.assertIsNone(lanes["ready"].preview_item)
        self.assertIsNotNone(lanes["review"].preview_item)
        self.assertTrue(self.drop(lanes["review"], mime).isAccepted())
        saved = self.store.read("ticket", ticket["id"])
        self.assertEqual(saved["status"], "review")
        self.assertEqual(saved["due_date"], ticket["due_date"])
        self.assertEqual(saved["labels"], ["bug"])
        self.assertFalse(any(lane.preview_item for lane in self.window.findChildren(TicketList)))
        self.window.undo()
        self.assertEqual(self.store.read("ticket", ticket["id"])["status"], "inbox")
        self.assertEqual(self.store.read("ticket", first["id"])["status"], "ready")
        self.assertEqual(self.store.read("ticket", last["id"])["status"], "ready")

    def test_leaving_or_cancelling_a_drag_removes_the_preview_without_writes(self):
        ticket = self.ticket()
        lanes = self.board()
        before = self.store.snapshot()["pending"]
        mime = self.mime(ticket["id"])
        self.enter(lanes["ready"], mime)
        APP.sendEvent(lanes["ready"].viewport(), QDragLeaveEvent())
        self.assertIsNone(lanes["ready"].preview_item)
        self.assertEqual(lanes["ready"].count(), 0)
        lanes["inbox"].setCurrentRow(0)
        with patch("dayframe.ui.views.kanban.QDrag") as drag:
            drag.return_value.exec.side_effect = lambda action: self.enter(lanes["review"], mime)
            lanes["inbox"].startDrag(Qt.MoveAction)
        self.assertIsNone(lanes["review"].preview_item)
        self.assertEqual(self.store.snapshot()["pending"], before)

    def test_same_column_drop_preserves_the_previous_undo_and_does_not_save(self):
        ticket = self.ticket()
        lanes = self.board()
        previous_undo = lambda: None
        self.window.undo_action = previous_undo
        before = self.store.snapshot()["pending"]
        mime = self.mime(ticket["id"])
        self.enter(lanes["inbox"], mime)
        self.assertIsNone(lanes["inbox"].preview_item)
        self.assertTrue(self.drop(lanes["inbox"], mime).isAccepted())
        self.assertIs(self.window.undo_action, previous_undo)
        self.assertEqual(self.store.snapshot()["pending"], before)

    def test_invalid_or_archived_ticket_drags_are_ignored(self):
        archived = self.ticket(archived=1)
        lanes = self.board()
        invalid = [self.mime("unknown-ticket"), self.mime(archived["id"]), QMimeData(), QMimeData()]
        invalid[-2].setText("Unrelated text")
        invalid[-1].setData(TICKET_MIME, b"\xff")
        before = self.store.snapshot()["pending"]
        for mime in invalid:
            self.assertFalse(self.enter(lanes["ready"], mime).isAccepted())
            self.assertIsNone(lanes["ready"].preview_item)
        self.assertEqual(self.store.snapshot()["pending"], before)

    def test_failed_drop_clears_preview_and_preserves_the_previous_undo(self):
        ticket = self.ticket()
        lanes = self.board()
        previous_undo = lambda: None
        self.window.undo_action = previous_undo
        mime = self.mime(ticket["id"])
        self.enter(lanes["ready"], mime)
        with patch.object(self.window, "execute", return_value=None):
            self.assertFalse(self.drop(lanes["ready"], mime).isAccepted())
        self.assertIsNone(lanes["ready"].preview_item)
        self.assertIs(self.window.undo_action, previous_undo)
        self.assertEqual(self.store.read("ticket", ticket["id"])["status"], "inbox")

    def test_project_color_only_changes_the_prefix_and_has_contrast_in_each_theme(self):
        ticket = self.ticket()
        other = self.store.command(
            "project.save", {"id": "other-project", "name": "Calendar", "project_key": "CAL"}
        )
        lanes = self.board()
        lane = lanes["inbox"]
        item = lane.item(0)
        option = QStyleOptionViewItem()
        option.rect = QRect(0, 0, 240, 105)

        def render(project_id):
            item.setData(Qt.UserRole + 1, {**ticket, "project_id": project_id})
            image = QImage(240, 105, QImage.Format_ARGB32)
            image.fill(QColor(CURRENT["panel"]))
            painter = QPainter(image)
            lane.itemDelegate().paint(painter, option, lane.model().index(0, 0))
            painter.end()
            return image

        def luminance(rgb):
            values = [v / 255 for v in rgb]
            linear = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in values]
            return sum(v * w for v, w in zip(linear, (0.2126, 0.7152, 0.0722)))

        for theme in ("graphite", "terminal", "light", "studio"):
            apply_theme({"theme": theme})
            first, second = render(self.project["id"]), render(other["id"])
            self.assertNotEqual(first, second, theme)
            changed = [
                (x, y) for y in range(105) for x in range(240) if first.pixel(x, y) != second.pixel(x, y)
            ]
            self.assertTrue(all(9 <= x < 65 and 6 <= y < 26 for x, y in changed), theme)
            for project_id in (self.project["id"], other["id"]):
                color = project_color(project_id)
                foreground = (color.red(), color.green(), color.blue())
                base = QColor(CURRENT["raised"])
                background = tuple(
                    f * 35 / 255 + b * 220 / 255
                    for f, b in zip(foreground, (base.red(), base.green(), base.blue()))
                )
                a, b = sorted((luminance(foreground), luminance(background)))
                self.assertGreaterEqual((b + 0.05) / (a + 0.05), 4.5, (theme, project_id))
        item.setData(Qt.UserRole + 1, ticket)

    def test_project_hue_survives_rename_and_restart(self):
        before = project_color(self.project["id"]).hue()
        self.store.command(
            "project.save", {"id": self.project["id"], "name": "Renamed project", "project_key": "NEWPRO"}
        )
        root = self.store.root
        self.store.close()
        self.store = Store(root)
        self.assertTrue(self.store.restore_session())
        saved = self.store.read("project", self.project["id"])
        self.assertEqual(project_color(saved["id"]).hue(), before)
        self.assertEqual(saved["project_key"], "NEWPRO")

    def test_column_headers_fit_at_small_window_size_with_larger_text(self):
        self.ticket()
        self.board()
        for theme in ("graphite", "terminal", "light", "studio"):
            apply_theme({"theme": theme, "textScale": 125})
            self.window.build_shell()
            self.window.navigate("Projects")
            self.window.resize(980, 640)
            APP.processEvents()
            headers = [
                label
                for label in self.window.workspace.findChildren(QLabel)
                if label.text() in D.STATUS_NAMES.values()
            ]
            self.assertEqual(len(headers), 5)
            for header in headers:
                self.assertGreaterEqual(
                    header.width(),
                    header.fontMetrics().horizontalAdvance(header.text()),
                    (theme, header.text()),
                )

    def test_long_titles_do_not_paint_over_the_project_badge_or_metadata(self):
        ticket = self.ticket(title="Calendar 🗓️ work with a long description that needs more than two lines")
        lanes = self.board()
        lane, option = lanes["inbox"], QStyleOptionViewItem()
        item = lane.item(0)
        option.rect = QRect(0, 0, 180, 105)
        for theme in ("graphite", "terminal", "light", "studio"):
            apply_theme({"theme": theme, "textScale": 125})
            images = []
            for title in ("", ticket["title"]):
                item.setData(Qt.UserRole + 1, {**ticket, "title": title})
                image = QImage(180, 105, QImage.Format_ARGB32)
                image.fill(QColor(CURRENT["panel"]))
                painter = QPainter(image)
                lane.itemDelegate().paint(painter, option, lane.model().index(0, 0))
                painter.end()
                images.append(image)
            self.assertNotEqual(images[0], images[1], theme)
            self.assertEqual(images[0].copy(0, 60, 180, 45), images[1].copy(0, 60, 180, 45), theme)
        item.setData(Qt.UserRole + 1, ticket)

    def test_click_shows_the_inspector_and_double_click_opens_the_details_page(self):
        ticket = self.ticket(title="Open me")
        lanes = self.board()
        item = lanes["inbox"].item(0)
        lanes["inbox"].itemClicked.emit(item)
        APP.processEvents()
        self.assertEqual(self.window.selected, ticket["id"])
        self.assertEqual(self.window.page, "Projects")
        lanes["inbox"].itemDoubleClicked.emit(item)
        APP.processEvents()
        self.assertEqual(self.window.page, "Tickets")
        self.assertEqual((self.window.tickets_view, self.window.tickets_ticket), ("Details", ticket["id"]))

    def test_cards_grow_with_the_text_size_instead_of_overlapping(self):
        from PySide6.QtGui import QFontMetrics
        from dayframe.ui.views.kanban import card_font, card_rows

        ticket = self.ticket(labels=["bug"], due_date="2026-12-31")
        try:
            heights = []
            for scale in (75, 140):
                apply_theme({"theme": "graphite", "textScale": scale})
                rows = card_rows(ticket, QFontMetrics(card_font()))
                line = QFontMetrics(card_font()).height()
                order = [rows[k] for k in ("key", "title", "project", "labels", "figures", "due")]
                self.assertEqual(order, sorted(order))
                for upper, lower in zip(order, order[1:]):
                    self.assertGreaterEqual(lower - upper, line)
                heights.append(rows["height"])
            self.assertGreater(heights[1], heights[0])
        finally:
            apply_theme({"theme": "graphite"})


class CardSizeTests(unittest.TestCase):
    def test_a_short_title_takes_one_line_and_a_long_one_two(self):
        from dayframe.ui.views.kanban import card_size, title_lines

        apply_theme({"theme": "graphite"})
        short = {"title": "Fix login", "labels": [], "due_date": ""}
        long = {**short, "title": "Review the navigation and every screen that links to the settings page"}
        self.assertEqual(title_lines(short["title"], 220), 1)
        self.assertEqual(title_lines(long["title"], 220), 2)
        # Without a known width a card keeps room for two lines.
        self.assertEqual(title_lines(short["title"], 0), 2)
        self.assertLess(card_size(short, width=240).height(), card_size(long, width=240).height())
        self.assertEqual(card_size(long, width=240).height(), card_size(long).height())


class StatusLineTests(unittest.TestCase):
    def test_a_message_clears_itself_after_a_while(self):
        from dayframe.ui.widgets import Toast

        toast = Toast()
        toast.SHOWN_MS = 50
        toast.setText("Saved")
        self.assertEqual(toast.text(), "Saved")
        deadline = time.monotonic() + 2
        while toast.text() and time.monotonic() < deadline:
            APP.processEvents()
        self.assertEqual(toast.text(), "")


class DueMarkTests(unittest.TestCase):
    """Due today in red, on the next work day in orange (D-108)."""

    def setUp(self):
        self.store = Store(Path("build/test-data") / uuid.uuid4().hex)
        self.store.register("due", "tyler")
        self.project = self.store.command("project.save", {"name": "Work", "project_key": "WRK"})
        self.window = None

    def tearDown(self):
        if self.window:
            self.window.close()
            self.window.deleteLater()
            self.window = None
        APP.processEvents()
        APP.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.store.close()

    def test_next_work_day_skips_weekends_days_off_and_holidays(self):
        friday = "2026-12-11"
        self.assertEqual(P.next_work_day(self.store.snapshot(), friday).isoformat(), "2026-12-14")
        self.assertEqual(P.next_work_day(self.store.snapshot(), "2026-12-09").isoformat(), "2026-12-10")
        self.store.command(
            "event.save",
            {
                "title": "Office closed",
                "date": "2026-12-14",
                "event_type": "holiday",
                "start_time": "",
                "end_time": "",
            },
        )
        self.assertEqual(P.next_work_day(self.store.snapshot(), friday).isoformat(), "2026-12-15")
        # With work hours on, their days decide: here Saturday is worked and Monday is not.
        day = {"start": "09:00", "end": "18:00", "breaks": []}
        self.store.command("schedule.save", {"enabled": 1, "days": [None, None, day, day, day, day, day]})
        self.assertEqual(P.next_work_day(self.store.snapshot(), friday).isoformat(), "2026-12-12")

    def test_due_marks(self):
        ticket = {"due_date": "2026-12-14", "status": "inbox"}
        self.assertEqual(P.due_mark(ticket, "2026-12-11", "2026-12-14"), "next")
        self.assertEqual(P.due_mark({**ticket, "due_date": "2026-12-12"}, "2026-12-11", "2026-12-14"), "next")
        self.assertEqual(
            P.due_mark({**ticket, "due_date": "2026-12-11"}, "2026-12-11", "2026-12-14"), "today"
        )
        self.assertEqual(
            P.due_mark({**ticket, "due_date": "2026-12-01"}, "2026-12-11", "2026-12-14"), "overdue"
        )
        self.assertEqual(P.due_mark({**ticket, "due_date": "2026-12-15"}, "2026-12-11", "2026-12-14"), "")
        self.assertEqual(P.due_mark({**ticket, "status": "done"}, "2026-12-11", "2026-12-14"), "")
        self.assertEqual(P.due_mark({"due_date": "", "status": "inbox"}, "2026-12-11", "2026-12-14"), "")

    def test_cards_and_the_table_color_tickets_due_today_and_next(self):
        from dayframe.ui.theme import due_color

        today = D.day_key(self.store.settings()["timezone"])
        following = P.next_work_day(self.store.snapshot(), today).isoformat()
        later = (date.fromisoformat(following) + timedelta(days=9)).isoformat()
        tickets = {
            "today": self.store.command(
                "ticket.save", {"project_id": self.project["id"], "title": "A", "due_date": today}
            ),
            "next": self.store.command(
                "ticket.save", {"project_id": self.project["id"], "title": "B", "due_date": following}
            ),
            "": self.store.command(
                "ticket.save", {"project_id": self.project["id"], "title": "C", "due_date": later}
            ),
        }
        self.window = DayFrame(self.store)
        self.window.show()
        self.window.navigate("Projects")
        APP.processEvents()
        for mark, ticket in tickets.items():
            self.assertEqual(self.window.due_mark(ticket), mark)
        lane = next(lane for lane in self.window.findChildren(TicketList) if lane.status == "inbox")
        option = QStyleOptionViewItem()
        option.rect = QRect(0, 0, 240, 120)

        def edge_color(ticket):
            row = next(r for r in range(lane.count()) if lane.item(r).data(Qt.UserRole) == ticket["id"])
            image = QImage(240, 120, QImage.Format_ARGB32)
            image.fill(QColor(CURRENT["panel"]))
            painter = QPainter(image)
            lane.itemDelegate().paint(painter, option, lane.model().index(row, 0))
            painter.end()
            return image.pixelColor(4, 60).name()

        self.assertEqual(edge_color(tickets["today"]), QColor(due_color("today")).name())
        self.assertEqual(edge_color(tickets["next"]), QColor(due_color("next")).name())
        self.assertNotIn(
            edge_color(tickets[""]), (QColor(due_color("today")).name(), QColor(due_color("next")).name())
        )
        self.assertNotEqual(due_color("today"), due_color("next"))
        self.window.navigate("Tickets")
        APP.processEvents()
        from PySide6.QtWidgets import QTableWidget

        table = next(t for t in self.window.findChildren(QTableWidget) if t.columnCount() > 10)
        found = {}
        for r in range(table.rowCount()):
            found[table.item(r, 1).text()] = (
                table.item(r, 7).text(),
                table.item(r, 7).foreground().color().name(),
            )
        self.assertTrue(found["A"][0].endswith("· today"))
        self.assertEqual(found["A"][1], QColor(due_color("today")).name())
        self.assertTrue(found["B"][0].endswith("· next work day"))
        self.assertEqual(found["B"][1], QColor(due_color("next")).name())
        self.assertEqual(found["C"][0], later)
