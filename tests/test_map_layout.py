"""Map geometry rules and layout-only map commands."""

import sqlite3
import unittest
import uuid
from contextlib import closing
from pathlib import Path

from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication, QListWidget

from dayframe.core import map_layout as ML
from dayframe.core import preferences as PREFS
from dayframe.data.store import SCHEMA_VERSION, Store
from dayframe.sync.client import Sync
from dayframe.sync.hub import Hub
from dayframe.ui.window import DayFrame

BASE = Path("build/test-data")
APP = QApplication.instance() or QApplication([])


def settle():
    for _ in range(4):
        APP.processEvents()


def section(record_id, **fields):
    return {"id": record_id, "project_id": "p", "name": record_id.title(), "sort_order": 0, **fields}


def ticket(record_id, **fields):
    return {"id": record_id, "project_id": "p", "title": record_id, "parent_id": "", **fields}


def placed(ticket_id, section_id, manual=0, x=0, y=0):
    return {
        "id": ticket_id,
        "ticket_id": ticket_id,
        "section_id": section_id,
        "manual": manual,
        "x": x,
        "y": y,
    }


class LayoutRuleTests(unittest.TestCase):
    def test_automatic_layout_puts_sections_in_a_row_and_cards_in_a_column(self):
        sections = [section("a", sort_order=0), section("b", sort_order=1)]
        tickets = [ticket("1"), ticket("2"), ticket("3")]
        placements = {"1": placed("1", "a"), "2": placed("2", "a"), "3": placed("3", "b")}
        plan = ML.layout(sections, tickets, placements)
        a, b = plan["boxes"]["a"], plan["boxes"]["b"]
        self.assertEqual((a["x"], a["y"], a["width"]), (0, 0, ML.GROUP_WIDTH))
        self.assertEqual(b["x"], ML.GROUP_WIDTH + ML.GROUP_GAP)
        self.assertEqual(plan["cards"]["1"], (ML.CONTENT_X, ML.CONTENT_Y))
        self.assertEqual(plan["cards"]["2"], (ML.CONTENT_X, ML.CONTENT_Y + ML.CARD_HEIGHT + ML.CARD_GAP))
        self.assertEqual(plan["section_of"], {"1": "a", "2": "a", "3": "b"})
        self.assertEqual(plan["unsorted"], [])

    def test_moved_sections_keep_their_place_and_others_flow_around_them(self):
        sections = [section("a", sort_order=0), section("b", sort_order=1, placed=1, x=100, y=0)]
        plan = ML.layout(sections, [], {})
        self.assertEqual((plan["boxes"]["b"]["x"], plan["boxes"]["b"]["y"]), (100, 0))
        # a would overlap b at the start of the row, so it goes after it.
        self.assertEqual(plan["boxes"]["a"]["x"], 100 + ML.GROUP_WIDTH + ML.GROUP_GAP)

    def test_a_set_size_is_a_minimum_and_never_hides_cards(self):
        tickets = [ticket(str(n)) for n in range(4)]
        placements = {t["id"]: placed(t["id"], "a") for t in tickets}
        big = ML.layout([section("a", width=400, height=500)], tickets, placements)["boxes"]["a"]
        self.assertEqual((big["width"], big["height"]), (400, 500))
        small = ML.layout([section("a", width=50, height=50)], tickets, placements)["boxes"]["a"]
        self.assertEqual((small["width"], small["height"]), small["natural"])
        self.assertGreater(small["height"], 4 * ML.CARD_HEIGHT)

    def test_a_moved_nested_section_sits_inside_its_parent(self):
        sections = [section("outer"), section("inner", parent_id="outer", placed=1, x=300, y=120)]
        plan = ML.layout(sections, [], {})
        outer, inner = plan["boxes"]["outer"], plan["boxes"]["inner"]
        self.assertEqual((inner["x"], inner["y"]), (300, 120))
        self.assertEqual(inner["parent"], "outer")
        self.assertGreaterEqual(outer["width"], 300 + inner["width"] + 12)
        self.assertGreaterEqual(outer["height"], 120 + inner["height"] + 12)
        # A nested section is kept below its parent's header.
        high = ML.layout([section("outer"), section("inner", parent_id="outer", placed=1, x=0, y=0)], [], {})
        self.assertEqual(high["boxes"]["inner"]["rel"], (ML.NEST_X, ML.HEADER_HEIGHT))

    def test_collapsed_and_hidden_sections(self):
        sections = [section("a"), section("inner", parent_id="a"), section("b")]
        tickets = [ticket("1"), ticket("2"), ticket("3")]
        placements = {"1": placed("1", "a"), "2": placed("2", "inner"), "3": placed("3", "b")}
        plan = ML.layout(sections, tickets, placements, collapsed={"a"}, hidden={"b"})
        self.assertTrue(plan["boxes"]["a"]["collapsed"])
        self.assertEqual(plan["boxes"]["a"]["height"], ML.STRIP_HEIGHT)
        self.assertNotIn("inner", plan["boxes"])
        self.assertNotIn("b", plan["boxes"])
        self.assertEqual(plan["proxy"], {"1": "a", "2": "a"})
        self.assertEqual(plan["hidden"], {"3"})
        self.assertEqual(plan["cards"], {})

    def test_tidy_ignores_saved_card_coordinates(self):
        tickets = [ticket("1"), ticket("2")]
        placements = {"1": placed("1", "a", 1, 300, 200), "2": placed("2", "a", 1, 0, 0)}
        self.assertEqual(ML.layout([section("a")], tickets, placements)["relative"]["1"], (300, 200))
        tidy = ML.layout([section("a")], tickets, placements, tidy={"a"})["relative"]
        self.assertEqual(tidy, {"1": (0, 0), "2": (0, ML.CARD_HEIGHT + ML.CARD_GAP)})

    def test_free_spot_and_snapping(self):
        others = [(0, 0, 200, 150)]
        self.assertEqual(ML.free_spot((300, 0, 100, 100), others), (300, 0))
        x, y = ML.free_spot((50, 40, 100, 100), others)
        self.assertFalse(ML.overlaps((x, y, 100, 100), others[0]))
        self.assertEqual((x, y), (50, 165))
        self.assertEqual(ML.free_spot((-40, -40, 10, 10), [], minimum=(12, 48)), (12, 48))
        self.assertEqual((ML.snap(13), ML.snap(12), ML.snap(-3)), (16, 16, 0))
        self.assertFalse(ML.overlaps((0, 0, 10, 10), (10, 0, 10, 10)))

    def test_subtree_and_live_sections(self):
        sections = [section("a"), section("b", parent_id="a"), section("c", parent_id="b"), section("d")]
        self.assertEqual(ML.subtree(sections, "a"), {"a", "b", "c"})
        gone = [*sections, section("e", archived=1), {**section("f"), "project_id": "other"}]
        self.assertEqual([s["id"] for s in ML.live_sections(gone, "p")], ["a", "b", "c", "d"])

    def test_map_view_preferences_hold_section_ids_per_project(self):
        PREFS.validate({"mapCollapsed": {"p": ["a", "b"]}, "mapHidden": {}})
        for bad in ({"p": "a"}, {"": ["a"]}, {"p": [""]}, {"p": [1]}, ["a"], {"p": ["x" * 121]}):
            with self.assertRaises(ValueError):
                PREFS.validate({"mapHidden": bad})
        self.assertEqual((PREFS.DEFAULTS["mapCollapsed"], PREFS.DEFAULTS["mapHidden"]), ({}, {}))


