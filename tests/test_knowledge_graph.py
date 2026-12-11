"""Knowledge's third phase: the graph of linked notes and merging person and client pages.
Every workspace here is made up under build/test-data."""

import math
import unittest
import uuid
from pathlib import Path
from unittest import mock

from dayframe.core import domain as D
from dayframe.data import knowledge as KD
from dayframe.data.store import Store
from dayframe.ui.views.note_graph import graph_layout

BASE = Path("build/test-data")


def workspace():
    s = Store(BASE / uuid.uuid4().hex)
    s.register("owner", "pw")
    p = s.command("project.save", {"name": "Harbor", "project_key": "HBR"})
    t = s.command("ticket.save", {"project_id": p["id"], "title": "Crane survey"})
    return s, p, t


class LayoutTests(unittest.TestCase):
    def test_layout_is_stable_and_pulls_links_together(self):
        nodes = ["a", "b", "c", "d", "e", "f"]
        edges = [("a", "b"), ("a", "c"), ("d", "e")]
        first = graph_layout(nodes, edges, center="a")
        self.assertEqual(first, graph_layout(nodes, edges, center="a"))
        self.assertEqual(first["a"], (0.0, 0.0))

        def gap(x, y):
            return math.dist(first[x], first[y])

        self.assertLess(gap("a", "b"), gap("b", "f"))
        self.assertLess(gap("d", "e"), gap("d", "a"))
        self.assertEqual(graph_layout([], []), {})
        # Without a centre the drawing is centred on the origin.
        free = graph_layout(nodes, edges)
        self.assertAlmostEqual(sum(x for x, _ in free.values()) / len(free), 0, delta=1)


class GraphTests(unittest.TestCase):
    def setUp(self):
        self.s, self.p, self.t = workspace()
        self.a = self.s.command(
            "note.save",
            {"title": "Crane vendors", "body": "See [[Port contacts]].\n", "project_id": self.p["id"]},
        )
        self.b = self.s.command(
            "note.save", {"title": "Port contacts", "body": "Ask about [[Tide tables]].\n"}
        )
        self.c = self.s.command("note.save", {"title": "Tide tables", "body": "Nothing linked.\n"})
        self.lonely = self.s.command("note.save", {"title": "Lonely", "body": "No links.\n"})

    def tearDown(self):
        self.s.close()

    def test_graph_around_a_note_and_of_everything(self):
        brain = KD.brain(self.s)
        project = D.note_id("project", self.p["id"])
        near = brain.graph(self.a["id"], 1)
        ids = {n["id"] for n in near["nodes"]}
        self.assertEqual(near["center"], self.a["id"])
        self.assertIn(self.b["id"], ids)
        self.assertIn(project, ids)
        self.assertNotIn(self.c["id"], ids)
        self.assertIn(tuple(sorted((self.a["id"], self.b["id"]))), near["edges"])
        two = {n["id"] for n in brain.graph(self.a["id"], 2)["nodes"]}
        self.assertIn(self.c["id"], two)
        everything = brain.graph()
        ids = {n["id"] for n in everything["nodes"]}
        self.assertTrue({self.a["id"], self.b["id"], self.c["id"], project} <= ids)
        self.assertNotIn(self.lonely["id"], ids)
        self.assertIsNone(everything["center"])
        small = brain.graph(None, 1, limit=2)
        self.assertTrue(small["cut"])
        self.assertEqual(len(small["nodes"]), 2)
        self.assertTrue(all(a in {n["id"] for n in small["nodes"]} for a, _ in small["edges"]))


