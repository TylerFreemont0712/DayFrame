"""Ticket templates: the built-in translation and admin templates, the email and admin kinds,
creating a template's tickets in one step, saved templates, the template dialog, the
Translate page's follow-ups and the assistant's template tools."""

import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from dayframe.core import kinds as K
from dayframe.core import templates as TP
from dayframe.core import ticket_stats as S
from dayframe.data.store import Store
from dayframe.integrations import assistant as A

BASE = Path("build/test-data")
TODAY = "2026-12-08"


class TemplateRulesTests(unittest.TestCase):
    def test_built_in_templates_are_valid_and_fill_their_blanks(self):
        keys = [t["key"] for t in TP.BUILTIN]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertTrue({"Translation", "Admin", "General"} <= {t["group"] for t in TP.BUILTIN})
        for template in TP.BUILTIN:
            values = {name: "Made-up " + name for name in TP.placeholders(template)}
            tickets = TP.instantiate(template, values, "p1", TODAY)
            self.assertNotIn("{", tickets[0]["title"], template["key"])
            for ticket in tickets:
                kind = K.ticket_kind(ticket["ticket_type"])
                self.assertEqual(K.clean_details(kind, ticket["details"]), ticket["details"])
            for child in tickets[1:]:
                self.assertEqual(child["parent_id"], tickets[0]["id"])

    def test_job_template_dates_follow_the_chosen_deadline(self):
        job = TP.find({"template": []}, "translation-job")
        self.assertEqual(TP.placeholders(job), ["document", "client"])
        tickets = TP.instantiate(job, {"document": "Manual", "client": "Acme"}, "p1", TODAY, "2026-12-20")
        self.assertEqual(tickets[0]["title"], "Translation job: Manual")
        self.assertEqual(tickets[0]["due_date"], "2026-12-20")
        # The template's own deadline is five days out; children move by the same seven days.
        self.assertEqual(tickets[1]["due_date"], "2026-12-15")
        self.assertEqual(tickets[-1]["title"], "Wait for feedback on Manual")
        self.assertEqual(tickets[-1]["details"], {"state": "waiting", "with": ["Acme"], "subject": "Manual"})
        empty = TP.instantiate(TP.find({"template": []}, "email-waiting"), {}, "p1", TODAY)
        self.assertEqual(empty[0]["title"], "Waiting")
        self.assertNotIn("with", empty[0]["details"])

    def test_email_and_admin_kinds_describe_and_wait(self):
        email = {
            "ticket_type": "email",
            "details": {"state": "waiting", "with": ["Kim"], "follow_up": "2026-12-11"},
        }
        self.assertEqual(
            K.summary(K.ticket_kind("email"), email, TODAY), "Waiting for a reply on Kim · follow up 12-11"
        )
        self.assertTrue(S.is_waiting(email))
        self.assertFalse(S.is_waiting({"ticket_type": "email", "details": {"state": "received"}}))
        self.assertTrue(S.is_waiting({"ticket_type": "admin", "details": {"state": "submitted"}}))
        with self.assertRaises(ValueError):
            K.clean_details(K.ticket_kind("email"), {"state": "lost"})


class TemplateStoreTests(unittest.TestCase):
    def setUp(self):
        self.s = Store(BASE / uuid.uuid4().hex)
        self.s.register("owner", "pw")
        self.p = self.s.command("project.save", {"name": "Work", "project_key": "WRK"})

    def tearDown(self):
        self.s.close()

    def test_create_many_is_all_or_nothing(self):
        tickets = TP.instantiate(
            TP.find({}, "translation-job"), {"document": "Guide", "client": "Acme"}, self.p["id"], TODAY
        )
        created = self.s.command("ticket.create_many", {"tickets": tickets})
        self.assertEqual(len(created), 6)
        self.assertEqual({t["parent_id"] for t in created[1:]}, {created[0]["id"]})
        broken = TP.instantiate(TP.find({}, "bug"), {"title": "Crash"}, self.p["id"], TODAY)
        broken.append({**broken[0], "id": uuid.uuid4().hex, "project_id": "missing"})
        with self.assertRaises(ValueError):
            self.s.command("ticket.create_many", {"tickets": broken})
        self.assertIsNone(self.s.read("ticket", broken[0]["id"]))
        with self.assertRaises(ValueError):
            self.s.command("ticket.create_many", {"tickets": []})

    def test_saved_templates_come_back_in_the_list(self):
        parent = self.s.command(
            "ticket.save",
            {
                "project_id": self.p["id"],
                "title": "Monthly report",
                "checklist": [{"text": "Send", "done": True}],
            },
        )
        self.s.command(
            "ticket.save", {"project_id": self.p["id"], "title": "Collect figures", "parent_id": parent["id"]}
        )
        snapshot = self.s.snapshot()
        children = [t for t in snapshot["ticket"] if t["parent_id"] == parent["id"]]
        self.s.command("template.save", TP.from_ticket(parent, children, "Monthly report"))
        found = TP.find(self.s.snapshot(), "Monthly report")
        self.assertEqual(found["group"], "Saved")
        tickets = TP.instantiate(found, {}, self.p["id"], TODAY)
        self.assertEqual([t["title"] for t in tickets], ["Monthly report", "Collect figures"])
        self.assertEqual(tickets[0]["checklist"], [{"text": "Send", "done": False}])


