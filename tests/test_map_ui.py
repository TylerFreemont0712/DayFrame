"""Native map behavior checks independent of the main-window layout."""

import copy
import unittest
from unittest.mock import patch
from PySide6.QtCore import Qt, QEvent, QPointF, QRectF
from PySide6.QtGui import QColor, QMouseEvent, QPainterPath, QPen
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QWidget, QMessageBox
from dayframe.core import map_layout as ML
from dayframe.ui.theme import CURRENT as C
from dayframe.ui.views.project_map import ARROW_LENGTH, ProjectMap, SectionHeader, CONTENT_X, CONTENT_Y

APP = QApplication.instance() or QApplication([])


def settle():
    """Run deferred commits, which may themselves defer once more."""
    for _ in range(3):
        APP.processEvents()


class Held:
    """Stands in for the hover clock after the 1.5-second hold."""

    def start(self):
        pass

    def isValid(self):
        return True

    def elapsed(self):
        return 1600


def move(view, at):
    """A mouse move with the left button down, delivered to whatever grabbed the mouse."""
    event = QMouseEvent(
        QEvent.MouseMove,
        QPointF(at),
        QPointF(view.viewport().mapToGlobal(at)),
        Qt.NoButton,
        Qt.LeftButton,
        Qt.NoModifier,
    )
    APP.sendEvent(view.viewport(), event)


def ticket(record_id, **fields):
    return {
        "id": record_id,
        "project_id": "p",
        "title": "Ticket " + record_id,
        "description": "",
        "status": "ready",
        "priority": "medium",
        "estimate_min": 30,
        "dependencies": [],
        "archived": 0,
        "component": "",
        "milestone": "",
        "labels": [],
        **fields,
    }


class MapWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.selected = None
        self.actions = []
        self.edited = []
        self.opened = []
        self.data = {
            "ticket": [ticket("a"), ticket("b"), ticket("c")],
            "section": [
                {
                    "id": "front",
                    "project_id": "p",
                    "name": "Frontend",
                    "rule_field": "component",
                    "rule_value": "UI",
                    "sort_order": 0,
                },
                {
                    "id": "release",
                    "project_id": "p",
                    "name": "Release",
                    "rule_field": "milestone",
                    "rule_value": "R1",
                    "sort_order": 1,
                },
            ],
            "placement": [
                {"id": "a", "ticket_id": "a", "section_id": "front", "manual": 0, "x": 0, "y": 0},
                {"id": "b", "ticket_id": "b", "section_id": "front", "manual": 0, "x": 0, "y": 0},
                {"id": "c", "ticket_id": "c", "section_id": "", "manual": 0, "x": 0, "y": 0},
            ],
        }

    def ticket_key(self, ticket):
        return "T-" + ticket["id"]

    def blocked(self, ticket):
        return False

    def code_repo(self, project_id):
        return None

    def changeset_count(self, ticket_id):
        return 0

    def select_ticket(self, ticket_id, rebuild=False):
        self.selected = ticket_id

    def execute(self, method, payload, refresh=True):
        self.actions.append((method, payload))
        return True

    def refresh(self):
        pass

    def edit_section(self, section):
        self.edited.append(section["id"])

    def open_ticket_details(self, ticket_id):
        self.opened.append(ticket_id)