class MapSaveTests(unittest.TestCase):
    def setUp(self):
        self.s = Store(BASE / uuid.uuid4().hex)
        self.s.register("owner", "pw")
        self.project = self.s.command("project.save", {"name": "Map", "project_key": "MAP"})
        self.section = self.s.command(
            "section.save",
            {"project_id": self.project["id"], "name": "UI", "rule_field": "label", "rule_value": "ui"},
        )
        self.ticket = self.s.command("ticket.save", {"project_id": self.project["id"], "title": "Card"})
        self.s.command(
            "placement.save",
            {"ticket_id": self.ticket["id"], "section_id": self.section["id"], "manual": 1, "x": 0, "y": 0},
        )

    def tearDown(self):
        self.s.close()

    def test_layout_changes_save_together_without_reclassifying(self):
        labels = self.s.read("ticket", self.ticket["id"])["labels"]
        self.s.command(
            "map.save",
            {
                "records": [
                    {"kind": "section", "data": {"id": self.section["id"], "placed": 1, "x": 80, "y": 40}},
                    {"kind": "section", "data": {"id": self.section["id"], "width": 400, "height": 0}},
                    {"kind": "placement", "data": {"id": self.ticket["id"], "x": 24, "y": 96}},
                ]
            },
        )
        saved = self.s.read("section", self.section["id"])
        self.assertEqual((saved["placed"], saved["x"], saved["y"], saved["width"]), (1, 80, 40, 400))
        placement = self.s.read("placement", self.ticket["id"])
        self.assertEqual(
            (placement["x"], placement["y"], placement["section_id"]), (24, 96, self.section["id"])
        )
        self.assertEqual(self.s.read("ticket", self.ticket["id"])["labels"], labels)

    def test_map_save_refuses_anything_but_layout_and_rolls_back(self):
        for record in (
            {"kind": "ticket", "data": {"id": self.ticket["id"], "title": "Changed"}},
            {"kind": "section", "data": {"id": self.section["id"], "name": "Renamed"}},
            {"kind": "placement", "data": {"id": self.ticket["id"], "section_id": ""}},
            {"kind": "section", "data": {"id": "missing", "x": 1}},
        ):
            with self.assertRaises(ValueError):
                self.s.command(
                    "map.save",
                    {"records": [{"kind": "section", "data": {"id": self.section["id"], "x": 999}}, record]},
                )
        self.assertEqual(self.s.read("section", self.section["id"])["x"], 0)
        with self.assertRaises(ValueError):
            self.s.command(
                "map.save", {"records": [{"kind": "section", "data": {"id": self.section["id"], "x": -5}}]}
            )