class MergeTests(unittest.TestCase):
    def setUp(self):
        self.s, self.p, self.t = workspace()
        self.dana = self.s.command(
            "note.save",
            {
                "id": "person:dana smith",
                "title": "Dana Smith",
                "body": "Prefers mornings.\n",
                "tags": ["client"],
            },
        )
        self.short = self.s.command(
            "note.save",
            {"id": "person:d. smith", "title": "D. Smith", "body": "Phone first.\n", "tags": ["vendor"]},
        )
        # A meeting note naming the short spelling.
        self.s.command(
            "note.save", {"id": D.note_id("ticket", self.t["id"]), "body": "Attendees: D. Smith, Lee Park\n"}
        )

    def tearDown(self):
        self.s.close()

    def test_merge_keeps_names_text_and_undoes(self):
        result = self.s.command("note.merge", {"source": "person:d. smith", "target": "person:dana smith"})
        merged = self.s.read("note", "person:dana smith")
        self.assertEqual(merged["details"]["aliases"], ["D. Smith"])
        self.assertIn("## From D. Smith", merged["body"])
        self.assertIn("Phone first.", merged["body"])
        self.assertEqual(merged["tags"], ["client", "vendor"])
        self.assertTrue(self.s.read("note", "person:d. smith")["archived"])
        brain = KD.brain(self.s)
        self.assertNotIn("person:d. smith", brain.headers)
        self.assertEqual(brain.resolve("D. Smith"), "person:dana smith")
        self.assertIn("person:lee park", brain.headers)
        self.s.command("note.unmerge", result["undo"])
        self.assertEqual(self.s.read("note", "person:dana smith")["body"], "Prefers mornings.\n")
        self.assertFalse(self.s.read("note", "person:dana smith")["details"].get("aliases"))
        self.assertFalse(self.s.read("note", "person:d. smith")["archived"])
        self.assertIn("person:d. smith", KD.brain(self.s).headers)

    def test_merge_into_a_page_made_from_a_name(self):
        result = self.s.command(
            "note.merge",
            {"source": "person:d. smith", "target": "person:lee park", "target_title": "Lee Park"},
        )
        self.assertEqual(self.s.read("note", "person:lee park")["title"], "Lee Park")
        self.s.command("note.unmerge", result["undo"])
        self.assertTrue(self.s.read("note", "person:lee park")["archived"])
        self.assertIn("person:lee park", KD.brain(self.s).headers)
        for bad in ({"source": "person:a", "target": "person:a"}, {"source": "note:x", "target": "person:a"}):
            with self.assertRaises(ValueError):
                self.s.command("note.merge", bad)


class GraphPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from dayframe.ui.window import DayFrame

        self.s, self.p, self.t = workspace()
        self.a = self.s.command("note.save", {"title": "Crane vendors", "body": "See [[Port contacts]].\n"})
        self.b = self.s.command("note.save", {"title": "Port contacts", "body": "Ring first.\n"})
        self.s.command("note.save", {"id": "person:dana smith", "title": "Dana Smith", "body": ""})
        self.s.command("note.save", {"id": "person:d. smith", "title": "D. Smith", "body": "Phone first.\n"})
        self.w = DayFrame(self.s)
        self.w.sync.persist_tokens = False
        self.w.show()
        self.settle()

    def tearDown(self):
        from PySide6.QtCore import QEvent

        self.w.close()
        self.w.deleteLater()
        self.app.processEvents()
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.s.close()

    def settle(self):
        for _ in range(4):
            self.app.processEvents()

    def test_graph_opens_notes(self):
        from dayframe.ui.views.note_graph import NoteGraph

        self.w.navigate("Knowledge")
        self.w.open_note(self.a["id"])
        self.settle()
        self.w.open_graph()
        self.settle()
        views = [v for v in self.w.findChildren(NoteGraph) if v.isVisible()]
        self.assertEqual(len(views), 1)
        self.assertEqual(set(views[0].dots), {self.a["id"], self.b["id"]})
        views[0].highlight(self.b["id"])
        self.w.set_graph_option("knowledge_graph_scope", "all")
        self.settle()
        view = [v for v in self.w.findChildren(NoteGraph) if v.isVisible()][0]
        view.note_clicked.emit(self.b["id"])
        self.settle()
        self.assertEqual(self.w.knowledge_mode, "")
        self.assertEqual(self.w.current_note_id(), self.b["id"])

    def test_merge_and_other_names(self):
        self.w.navigate("Knowledge")
        self.w.merge_people("person:d. smith", "person:dana smith")
        self.settle()
        self.assertEqual(self.w.current_note_id(), "person:dana smith")
        self.assertEqual(self.w.brain().resolve("D. Smith"), "person:dana smith")
        self.w.undo()
        self.assertIn("person:d. smith", self.w.brain().headers)
        with mock.patch(
            "dayframe.ui.window.knowledge_graph.ask_text", return_value="Dana S., Dana Smith, DS"
        ):
            self.w.edit_aliases("person:dana smith")
        self.assertEqual(self.s.read("note", "person:dana smith")["details"]["aliases"], ["Dana S.", "DS"])
        self.assertEqual(self.w.brain().resolve("DS"), "person:dana smith")


if __name__ == "__main__":
    unittest.main()
