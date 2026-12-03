"""Map geometry rules and layout-only map commands."""

import unittest
import uuid
from pathlib import Path

from dayframe.core import map_layout as ML
from dayframe.data.store import Store

BASE = Path("build/test-data")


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


if __name__ == "__main__":
    unittest.main()