class SectionStoreTests(unittest.TestCase):
    def setUp(self):
        self.s = Store(BASE / uuid.uuid4().hex)
        self.s.register("owner", "pw")
        self.project = self.s.command("project.save", {"name": "Map", "project_key": "MAP"})

    def tearDown(self):
        self.s.close()

    def section(self, **fields):
        return self.s.command("section.save", {"project_id": self.project["id"], "name": "Section", **fields})

    def ticket(self, **fields):
        return self.s.command("ticket.save", {"project_id": self.project["id"], "title": "Card", **fields})

    def place(self, ticket, section):
        return self.s.command(
            "placement.save",
            {"ticket_id": ticket["id"], "section_id": section["id"], "manual": 1, "x": 0, "y": 0},
        )

    def test_section_colors_are_names_from_the_list(self):
        section = self.section(color="teal")
        self.assertEqual(section["color"], "teal")
        with self.assertRaises(ValueError):
            self.s.command("section.save", {"id": section["id"], "color": "#ff00ff"})

    def test_removing_a_section_releases_its_contents_and_can_be_undone(self):
        outer = self.section(name="Outer")
        inner = self.section(name="Inner", parent_id=outer["id"], placed=1, x=40, y=80)
        after = self.section(name="After", predecessor_ids=[outer["id"]])
        rules = self.section(name="Bugs", rule_field="label", rule_value="bug")
        card = self.ticket(labels=["bug"])
        self.place(card, outer)
        originals = [
            {"kind": kind, "data": self.s.read(kind, record_id)}
            for kind, record_id in (
                ("section", outer["id"]),
                ("section", inner["id"]),
                ("section", after["id"]),
                ("placement", card["id"]),
            )
        ]
        pending = self.s.snapshot()["pending"]
        self.s.command("section.remove", {"id": outer["id"]})
        self.assertGreater(self.s.snapshot()["pending"], pending)  # removal syncs like any edit
        self.assertEqual(self.s.read("section", outer["id"])["archived"], 1)
        moved = self.s.read("section", inner["id"])
        self.assertEqual((moved["parent_id"], moved["placed"]), ("", 0))
        self.assertEqual(self.s.read("section", after["id"])["predecessor_ids"], [])
        # The card goes back to automatic placement, where the Bugs rule takes it.
        placement = self.s.read("placement", card["id"])
        self.assertEqual((placement["section_id"], placement["manual"]), (rules["id"], 0))
        with self.assertRaises(ValueError):
            self.s.command("section.remove", {"id": outer["id"]})
        with self.assertRaises(ValueError):
            self.place(self.ticket(), outer)
        # Automatic placement ignores a removed section's rule.
        self.s.command("section.remove", {"id": rules["id"]})
        self.assertEqual(self.s.read("placement", self.ticket(labels=["bug"])["id"])["section_id"], "")
        self.s.command("map.restore", {"records": originals})
        self.assertEqual(self.s.read("section", outer["id"])["archived"], 0)
        self.assertEqual(self.s.read("section", inner["id"])["parent_id"], outer["id"])
        self.assertEqual(self.s.read("section", after["id"])["predecessor_ids"], [outer["id"]])
        self.assertEqual(self.s.read("placement", card["id"])["section_id"], outer["id"])

    def test_grouping_creates_a_section_and_moves_the_cards_in_one_step(self):
        home = self.section(name="Home", rule_field="component", rule_value="UI")
        first, second = self.ticket(title="One"), self.ticket(title="Two")
        group = self.s.command(
            "section.group",
            {
                "section": {"name": "New section", "parent_id": home["id"], "placed": 1, "x": 16, "y": 64},
                "ticket_ids": [first["id"], second["id"], first["id"]],
            },
        )
        self.assertEqual((group["parent_id"], group["project_id"]), (home["id"], self.project["id"]))
        placements = [self.s.read("placement", t["id"]) for t in (first, second)]
        self.assertEqual([p["section_id"] for p in placements], [group["id"], group["id"]])
        self.assertEqual([p["y"] for p in placements], [0, ML.CARD_HEIGHT + ML.CARD_GAP])
        # The inherited rule applies, as for any move into a section.
        self.assertEqual(self.s.read("ticket", first["id"])["component"], "UI")
        other = self.s.command("project.save", {"name": "Other", "project_key": "OTH"})
        stranger = self.s.command("ticket.save", {"project_id": other["id"], "title": "Elsewhere"})
        sections = len(self.s.list("section"))
        with self.assertRaises(ValueError):
            self.s.command(
                "section.group",
                {"section": {"name": "Mixed"}, "ticket_ids": [first["id"], stranger["id"]]},
            )
        self.assertEqual(len(self.s.list("section")), sections)

    def test_several_children_for_one_parent_in_one_step(self):
        parent = self.ticket(title="Parent", labels=["release"])
        kids = [self.ticket(title=name) for name in ("One", "Two", "Three")]
        self.s.command(
            "ticket.relate_many", {"parent_id": parent["id"], "child_ids": [k["id"] for k in kids]}
        )
        for kid in kids:
            saved = self.s.read("ticket", kid["id"])
            self.assertEqual(saved["parent_id"], parent["id"])
            self.assertIn("release", saved["labels"])
        # A cycle anywhere rolls the whole step back.
        grand = self.ticket(title="Grand")
        self.s.command("ticket.relate", {"parent_id": grand["id"], "child_id": parent["id"]})
        fresh = self.ticket(title="Fresh")
        with self.assertRaises(ValueError):
            self.s.command(
                "ticket.relate_many", {"parent_id": kids[0]["id"], "child_ids": [fresh["id"], grand["id"]]}
            )
        self.assertEqual(self.s.read("ticket", fresh["id"])["parent_id"], "")
        with self.assertRaises(ValueError):
            self.s.command("ticket.relate_many", {"parent_id": parent["id"], "child_ids": [parent["id"]]})

    def test_several_cards_move_into_a_section_together(self):
        target = self.section(name="UI", rule_field="component", rule_value="UI")
        cards = [self.ticket(title=name) for name in "AB"]
        self.s.command(
            "placement.move_many",
            {
                "section_id": target["id"],
                "items": [{"ticket_id": c["id"], "x": 8, "y": 84 * n} for n, c in enumerate(cards)],
            },
        )
        for n, card in enumerate(cards):
            placement = self.s.read("placement", card["id"])
            self.assertEqual(
                (placement["section_id"], placement["manual"], placement["y"]), (target["id"], 1, 84 * n)
            )
            self.assertEqual(self.s.read("ticket", card["id"])["component"], "UI")

    def test_schema_8_profiles_gain_section_color_and_removal(self):
        section = self.section(color="blue")
        root = self.s.root
        self.s.close()
        with closing(sqlite3.connect(root / "timemanager.db")) as db, db:
            db.execute("ALTER TABLE map_sections DROP COLUMN color")
            db.execute("ALTER TABLE map_sections DROP COLUMN archived")
            db.execute("DELETE FROM schema_migrations WHERE version>8")
        self.s = Store(root)
        self.assertTrue(self.s.restore_session())
        self.assertEqual(
            self.s.db.execute("SELECT max(version) FROM schema_migrations").fetchone()[0], SCHEMA_VERSION
        )
        migrated = self.s.read("section", section["id"])
        self.assertEqual((migrated["color"], migrated["archived"], migrated["name"]), ("", 0, "Section"))