class TemplateToolTests(unittest.TestCase):
    def setUp(self):
        self.s = Store(BASE / uuid.uuid4().hex)
        self.s.register("owner", "pw")
        self.p = self.s.command("project.save", {"name": "Work", "project_key": "WRK"})

    def tearDown(self):
        self.s.close()

    def test_list_and_create_with_undo(self):
        ctx = A.Context(self.s.snapshot())
        listed = A.run_tool(ctx, "templates", {"group": "Admin"})
        self.assertIn("email-waiting", [t["key"] for t in listed["templates"]])
        out = A.run_tool(
            ctx,
            "create_from_template",
            {"template": "Translation job with follow-ups", "project": "WRK", "values": {"document": "FAQ"}},
        )
        self.assertIn("5 child tickets", out["proposed"])
        self.assertIn("client", out["note"])
        p = ctx.proposals[0]
        self.s.command(p["method"], p["payload"])
        after = self.s.read("ticket", p["record_id"])
        plan = A.undo_plan(p, None, after)
        self.assertEqual(plan["method"], "trash.delete")
        self.s.command(plan["method"], plan["payload"])
        self.assertEqual(sum(not t["archived"] for t in self.s.snapshot()["ticket"]), 0)
        # A later proposal in the same answer can refer to the new ticket.
        ctx = A.Context(self.s.snapshot())
        out = A.run_tool(
            ctx, "create_from_template", {"template": "bug", "project": "WRK", "values": {"title": "Crash"}}
        )
        follow = A.run_tool(ctx, "update_ticket", {"ticket": out["key"], "priority": "urgent"})
        self.assertIn("proposed", follow)


class TemplateUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from dayframe.ui.window import DayFrame

        self.s = Store(BASE / uuid.uuid4().hex)
        self.s.register("owner", "pw")
        self.p = self.s.command("project.save", {"name": "Work", "project_key": "WRK"})
        self.w = DayFrame(self.s)
        self.w.sync.persist_tokens = False
        self.w.show()
        self.app.processEvents()

    def tearDown(self):
        from PySide6.QtCore import QEvent

        self.w.close()
        self.w.deleteLater()
        self.app.processEvents()
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.s.close()

    def test_dialog_creates_the_tickets_and_undo_removes_them(self):
        from dayframe.ui.template_dialog import TemplateDialog

        dialog = TemplateDialog(self.w, self.p["id"], chosen="email-waiting")
        self.assertEqual(dialog.template()["key"], "email-waiting")
        self.assertEqual(set(dialog.fields), {"subject", "person"})
        dialog.fields["subject"].setText("Contract draft")
        dialog.fields["person"].setText("Kim")
        dialog.accept()
        self.app.processEvents()
        (ticket,) = [t for t in self.w.data["ticket"] if not t["archived"]]
        self.assertEqual(ticket["title"], "Waiting: Contract draft")
        self.assertEqual(ticket["ticket_type"], "email")
        self.assertTrue(ticket["due_date"])
        self.w.undo()
        self.assertTrue(self.s.read("ticket", ticket["id"])["deleted_at"])

    def test_follow_ups_go_under_the_job(self):
        from dayframe.ui.template_dialog import TemplateDialog

        job = self.s.command(
            "ticket.save",
            {
                "project_id": self.p["id"],
                "title": "Manual",
                "ticket_type": "translation",
                "details": {"client": "Acme"},
            },
        )
        self.w.refresh()
        seen = {}

        def run(dialog):
            seen["fields"] = {k: e.text() for k, e in dialog.fields.items()}
            dialog.accept()
            return 1

        with patch.object(TemplateDialog, "exec", run):
            self.w.job_follow_ups(self.w.find_ticket(job["id"]))
        self.assertEqual(seen["fields"], {"document": "Manual", "client": "Acme"})
        children = [t for t in self.s.list("ticket") if t["parent_id"] == job["id"]]
        self.assertEqual([c["title"] for c in children], ["Deliver: Manual"])


if __name__ == "__main__":
    unittest.main()
