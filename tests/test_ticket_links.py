"""Blockers, blocked tickets and related tickets: rules, the set_links command, sync and the dialogs."""

import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QApplication, QDialog, QLabel

from dayframe.core import domain as D
from dayframe.data.store import Store
from dayframe.sync.client import Sync
from dayframe.sync.hub import Hub
from dayframe.ui.link_dialogs import LinkChoiceDialog, TicketPickerDialog
from dayframe.ui.views.kanban import TicketList
from dayframe.ui.window import DayFrame

BASE = Path("build/test-data")
APP = QApplication.instance() or QApplication([])


def settle():
    for _ in range(4):
        APP.processEvents()


def chain(**dependencies):
    return [{"id": key, "dependencies": list(value)} for key, value in dependencies.items()]


class LinkRuleTests(unittest.TestCase):
    def test_prerequisites_and_dependents_follow_the_whole_chain(self):
        tickets = chain(a="", b="a", c="b", d="")
        self.assertEqual(D.prerequisites(tickets, "c"), {"a", "b"})
        self.assertEqual(D.dependents(tickets, "a"), {"b", "c"})
        self.assertEqual(D.dependents(tickets, "d"), set())
        # A blocker of c must not already wait on c; c may not block its own prerequisites.
        self.assertEqual(D.link_conflicts(tickets, "a", "blocked_by"), {"b", "c"})
        self.assertEqual(D.link_conflicts(tickets, "c", "blocks"), {"a", "b"})
        self.assertEqual(D.link_conflicts(tickets, "c", "related"), set())

    def test_links_of_each_kind(self):
        tickets = chain(a="", b="a", c="a")
        relations = [
            {"ticket_id": "a", "other_id": "d", "archived": 0},
            {"ticket_id": "c", "other_id": "a", "archived": 0},
            {"ticket_id": "a", "other_id": "e", "archived": 1},
        ]
        self.assertEqual(D.ticket_links(tickets, relations, "b", "blocked_by"), ["a"])
        self.assertEqual(D.ticket_links(tickets, relations, "a", "blocks"), ["b", "c"])
        self.assertEqual(D.ticket_links(tickets, relations, "a", "related"), ["d", "c"])
        self.assertEqual(D.ticket_links(tickets, relations, "missing", "blocked_by"), [])

    def test_blocked_text_counts_open_blockers(self):
        done = {"title": "Done", "status": "done"}
        open_ = {"title": "Open", "status": "ready"}
        self.assertEqual(D.blocking_summary([]), "")
        self.assertEqual(D.blocking_summary([done]), "")
        self.assertEqual(D.blocking_summary([open_]), "Blocked")
        self.assertEqual(D.blocking_summary([open_, done, open_, done, done]), "Blocked · 2 of 5 open")
        text = D.blockers_text([open_, done], lambda b: b["title"][0])
        self.assertEqual(text, "Blockers: 1 of 2 open\n• O  Open\n✓ D  Done")
        self.assertEqual(D.blockers_text([], str), "")