class SectionSyncTests(unittest.TestCase):
    def setUp(self):
        self.root = BASE / uuid.uuid4().hex
        self.hub = Hub(self.root / "hub", port=0, setup_token="token").start()
        url = f"http://127.0.0.1:{self.hub.port}"
        self.a = Store(self.root / "a")
        self.a.register("owner", "pw")
        self.sa = Sync(self.a, False)
        self.sa.publish({"url": url, "password": "pw", "setupToken": "token"})
        self.b = Store(self.root / "b")
        self.sb = Sync(self.b, False)
        self.sb.connect({"url": url, "username": "owner", "password": "pw"}, True)

    def tearDown(self):
        self.a.close()
        self.b.close()
        self.hub.close()

    def run_ok(self, sync):
        state = sync.run()
        self.assertTrue(state["connected"], state["error"])

    def test_section_layout_color_and_removal_reach_the_other_device(self):
        project = self.a.command("project.save", {"name": "P"})
        section = self.a.command("section.save", {"project_id": project["id"], "name": "S", "color": "green"})
        card = self.a.command("ticket.save", {"project_id": project["id"], "title": "T"})
        self.a.command("placement.save", {"ticket_id": card["id"], "section_id": section["id"], "manual": 1})
        self.a.command(
            "map.save",
            {
                "records": [
                    {
                        "kind": "section",
                        "data": {"id": section["id"], "placed": 1, "x": 96, "y": 24, "width": 320},
                    }
                ]
            },
        )
        self.run_ok(self.sa)
        self.run_ok(self.sb)
        copy = self.b.read("section", section["id"])
        self.assertEqual((copy["color"], copy["placed"], copy["x"], copy["width"]), ("green", 1, 96, 320))
        self.a.command("section.remove", {"id": section["id"]})
        self.run_ok(self.sa)
        self.run_ok(self.sb)
        self.assertEqual(self.b.read("section", section["id"])["archived"], 1)
        self.assertEqual(self.b.read("placement", card["id"])["section_id"], "")