class MapUiTests(unittest.TestCase):
    def setUp(self):
        self.window = MapWindow()
        self.view = None

    def tearDown(self):
        if self.view:
            self.view.close()
            self.view.deleteLater()
            self.view = None
        self.window.close()
        self.window.deleteLater()
        self.window = None
        APP.processEvents()
        # unittest keeps finished tests alive; flush deleteLater() so widgets do not pile up.
        APP.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def show_map(self):
        self.view = ProjectMap(self.window, "p")
        self.view.resize(760, 440)
        self.view.show()
        APP.processEvents()
        return self.view

    def stack_three(self):
        """a, b and c stacked in Frontend, with c depending on a across b."""
        data = self.window.data
        data["ticket"][2] = ticket("c", dependencies=["a"])
        data["placement"][2]["section_id"] = "front"
        data["section"].append(
            {
                "id": "inner",
                "project_id": "p",
                "name": "Inner",
                "rule_field": "",
                "rule_value": "",
                "sort_order": 2,
                "parent_id": "front",
            }
        )

    def test_links_route_around_unrelated_cards(self):
        self.stack_three()
        view = self.show_map()
        self.assertEqual(len(view.edge_records), 1)
        record = view.edge_records[0]
        others = [view.nodes["b"].sceneBoundingRect()]
        self.assertEqual(view.crossings(record["path"].path(), others), 0)
        self.assertEqual(len(record["items"]), 2)  # line and arrow, no portals needed
        # When nothing can avoid a card, portals mark where the line passes under it.
        blocked = view.portals(record["path"].path(), [record["path"].path().boundingRect()], "#ffffff")
        self.assertTrue(blocked)

    def test_route_scoring_skips_only_cards_a_route_cannot_reach(self):
        # A straight route has a box without width; cards on it must still count.
        path = QPainterPath(QPointF(50, 0))
        path.lineTo(QPointF(50, 200))
        on, off, dot = QRectF(40, 80, 20, 20), QRectF(300, 80, 20, 20), QRectF(50, 150, 0, 0)
        self.assertEqual(ProjectMap.near(path, [on, off, dot]), [on, dot])
        naive = sum(on.contains(path.pointAtPercent(i / 60)) for i in range(1, 60))
        self.assertGreater(naive, 0)
        self.assertEqual(ProjectMap.crossings(path, [on, off]), naive)
        self.assertEqual(ProjectMap.crossings(path, [off]), 0)

    def test_links_meet_cards_squarely_and_share_a_side_without_overlapping(self):
        self.stack_three()
        # b becomes a child of a as well, so two links leave a.
        self.window.data["ticket"][1] = ticket("b", parent_id="a")
        view = self.show_map()
        self.assertEqual(len(view.edge_records), 2)
        cards = [node.sceneBoundingRect() for node in view.nodes.values()]
        sources = []
        for record in view.edge_records:
            line = record["path"].path()
            head = record["items"][1].path()
            # The line is drawn from inside the arrowhead back to its source card, so
            # nothing pokes past the tip, and its last stretch runs along one axis only.
            inside, sources_end = line.pointAtPercent(0), line.pointAtPercent(1)
            self.assertTrue(head.contains(inside))
            near = line.pointAtPercent(line.percentAtLength(2))
            self.assertTrue(abs(near.x() - inside.x()) < 0.05 or abs(near.y() - inside.y()) < 0.05)
            # The head is as long as designed and its tip rests on a card edge from outside.
            tips = [
                card
                for card in cards
                if not card.contains(inside)
                and abs(
                    min(
                        abs(inside.x() - card.left()),
                        abs(inside.x() - card.right()),
                        abs(inside.y() - card.top()),
                        abs(inside.y() - card.bottom()),
                    )
                    - ARROW_LENGTH * 0.6
                )
                < 0.01
            ]
            self.assertTrue(tips)
            sources.append(sources_end)
        # Both links start on a, at different points.
        self.assertGreater((sources[0] - sources[1]).manhattanLength(), 8)

    def test_hovering_a_card_focuses_its_links(self):
        self.stack_three()
        view = self.show_map()
        view.focus_links("b")
        self.assertLess(view.edge_records[0]["path"].opacity(), 0.5)
        view.focus_links("c")
        self.assertEqual(view.focus_ids, {"a", "c"})
        self.assertEqual(view.edge_records[0]["path"].opacity(), 1.0)
        self.assertTrue(view.ant_timer.isActive())
        offset = view.edge_records[0]["path"].pen().dashOffset()
        view.march()
        self.assertNotEqual(view.edge_records[0]["path"].pen().dashOffset(), offset)
        view.focus_links(None)
        self.assertFalse(view.ant_timer.isActive())

    def test_dragging_a_section_carries_nested_sections_and_cards(self):
        self.stack_three()
        view = self.show_map()
        header = view.headers["front"]
        inner = view.headers["inner"]
        before = {
            "inner": QPointF(inner.pos()),
            "region": QPointF(view.region_items["inner"].pos()),
            "a": QPointF(view.nodes["a"].pos()),
        }
        header.origin = QPointF(header.pos())
        view.begin_carry(header)
        view.carry_to(QPointF(90, 40))
        self.assertEqual(inner.pos(), before["inner"] + QPointF(90, 40))
        self.assertEqual(view.region_items["inner"].pos(), before["region"] + QPointF(90, 40))
        self.assertEqual(view.nodes["a"].pos(), before["a"] + QPointF(90, 40))
        self.assertLess(view.nodes["a"].opacity(), 1.0)
        view.end_carry()
        self.assertEqual(view.nodes["a"].pos(), before["a"])
        self.assertEqual(view.nodes["a"].opacity(), 1.0)
        self.assertEqual(inner.pos(), before["inner"])

    def test_compact_scene_and_zoom_fit(self):
        view = self.show_map()
        self.assertLess(view.sceneRect().width(), 700)
        self.assertLess(view.sceneRect().height(), 300)
        self.assertLessEqual(view.zoom_percent(), 100)
        self.assertFalse(view.grab().isNull())
        before = view.zoom_percent()
        view.zoom_by(1.15)
        self.assertGreater(view.zoom_percent(), before)
        view.fit()
        self.assertLessEqual(view.zoom_percent(), 100)
        self.assertEqual(len(view.nodes), 2)
        self.assertEqual(len(view.unsorted), 1)

    def test_saved_manual_offsets_are_not_rescaled_or_written(self):
        self.window.data["placement"][0].update(manual=1, x=20, y=47)
        original = copy.deepcopy(self.window.data["placement"])
        view = self.show_map()
        region = next(rect for section, rect in view.regions if section["id"] == "front")
        node = view.nodes["a"]
        self.assertEqual(node.pos().x() - region.x() - CONTENT_X, 20)
        self.assertEqual(node.pos().y() - region.y() - CONTENT_Y, 47)
        self.assertFalse(node.sceneBoundingRect().intersects(view.nodes["b"].sceneBoundingRect()))
        self.assertEqual(self.window.data["placement"], original)
        self.assertEqual(self.window.actions, [])

    def test_section_header_edits_and_drag_keeps_preview_undo(self):
        view = self.show_map()
        header = next(
            x for x in view.scene().items() if isinstance(x, SectionHeader) and x.section["id"] == "front"
        )
        at = view.mapFromScene(header.sceneBoundingRect().center())
        QTest.mouseDClick(view.viewport(), Qt.LeftButton, pos=at)
        QTest.mouseRelease(view.viewport(), Qt.LeftButton, pos=at)
        APP.processEvents()
        # Double-click renames in place; the rules dialog moved to the menu.
        editor = view.name_editor[0]
        self.assertEqual(editor.text(), "Frontend")
        editor.setText("Front end")
        view.accept_name()
        settle()
        self.assertEqual(self.window.actions[-1], ("section.save", {"id": "front", "name": "Front end"}))
        self.assertEqual(self.window.edited, [])
        node = view.nodes["a"]
        start = view.mapFromScene(node.sceneBoundingRect().center())
        target = next(rect for section, rect in view.regions if section["id"] == "release")
        end = view.mapFromScene(target.center())
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            QTest.mousePress(view.viewport(), Qt.LeftButton, pos=start)
            for at in (start + (end - start) / 2, end):
                move = QMouseEvent(
                    QEvent.MouseMove,
                    QPointF(at),
                    QPointF(view.viewport().mapToGlobal(at)),
                    Qt.NoButton,
                    Qt.LeftButton,
                    Qt.NoModifier,
                )
                APP.sendEvent(view.viewport(), move)
            QTest.qWait(1600)
            QTest.mouseRelease(view.viewport(), Qt.LeftButton, pos=end)
            APP.processEvents()
        self.assertEqual(self.window.actions[-1][0], "placement.save")
        self.assertEqual(self.window.actions[-1][1]["section_id"], "release")
        self.window.undo_action()
        self.assertEqual(self.window.actions[-1][0], "map.restore")
        self.assertTrue(
            any(
                r["kind"] == "placement" and r["data"]["section_id"] == "front"
                for r in self.window.actions[-1][1]["records"]
            )
        )

    def saved(self):
        """The records of the last map.save, settling the deferred commit first."""
        APP.processEvents()
        method, payload = self.window.actions[-1]
        self.assertEqual(method, "map.save")
        return payload["records"]

    def test_dropping_a_section_on_empty_canvas_moves_it_at_once_with_undo(self):
        view = self.show_map()
        release = next(s for s in self.window.data["section"] if s["id"] == "release")
        box = view.boxes["release"]
        view.drop_section(release, QPointF(1500, 900), QPointF(301, 205))
        records = self.saved()
        self.assertEqual(
            records, [{"kind": "section", "data": {"id": "release", "placed": 1, "x": 520, "y": 208}}]
        )
        self.assertEqual(box["rel"][0] + 301, 521)  # snapped to 520 on the 8 px grid
        self.window.undo_action()
        self.assertEqual(self.window.actions[-1][0], "map.restore")
        self.assertEqual(self.window.actions[-1][1]["records"][0]["data"]["id"], "release")
        # Alt keeps the exact position.
        view.drop_section(release, QPointF(1500, 900), QPointF(301, 205), Qt.AltModifier)
        self.assertEqual(self.saved()[0]["data"]["x"], 521)

    def test_a_dropped_section_never_lands_on_a_sibling(self):
        view = self.show_map()
        release = next(s for s in self.window.data["section"] if s["id"] == "release")
        # The pointer ends outside every section, but the moved box would cover Frontend.
        view.drop_section(release, QPointF(1500, 900), QPointF(-148, 40))
        data = self.saved()[0]["data"]
        front = view.boxes["front"]
        moved = (data["x"], data["y"], view.boxes["release"]["width"], view.boxes["release"]["height"])
        self.assertFalse(ML.overlaps(moved, (front["x"], front["y"], front["width"], front["height"])))
        self.assertEqual((data["x"], data["y"]), (front["width"] + ML.GROUP_GAP, 40))

    def test_nested_sections_move_inside_their_parent_only(self):
        self.stack_three()
        view = self.show_map()
        inner = next(s for s in self.window.data["section"] if s["id"] == "inner")
        front = view.region_rect("front")
        # Inside the parent nothing arms: the parent is not a nesting target for its own child.
        self.assertIsNone(
            view.target_at("section", "inner", QPointF(front.right() - 20, front.bottom() - 10))
        )
        view.drop_section(inner, QPointF(front.right() - 20, front.bottom() - 10), QPointF(40, 16))
        data = self.saved()[0]["data"]
        self.assertEqual(data["placed"], 1)
        self.assertGreaterEqual(data["y"], ML.HEADER_HEIGHT)
        count = len(self.window.actions)
        view.drop_section(inner, QPointF(front.right() + 400, 10), QPointF(500, 0))
        APP.processEvents()
        self.assertEqual(len(self.window.actions), count)

    def test_corner_grip_resizes_and_fit_returns_to_automatic_size(self):
        view = self.show_map()
        front = next(s for s in self.window.data["section"] if s["id"] == "front")
        grip = view.grips["front"]
        box = view.boxes["front"]
        self.assertEqual(grip.sceneBoundingRect().bottomRight(), view.region_rect("front").bottomRight())
        view.preview_size("front", QPointF(60, 20))
        self.assertEqual(view.region_items["front"].rect().width(), box["width"] + 60)
        view.resize_section(front, QPointF(100, 30))
        data = self.saved()[0]["data"]
        self.assertEqual(
            (data["width"], data["height"]), (ML.snap(box["width"] + 100), ML.snap(box["height"] + 30))
        )
        # Shrinking below the contents changes nothing.
        count = len(self.window.actions)
        view.resize_section(front, QPointF(-100, -100))
        APP.processEvents()
        self.assertEqual(len(self.window.actions), count)
        self.assertEqual(view.region_items["front"].rect().width(), box["width"])
        view.fit_section({**front, "width": 400})
        self.assertEqual(self.saved()[0]["data"], {"id": "front", "width": 0, "height": 0})

    def test_tidy_returns_cards_and_sections_to_automatic_layout(self):
        self.window.data["placement"][0].update(manual=1, x=300, y=260)
        self.window.data["section"][1].update(placed=1, x=900, y=40, width=500)
        view = self.show_map()
        view.tidy()
        records = self.saved()
        self.assertIn({"kind": "placement", "data": {"id": "a", "x": 0, "y": 0}}, records)
        self.assertIn(
            {
                "kind": "section",
                "data": {"id": "release", "width": 0, "height": 0, "placed": 0, "x": 0, "y": 0},
            },
            records,
        )
        self.window.undo_action()
        restored = self.window.actions[-1][1]["records"]
        self.assertTrue(any(r["kind"] == "placement" and r["data"]["x"] == 300 for r in restored))

    def test_double_click_on_a_card_opens_its_ticket_page(self):
        view = self.show_map()
        node = view.nodes["a"]
        # The middle of the card's title row, away from its badges.
        at = view.mapFromScene(node.sceneBoundingRect().topLeft() + QPointF(24, 12))
        QTest.mouseDClick(view.viewport(), Qt.LeftButton, pos=at)
        QTest.mouseRelease(view.viewport(), Qt.LeftButton, pos=at)
        settle()
        self.assertEqual(self.window.opened, ["a"])
        # A double-click is not a drag, a hold or a move.
        self.assertEqual(self.window.actions, [])
        self.assertEqual(self.window.data["placement"][0]["manual"], 0)

    def test_double_click_on_canvas_names_a_new_section_in_place(self):
        view = self.show_map()
        front = view.region_rect("front")
        empty = view.mapFromScene(QPointF(front.right() + 260, front.bottom() + 60))
        QTest.mouseDClick(view.viewport(), Qt.LeftButton, pos=empty)
        editor = view.name_editor[0]
        self.assertTrue(editor.isVisible())
        self.assertEqual(editor.text(), "")
        editor.setText("  Ideas ")
        view.accept_name()
        APP.processEvents()
        method, payload = self.window.actions[-1]
        self.assertEqual(method, "section.save")
        self.assertEqual((payload["name"], payload["parent_id"], payload["placed"]), ("Ideas", "", 1))
        self.assertEqual((payload["x"] % 8, payload["y"] % 8), (0, 0))
        # Escape, or an empty name, creates nothing.
        count = len(self.window.actions)
        view.create_section_at(QPointF(900, 600))
        QTest.keyClick(view.name_editor[0], Qt.Key_Escape)
        APP.processEvents()
        self.assertIsNone(view.name_editor)
        view.create_section_at(QPointF(900, 600))
        view.accept_name()
        APP.processEvents()
        self.assertEqual(len(self.window.actions), count)
        # Inside a section, the new one is nested there.
        inside = QPointF(front.center().x(), front.bottom() - 8)
        QTest.mouseDClick(view.viewport(), Qt.LeftButton, pos=view.mapFromScene(inside))
        view.name_editor[0].setText("Nested")
        view.accept_name()
        APP.processEvents()
        self.assertEqual(self.window.actions[-1][1]["parent_id"], "front")
        self.assertGreaterEqual(self.window.actions[-1][1]["y"], ML.HEADER_HEIGHT)

    def test_f2_renames_the_section_last_clicked(self):
        view = self.show_map()
        QTest.keyClick(view, Qt.Key_F2)
        self.assertIsNone(view.name_editor)
        view.set_current_section("release")
        QTest.keyClick(view, Qt.Key_F2)
        self.assertEqual(view.name_editor[0].text(), "Release")
        view.accept_name()  # an unchanged name saves nothing
        APP.processEvents()
        self.assertEqual(self.window.actions, [])

    def test_color_and_remove_from_the_section_menu(self):
        view = self.show_map()
        front = next(s for s in self.window.data["section"] if s["id"] == "front")
        view.save_section(front, {"color": "teal"})
        APP.processEvents()
        self.assertEqual(self.window.actions[-1], ("section.save", {"id": "front", "color": "teal"}))
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Cancel):
            view.remove_section(front)
        APP.processEvents()
        self.assertEqual(len(self.window.actions), 1)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes) as asked:
            view.remove_section(front)
        self.assertIn("2 ticket(s) go back to automatic placement", asked.call_args[0][2])
        APP.processEvents()
        self.assertEqual(self.window.actions[-1], ("section.remove", {"id": "front"}))
        self.window.undo_action()
        records = self.window.actions[-1][1]["records"]
        self.assertEqual([r["kind"] for r in records], ["section", "placement", "placement"])

    def test_selected_cards_group_into_a_new_section(self):
        view = self.show_map()
        view.nodes["a"].setSelected(True)
        view.nodes["b"].setSelected(True)
        self.assertEqual(view.selected_ids(), ["a", "b"])
        view.group_tickets(["a", "b"])
        APP.processEvents()
        method, payload = self.window.actions[-1]
        self.assertEqual(method, "section.group")
        self.assertEqual(payload["ticket_ids"], ["a", "b"])
        # Both are in Frontend, so the new section is nested there.
        self.assertEqual(payload["section"]["parent_id"], "front")
        self.assertEqual(payload["section"]["name"], "New section")

    def test_a_collapsed_section_is_a_strip_that_stands_in_for_its_cards(self):
        self.stack_three()
        data = self.window.data
        data["ticket"][2] = ticket("c", dependencies=["a", "b"])
        data["placement"][2]["section_id"] = "release"
        data["ticket"][0] = ticket("a", status="done")
        data["settings"] = {"mapCollapsed": {"p": ["front"], "other": ["x"]}}
        view = self.show_map()
        self.assertTrue(view.boxes["front"]["collapsed"])
        self.assertNotIn("inner", view.boxes)
        self.assertNotIn("a", view.nodes)
        header = view.headers["front"]
        self.assertEqual(header.boundingRect().height(), ML.STRIP_HEIGHT)
        self.assertEqual(header.count, 2)
        self.assertEqual(view.summaries["front"]["stages"], {"done": 1, "ready": 1})
        self.assertNotIn("front", view.grips)
        # Both links from the strip to c are drawn once, with a count.
        self.assertEqual(len(view.edge_records), 1)
        self.assertTrue(view.edge_records[0]["path"].toolTip().startswith("2 links"))
        self.assertEqual(view.edge_records[0]["ends"], {"a", "b", "c"})
        self.assertFalse(view.grab().isNull())

    def test_collapse_focus_and_hide_are_kept_per_project_on_this_device(self):
        self.stack_three()
        self.window.data["settings"] = {"mapCollapsed": {"other": ["x"]}, "mapHidden": {}}
        view = self.show_map()
        chevron = view.headers["release"].mapToScene(view.headers["release"].chevron().center())
        QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=view.mapFromScene(chevron))
        settle()
        self.assertEqual(
            self.window.actions[-1],
            ("settings.save", {"mapCollapsed": {"other": ["x"], "p": ["release"]}}),
        )
        view.focus_section("inner")
        settle()
        method, patch = self.window.actions[-1]
        self.assertEqual(patch["mapCollapsed"]["p"], ["release"])  # Frontend holds Inner, so it stays open
        self.assertNotIn("p", patch["mapHidden"])
        count = len(self.window.actions)
        view.collapse_finished()
        settle()
        self.assertEqual(len(self.window.actions), count)
        view.hide_section("front")
        settle()
        self.assertEqual(self.window.actions[-1][1], {"mapHidden": {"p": ["front"]}})
        view.collapse_all()
        settle()
        self.assertEqual(self.window.actions[-1][1]["mapCollapsed"]["p"], ["front", "inner", "release"])
        view.expand_all()
        settle()
        self.assertEqual(self.window.actions[-1][1]["mapCollapsed"], {"other": ["x"]})

    def test_hidden_sections_leave_the_map_but_keep_their_counts(self):
        self.window.data["ticket"][0] = ticket("a", status="done")
        self.window.data["ticket"][1] = ticket("b", status="done")
        self.window.data["settings"] = {"mapHidden": {"p": ["front"]}}
        view = self.show_map()
        self.assertNotIn("front", view.boxes)
        self.assertNotIn("a", view.nodes)
        self.assertEqual([t["id"] for t in view.unsorted], ["c"])
        self.assertEqual([(s["id"], n) for s, n in view.hidden_sections()], [("front", 2)])
        self.assertTrue(view.summaries["front"]["done"])
        view.collapse_finished()
        settle()
        self.assertEqual(self.window.actions[-1][1], {"mapCollapsed": {"p": ["front"]}})
        view.show_section("front")
        settle()
        self.assertEqual(self.window.actions[-1][1], {"mapHidden": {}})

    def drag(self, view, start, end, modifiers=Qt.NoModifier):
        """Press, move and release on the viewport, as a real drag does."""
        QTest.mousePress(view.viewport(), Qt.LeftButton, modifiers, start)
        for at in (start + (end - start) / 2, end):
            move = QMouseEvent(
                QEvent.MouseMove,
                QPointF(at),
                QPointF(view.viewport().mapToGlobal(at)),
                Qt.NoButton,
                Qt.LeftButton,
                modifiers,
            )
            APP.sendEvent(view.viewport(), move)
        QTest.mouseRelease(view.viewport(), Qt.LeftButton, modifiers, end)
        APP.processEvents()

    def test_selection_band_ctrl_click_escape_and_select_all(self):
        view = self.show_map()
        cards = view.nodes["a"].sceneBoundingRect().united(view.nodes["b"].sceneBoundingRect())
        # From the empty strip below the cards to just under Frontend's header.
        start = view.mapFromScene(cards.bottomLeft() + QPointF(-6, 6))
        end = view.mapFromScene(cards.topRight() + QPointF(6, -3))
        # A plain drag on the canvas pans and selects nothing.
        self.drag(view, start, end)
        self.assertEqual(view.selected_ids(), [])
        self.drag(view, start, end, Qt.ShiftModifier)
        self.assertEqual(view.selected_ids(), ["a", "b"])
        self.assertEqual(view.dragMode(), view.DragMode.ScrollHandDrag)
        at = view.mapFromScene(view.nodes["a"].sceneBoundingRect().center())
        QTest.mouseClick(view.viewport(), Qt.LeftButton, Qt.ControlModifier, at)
        self.assertEqual(view.selected_ids(), ["b"])
        QTest.keyClick(view, Qt.Key_Escape)
        self.assertEqual(view.selected_ids(), [])
        QTest.keyClick(view, Qt.Key_A, Qt.ControlModifier)
        self.assertEqual(view.selected_ids(), ["a", "b"])

    def arm(self, view, source, point):
        view.begin_drag(view.nodes[source])
        view.begin_hover("ticket", source)
        view.consider_hover("ticket", source, point)
        view.hover_armed = True  # as after holding 1.5 seconds

    def test_a_dragged_selection_becomes_children_of_one_ticket(self):
        data = self.window.data
        data["placement"][2]["section_id"] = "release"
        view = self.show_map()
        view.nodes["a"].setSelected(True)
        view.nodes["b"].setSelected(True)
        target = view.nodes["c"].sceneBoundingRect()
        right = QPointF(target.right() + 5, target.center().y())
        self.arm(view, "b", right)
        self.assertEqual(view.hover_target[:3], ("ticket", "c", "right"))
        self.assertEqual(view.ghost_text(), "Make 2 dragged tickets CHILDREN")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes) as asked:
            view.finish_hover("ticket", "b", right, view.nodes["b"])
        message = asked.call_args[0][2]
        self.assertIn("becomes the parent of 2 tickets", message)
        self.assertIn("• Ticket a", message)
        settle()
        self.assertEqual(
            self.window.actions[-1], ("ticket.relate_many", {"parent_id": "c", "child_ids": ["a", "b"]})
        )
        self.window.undo_action()
        kinds = [r["kind"] for r in self.window.actions[-1][1]["records"]]
        self.assertEqual(kinds, ["ticket", "ticket", "placement", "placement"])
        # The left edge would give one ticket several parents, so nothing happens.
        count = len(self.window.actions)
        left = QPointF(target.left() - 5, target.center().y())
        self.arm(view, "b", left)
        self.assertEqual(view.ghost_text(), "A ticket has one parent: use the right edge")
        view.finish_hover("ticket", "b", left, view.nodes["b"])
        settle()
        self.assertEqual(len(self.window.actions), count)
        # Every dragged card went back to where it was.
        self.assertEqual(view.nodes["a"].pos(), view.drag_origins["a"])

    def test_a_dragged_selection_moves_inside_its_section_or_into_another(self):
        view = self.show_map()
        view.nodes["a"].setSelected(True)
        view.nodes["b"].setSelected(True)
        front = view.region_rect("front")
        inside = QPointF(front.center().x(), front.bottom() - 30)
        view.begin_drag(view.nodes["a"])
        view.begin_hover("ticket", "a")
        view.consider_hover("ticket", "a", inside)
        view.finish_hover("ticket", "a", inside, view.nodes["a"])
        settle()
        method, payload = self.window.actions[-1]
        self.assertEqual((method, payload["section_id"]), ("placement.move_many", "front"))
        first, second = payload["items"]
        # The cards keep their distance from each other.
        self.assertEqual(second["y"] - first["y"], ML.CARD_HEIGHT + ML.CARD_GAP)
        release = view.region_rect("release")
        self.arm(view, "a", release.center())
        self.assertEqual(view.ghost_text(), "Place 2 tickets INSIDE section · apply rules")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes) as asked:
            view.finish_hover("ticket", "a", release.center(), view.nodes["a"])
        self.assertIn("Move 2 tickets into Release", asked.call_args[0][2])
        settle()
        self.assertEqual(self.window.actions[-1][1]["section_id"], "release")

    def link_drag(self, view, source, target, held=True):
        """Press a card's link handle, move onto another card and, when held, wait out the hold."""
        handle = view.nodes[source].handle
        handle.setVisible(True)
        start = view.mapFromScene(handle.scenePos())
        end = view.mapFromScene(view.nodes[target].sceneBoundingRect().center())
        QTest.mousePress(view.viewport(), Qt.LeftButton, Qt.NoModifier, start)
        if held:
            view.hover_elapsed = Held()
        move(view, start + (end - start) / 2)
        move(view, end)
        if held:
            view.hover_armed = True
        return end

    def test_a_link_handle_links_cards_only_after_the_hold(self):
        self.window.data["placement"][2]["section_id"] = "release"
        view = self.show_map()
        a = view.nodes["a"]
        self.assertFalse(a.handle.isVisible())
        a.setSelected(True)
        self.assertTrue(a.handle.isVisible())
        origin = a.pos()
        end = self.link_drag(view, "a", "c", held=False)
        self.assertEqual(view.link_from, "a")
        self.assertEqual(view.hover_target[:2], ("ticket", "c"))
        self.assertEqual(view.ghost_text(), "T-a blocks T-c")
        QTest.mouseRelease(view.viewport(), Qt.LeftButton, Qt.NoModifier, end)
        settle()
        # Released before the hold: nothing changes and the card stays where it was.
        self.assertEqual(self.window.actions, [])
        self.assertIsNone(view.link_from)
        self.assertEqual(view.ghost_items, [])
        self.assertEqual(a.pos(), origin)
        end = self.link_drag(view, "a", "c")
        with patch.object(ProjectMap, "ask_link", return_value="blocks") as asked:
            QTest.mouseRelease(view.viewport(), Qt.LeftButton, Qt.NoModifier, end)
        settle()
        sources, target = asked.call_args[0]
        self.assertEqual(([t["id"] for t in sources], target["id"]), (["a"], "c"))
        self.assertEqual(
            self.window.actions[-1],
            ("ticket.set_links", {"ticket_id": "c", "kind": "blocked_by", "other_ids": ["a"]}),
        )
        self.window.undo_action()
        self.assertEqual(
            self.window.actions[-1],
            ("ticket.set_links", {"ticket_id": "c", "kind": "blocked_by", "other_ids": []}),
        )
        self.assertEqual(a.pos(), origin)

    def test_escape_cancels_a_link_drag(self):
        self.window.data["placement"][2]["section_id"] = "release"
        view = self.show_map()
        end = self.link_drag(view, "a", "c")
        QTest.keyClick(view, Qt.Key_Escape)
        self.assertIsNone(view.link_from)
        self.assertIsNone(view.link_line)
        with patch.object(ProjectMap, "ask_link", return_value="blocks") as asked:
            QTest.mouseRelease(view.viewport(), Qt.LeftButton, Qt.NoModifier, end)
        settle()
        asked.assert_not_called()
        self.assertEqual(self.window.actions, [])

    def test_a_selection_links_to_one_card_in_one_step(self):
        self.window.data["placement"][2]["section_id"] = "release"
        self.window.data["ticket"][2] = ticket("c", dependencies=["b"])
        view = self.show_map()
        view.nodes["a"].setSelected(True)
        view.nodes["b"].setSelected(True)
        end = self.link_drag(view, "a", "c")
        self.assertEqual(view.link_set, ["a", "b"])
        self.assertEqual(view.ghost_text(), "2 tickets block T-c")
        with patch.object(ProjectMap, "ask_link", return_value="blocks"):
            QTest.mouseRelease(view.viewport(), Qt.LeftButton, Qt.NoModifier, end)
        settle()
        # The target's existing blocker stays, and the new ones join it.
        self.assertEqual(
            self.window.actions[-1],
            ("ticket.set_links", {"ticket_id": "c", "kind": "blocked_by", "other_ids": ["b", "a"]}),
        )
        cases = (
            (
                "blocked_by",
                ("ticket.set_links", {"ticket_id": "c", "kind": "blocks", "other_ids": ["a", "b"]}),
            ),
            ("related", ("ticket.set_links", {"ticket_id": "c", "kind": "related", "other_ids": ["a", "b"]})),
            ("child", ("ticket.relate_many", {"parent_id": "c", "child_ids": ["a", "b"]})),
        )
        for choice, expected in cases:
            with patch.object(ProjectMap, "ask_link", return_value=choice):
                view.link_tickets(["a", "b"], "c")
            settle()
            self.assertEqual(self.window.actions[-1], expected)
        with patch.object(ProjectMap, "ask_link", return_value="parent"):
            view.link_tickets(["a"], "c")
        settle()
        self.assertEqual(self.window.actions[-1], ("ticket.relate", {"parent_id": "a", "child_id": "c"}))
        self.window.undo_action()
        records = self.window.actions[-1][1]["records"]
        self.assertEqual(
            [(r["kind"], r["data"]["id"]) for r in records], [("ticket", "c"), ("placement", "c")]
        )
        count = len(self.window.actions)
        with patch.object(ProjectMap, "ask_link", return_value=None):
            view.link_tickets(["a"], "c")
        settle()
        self.assertEqual(len(self.window.actions), count)

    def test_link_choices_that_would_loop_are_offered_disabled(self):
        data = self.window.data
        data["placement"][2]["section_id"] = "release"
        data["ticket"][1] = ticket("b", parent_id="c")
        data["ticket"][2] = ticket("c", dependencies=["a"])
        view = self.show_map()
        tickets = {t["id"]: t for t in view.tickets}
        with patch("dayframe.ui.views.project_map.LinkChoiceDialog") as dialog:
            dialog.return_value.exec.return_value = QDialog.Accepted
            dialog.return_value.choice.return_value = "related"
            self.assertEqual(view.ask_link([tickets["a"]], tickets["c"]), "related")
            self.assertEqual(
                dialog.call_args[0][1:4], (["T-a"], "T-c", {"blocked_by": "would create a dependency cycle"})
            )
            view.ask_link([tickets["c"]], tickets["b"])
            self.assertEqual(dialog.call_args[0][3], {"child": "would make a ticket its own parent"})
            view.ask_link([tickets["a"], tickets["b"]], tickets["c"])
            unavailable = dialog.call_args[0][3]
            self.assertEqual(set(unavailable), {"blocked_by", "parent"})
            self.assertIn("• T-b  Ticket b", dialog.call_args[0][4])
            dialog.return_value.exec.return_value = QDialog.Rejected
            self.assertIsNone(view.ask_link([tickets["a"]], tickets["c"]))

    def test_related_links_are_grey_dotted_lines_without_arrows(self):
        self.window.data["relation"] = [
            {"id": "a:b", "ticket_id": "a", "other_id": "b", "archived": 0},
            {"id": "a:c", "ticket_id": "a", "other_id": "c", "archived": 0},
            {"id": "b:x", "ticket_id": "b", "other_id": "x", "archived": 0},
        ]
        self.window.data["relation"].append({"id": "b:c", "ticket_id": "b", "other_id": "c", "archived": 1})
        self.window.data["placement"][2]["section_id"] = "release"
        view = self.show_map()
        self.assertEqual([r["id"] for r in view.relations], ["a:b", "a:c"])
        related = [r for r in view.edge_records if r["path"].toolTip() == "Related"]
        self.assertEqual(sorted(sorted(r["ends"]) for r in related), [["a", "b"], ["a", "c"]])
        neighbours = next(r for r in related if r["ends"] == {"a", "b"})
        # Only the line: no arrowhead or source dot.
        self.assertEqual(neighbours["items"], [neighbours["path"]])
        for record in related:
            self.assertEqual(record["pen"].color().name(), QColor(C["muted"]).name())
            self.assertEqual(record["pen"].widthF(), 1.0)

    def test_several_blockers_share_one_arrowhead_that_lists_them(self):
        data = self.window.data
        data["placement"][2]["section_id"] = "release"
        data["ticket"][1] = ticket("b", status="done")
        data["ticket"][2] = ticket("c", dependencies=["a", "b"])
        view = self.show_map()
        c = view.nodes["c"]
        self.assertEqual(c.blocking, "Blocked · 1 of 2 open")
        self.assertIn("Blockers: 1 of 2 open\n• T-a  Ticket a\n✓ T-b  Ticket b", c.toolTip())
        joins = [r for r in view.edge_records if r.get("static")]
        self.assertEqual(len(joins), 1)
        self.assertEqual(joins[0]["ends"], {"a", "b", "c"})
        self.assertIn("Blockers: 1 of 2 open", joins[0]["path"].toolTip())
        links = [r for r in view.edge_records if r["path"].toolTip() == "Dependency"]
        # Both lines end at the shared tip on c's left side (paths run from the arrow back).
        ends = {
            (round(r["path"].path().pointAtPercent(0).x()), round(r["path"].path().pointAtPercent(0).y()))
            for r in links
        }
        self.assertEqual(len(links), 2)
        self.assertEqual(len(ends), 1)
        tip = c.sceneBoundingRect()
        self.assertLess(abs(next(iter(ends))[1] - tip.center().y()), 1)
        self.assertLess(next(iter(ends))[0], tip.left())
        # Hovering one blocker keeps the shared arrowhead in view and leaves its outline alone.
        pen = QPen(joins[0]["path"].pen())
        view.focus_links("a")
        self.assertEqual([item.opacity() for item in joins[0]["items"]], [1.0, 1.0])
        self.assertEqual(joins[0]["path"].pen(), pen)
        view.march()
        self.assertEqual(joins[0]["path"].pen(), pen)
        view.focus_links(None)
        # One blocker keeps its own arrowhead.
        data["ticket"][2] = ticket("c", dependencies=["a"])
        self.view.close()
        view = self.show_map()
        self.assertEqual([r for r in view.edge_records if r.get("static")], [])
        self.assertEqual(view.nodes["c"].blocking, "Blocked")


if __name__ == "__main__":
    unittest.main()