class LinkStoreTests(unittest.TestCase):
    def setUp(self):
        self.s = Store(BASE / uuid.uuid4().hex)
        self.s.register("owner", "pw")
        self.project = self.s.command("project.save", {"name": "Links", "project_key": "LNK"})
        self.a, self.b, self.c = (self.ticket(title) for title in "ABC")

    def tearDown(self):
        self.s.close()

    def ticket(self, title, project=None):
        project = project or self.project
        return self.s.command("ticket.save", {"project_id": project["id"], "title": title})

    def links(self, ticket, kind, others):
        return self.s.command(
            "ticket.set_links",
            {"ticket_id": ticket["id"], "kind": kind, "other_ids": [o["id"] for o in others]},
        )

    def deps(self, ticket):
        # The store keeps dependencies as a set, so their order is not meaningful.
        return sorted(self.s.read("ticket", ticket["id"])["dependencies"])

    def test_blockers_are_saved_as_one_list_and_cycles_are_refused(self):
        a, b, c = self.a, self.b, self.c
        result = self.links(c, "blocked_by", [a, b, a])
        self.assertEqual(result["other_ids"], [a["id"], b["id"]])
        self.assertEqual(self.deps(c), sorted([a["id"], b["id"]]))
        pending = self.s.snapshot()["pending"]
        # c waits for b, so c cannot also block b; nothing of the refused change is kept.
        with self.assertRaises(ValueError):
            self.links(c, "blocks", [a, b])
        self.assertEqual((self.deps(a), self.deps(b)), ([], []))
        self.assertEqual(self.s.snapshot()["pending"], pending)
        # A blocker that was archived stays when the visible list is cleared.
        self.s.command("ticket.save", {"id": a["id"], "archived": 1})
        self.links(c, "blocked_by", [])
        self.assertEqual(self.deps(c), [a["id"]])
        with self.assertRaises(ValueError):
            self.links(c, "blocked_by", [a])
        with self.assertRaises(ValueError):
            self.links(c, "blocked_by", [c])
        other = self.s.command("project.save", {"name": "Other"})
        with self.assertRaises(ValueError):
            self.links(c, "related", [self.ticket("X", other)])
        with self.assertRaises(ValueError):
            self.s.command("ticket.set_links", {"ticket_id": c["id"], "kind": "parent", "other_ids": []})

    def test_blocked_tickets_and_related_tickets_are_kept_in_step(self):
        a, b, c = self.a, self.b, self.c
        self.links(a, "blocks", [b, c])
        self.assertEqual((self.deps(b), self.deps(c)), ([a["id"]], [a["id"]]))
        self.links(a, "blocks", [c])
        self.assertEqual((self.deps(b), self.deps(c)), ([], [a["id"]]))
        self.links(a, "related", [b, c])
        relations = self.s.list("relation")
        self.assertEqual(len(relations), 2)
        self.assertTrue(all(r["id"] == ":".join(sorted((r["ticket_id"], r["other_id"]))) for r in relations))
        # Clearing b's related list archives the shared record; adding it back reuses it.
        self.links(b, "related", [])
        self.assertEqual(
            D.ticket_links(self.s.list("ticket"), self.s.list("relation"), a["id"], "related"), [c["id"]]
        )
        self.links(a, "related", [b])
        self.assertEqual(len(self.s.list("relation")), 2)
        self.assertEqual(
            D.ticket_links(self.s.list("ticket"), self.s.list("relation"), a["id"], "related"), [b["id"]]
        )


class LinkSyncTests(unittest.TestCase):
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

    def test_blockers_and_related_tickets_reach_the_other_device(self):
        project = self.a.command("project.save", {"name": "P"})
        main, one, two = (
            self.a.command("ticket.save", {"project_id": project["id"], "title": t}) for t in "MOT"
        )
        self.a.command(
            "ticket.set_links",
            {"ticket_id": main["id"], "kind": "blocked_by", "other_ids": [one["id"], two["id"]]},
        )
        self.a.command(
            "ticket.set_links", {"ticket_id": one["id"], "kind": "related", "other_ids": [two["id"]]}
        )
        self.run_ok(self.sa)
        self.run_ok(self.sb)
        self.assertEqual(
            sorted(self.b.read("ticket", main["id"])["dependencies"]), sorted([one["id"], two["id"]])
        )
        tickets, relations = self.b.list("ticket"), self.b.list("relation")
        self.assertEqual(D.ticket_links(tickets, relations, two["id"], "related"), [one["id"]])
        self.b.command("ticket.set_links", {"ticket_id": two["id"], "kind": "related", "other_ids": []})
        self.run_ok(self.sb)
        self.run_ok(self.sa)
        self.assertEqual(
            D.ticket_links(self.a.list("ticket"), self.a.list("relation"), one["id"], "related"), []
        )


class LinkDialogTests(unittest.TestCase):
    def test_the_link_choice_names_each_relation_and_explains_unavailable_ones(self):
        dialog = LinkChoiceDialog(None, ["T-a"], "T-c", {"blocks": "would create a dependency cycle"})
        self.assertFalse(dialog.options["blocks"].isEnabled())
        self.assertIn("would create a dependency cycle", dialog.options["blocks"].text())
        self.assertEqual(dialog.choice(), "blocked_by")
        self.assertEqual(dialog.options["child"].text(), "T-a becomes a child of T-c")
        dialog.options["related"].setChecked(True)
        self.assertEqual(dialog.choice(), "related")
        dialog.deleteLater()
        many = LinkChoiceDialog(
            None, ["T-a", "T-b"], "T-c", {"parent": "a ticket has one parent"}, "• T-a\n• T-b"
        )
        self.assertEqual(many.options["blocks"].text(), "2 tickets block T-c")
        self.assertEqual(many.choice(), "blocks")
        many.deleteLater()

    def test_the_picker_searches_ticks_and_greys_out_loops(self):
        choices = [("a", "LNK-1  Alpha"), ("b", "LNK-2  Beta"), ("c", "LNK-3  Gamma")]
        dialog = TicketPickerDialog(None, "LNK-4", "blocked_by", choices, ["b"], {"c"})
        self.assertEqual(dialog.windowTitle(), "Blockers of LNK-4")
        self.assertEqual(dialog.chosen_ids(), ["b"])
        self.assertEqual(dialog.summary.text(), "1 chosen")
        alpha, beta, gamma = dialog.items()
        self.assertFalse(gamma.flags() & Qt.ItemIsEnabled)
        alpha.setCheckState(Qt.Checked)
        self.assertEqual(dialog.chosen_ids(), ["a", "b"])
        self.assertEqual(dialog.summary.text(), "2 chosen")
        dialog.search.setText("lnk-1")
        self.assertEqual([item.isHidden() for item in dialog.items()], [False, True, True])
        dialog.search.setText("")
        self.assertFalse(beta.isHidden())
        dialog.deleteLater()