class MapWindowTests(unittest.TestCase):
    def setUp(self):
        self.s = Store(BASE / uuid.uuid4().hex)
        self.s.register("owner", "pw")
        self.project = self.s.command("project.save", {"name": "Map", "project_key": "MAP"})
        self.home = self.s.command("section.save", {"project_id": self.project["id"], "name": "Home"})
        self.cards = [
            self.s.command("ticket.save", {"project_id": self.project["id"], "title": title})
            for title in "AB"
        ]
        for card in self.cards:
            self.s.command(
                "placement.save",
                {"ticket_id": card["id"], "section_id": self.home["id"], "manual": 1, "x": 0, "y": 0},
            )
        self.w = DayFrame(self.s)
        self.w.resize(1280, 800)
        self.w.show()
        self.w.page = "Projects"
        self.w.choose_project(self.project["id"])
        settle()

    def tearDown(self):
        self.w.close()
        self.w.deleteLater()
        APP.processEvents()
        APP.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.s.close()

    def test_new_and_grouped_sections_can_be_undone(self):
        self.w.map.add_section_in_view()
        self.w.map.name_editor[0].setText("Later")
        self.w.map.accept_name()
        settle()
        created = next(s for s in self.s.list("section") if s["name"] == "Later")
        self.assertEqual(created["placed"], 1)
        self.assertIn(created["id"], self.w.map.boxes)
        self.w.undo()
        settle()
        self.assertEqual(self.s.read("section", created["id"])["archived"], 1)
        self.assertNotIn(created["id"], self.w.map.boxes)
        self.w.map.group_tickets([card["id"] for card in self.cards])
        settle()
        group = next(s for s in self.s.list("section") if s["name"] == "New section")
        self.assertEqual(group["parent_id"], self.home["id"])
        # The new section's name is ready to type over.
        self.assertEqual(self.w.map.name_editor[0].text(), "New section")
        self.w.map.close_name_editor()
        self.w.undo()
        settle()
        self.assertEqual(self.s.read("section", group["id"])["archived"], 1)
        self.assertEqual(
            [self.s.read("placement", card["id"])["section_id"] for card in self.cards], [self.home["id"]] * 2
        )

    def test_hidden_sections_are_listed_in_the_tray_and_come_back_from_it(self):
        self.w.map.hide_section(self.home["id"])
        settle()
        self.assertEqual(self.s.settings()["mapHidden"], {self.project["id"]: [self.home["id"]]})
        self.assertNotIn(self.home["id"], self.w.map.boxes)
        shelf = self.w.findChild(QListWidget, "hiddenSections")
        self.assertEqual(shelf.item(0).text(), "Home · 2")
        shelf.itemClicked.emit(shelf.item(0))
        settle()
        self.assertEqual(self.s.settings()["mapHidden"], {})
        self.assertIn(self.home["id"], self.w.map.boxes)
        self.w.map.toggle_collapse(self.home["id"])
        settle()
        self.assertTrue(self.w.map.boxes[self.home["id"]]["collapsed"])
        self.assertFalse(self.w.grab().isNull())


if __name__ == "__main__":
    unittest.main()