class LinkWindowTests(unittest.TestCase):
    def setUp(self):
        self.s = Store(BASE / uuid.uuid4().hex)
        self.s.register("owner", "pw")
        self.project = self.s.command("project.save", {"name": "Links", "project_key": "LNK"})
        self.home = self.s.command("section.save", {"project_id": self.project["id"], "name": "Home"})
        self.cards = [
            self.s.command("ticket.save", {"project_id": self.project["id"], "title": t}) for t in "AB"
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

    def test_related_tickets_from_the_picker_show_on_the_map_and_the_ticket_page(self):
        a, b = self.cards
        with patch("dayframe.ui.window.projects.TicketPickerDialog") as picker:
            picker.return_value.exec.return_value = QDialog.Accepted
            picker.return_value.chosen_ids.return_value = [b["id"]]
            self.w.edit_links(a, "related")
        name, kind, choices, chosen, unavailable = picker.call_args[0][1:]
        self.assertEqual((name, kind, chosen, unavailable), (self.w.ticket_key(a), "related", [], set()))
        self.assertEqual([c[0] for c in choices], [b["id"]])
        settle()
        self.assertEqual(D.ticket_links([], self.s.list("relation"), a["id"], "related"), [b["id"]])
        self.assertTrue(any(r["path"].toolTip() == "Related" for r in self.w.map.edge_records))
        self.w.open_ticket_details(a["id"])
        settle()
        self.assertTrue(any(w.text() == "Related" and w.isVisible() for w in self.w.findChildren(QLabel)))
        self.w.undo()
        settle()
        self.assertEqual(D.ticket_links([], self.s.list("relation"), a["id"], "related"), [])

    def test_kanban_cards_count_open_blockers(self):
        a, b = self.cards
        main = self.s.command("ticket.save", {"project_id": self.project["id"], "title": "Main"})
        self.s.command("ticket.save", {"id": b["id"], "status": "done"})
        self.w.execute(
            "ticket.set_links",
            {"ticket_id": main["id"], "kind": "blocked_by", "other_ids": [a["id"], b["id"]]},
        )
        self.assertEqual(self.w.blocked_note(self.w.find_ticket(main["id"])), "Blocked · 1 of 2 open")
        self.w.change_project_view("Kanban")
        settle()
        items = [
            lane.item(i)
            for lane in self.w.findChildren(TicketList)
            if lane.isVisible()
            for i in range(lane.count())
        ]
        card = next(item for item in items if item.data(Qt.UserRole) == main["id"])
        self.assertIn("Blockers: 1 of 2 open", card.toolTip())
        self.assertIn("✓ " + self.w.ticket_key(b), card.toolTip())

    def test_blockers_from_the_picker_can_be_undone(self):
        a, b = self.cards
        with patch("dayframe.ui.window.projects.TicketPickerDialog") as picker:
            picker.return_value.exec.return_value = QDialog.Accepted
            picker.return_value.chosen_ids.return_value = [b["id"]]
            self.w.edit_links(a, "blocked_by")
        settle()
        self.assertEqual(self.s.read("ticket", a["id"])["dependencies"], [b["id"]])
        self.assertTrue(self.w.blocked(self.s.read("ticket", a["id"])))
        # b now blocks a, so a is greyed out when choosing b's blockers.
        with patch("dayframe.ui.window.projects.TicketPickerDialog") as picker:
            picker.return_value.exec.return_value = QDialog.Rejected
            self.w.edit_links(self.s.read("ticket", b["id"]), "blocked_by")
        self.assertEqual(picker.call_args[0][5], {a["id"]})
        self.w.undo()
        settle()
        self.assertEqual(self.s.read("ticket", a["id"])["dependencies"], [])


if __name__ == "__main__":
    unittest.main()
