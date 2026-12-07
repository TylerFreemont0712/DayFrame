"""The local AI assistant: the loopback-only client, its tools and proposals, stored
conversations, the Assistant page and the weekly summary draft. A fake OpenAI-compatible
server stands in for LLMLauncher's llama-server; no test talks to a real model."""

import json
import sqlite3
import threading
import time
import unittest
import uuid
from contextlib import closing
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

from dayframe.core import preferences as PREFS
from dayframe.data.store import MAX_CHATS, SCHEMA_VERSION, Store
from dayframe.integrations import assistant as A
from dayframe.integrations import llm

BASE = Path("build/test-data")
TOKYO = ZoneInfo("Asia/Tokyo")


class FakeModel:
    """An OpenAI-compatible server on 127.0.0.1 that answers from a script.

    A request with "stream": true gets the answer as chunked server-sent events, in pieces,
    like llama-server; a step with "hold" sends its first piece and then waits for release,
    and "plain" answers that step with JSON even when streaming was asked for. With
    close_connections every answer says "Connection: close", as llama-server's do."""

    def __init__(self, models=(("test-model", "loaded"),)):
        self.models = list(models)
        self.script = []
        self.requests = []
        self.release = threading.Event()
        self.close_connections = False
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def stream(self, step):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.closing()
                self.end_headers()

                def send(data):
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
                    self.wfile.flush()

                def halves(text):
                    return [text[: len(text) // 2], text[len(text) // 2 :]]

                pieces = [{"reasoning_content": t} for t in halves(step.get("reasoning", "")) if t]
                pieces += [{"content": t} for t in halves(step.get("content", "")) if t]
                for i, (name, arguments) in enumerate(step.get("tool_calls", [])):
                    pieces.append(
                        {
                            "tool_calls": [
                                {"index": i, "id": "call-%d" % i, "function": {"name": name, "arguments": ""}}
                            ]
                        }
                    )
                    pieces += [
                        {"tool_calls": [{"index": i, "function": {"arguments": t}}]}
                        for t in halves(json.dumps(arguments))
                    ]
                for n, delta in enumerate(pieces):
                    send(
                        ("data: " + json.dumps({"choices": [{"index": 0, "delta": delta}]}) + "\n\n").encode()
                    )
                    if n == 0 and step.get("hold"):
                        fake.release.wait(10)
                send(b"data: [DONE]\n\n")
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()

            def reply(self, status, payload):
                body = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.closing()
                self.end_headers()
                self.wfile.write(body)

            def closing(self):
                if fake.close_connections:
                    self.send_header("Connection", "close")
                    self.close_connection = True

            def do_GET(self):
                if self.path != "/v1/models":
                    return self.reply(404, {"error": {"message": "not found"}})
                data = [{"id": name, "status": {"value": state}} for name, state in fake.models]
                self.reply(200, {"object": "list", "data": data})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.requests.append(body)
                step = fake.script.pop(0) if fake.script else {"content": "Done."}
                if step.get("wait"):
                    fake.release.wait(10)
                if step.get("status"):
                    return self.reply(step["status"], {"error": {"message": step.get("message", "")}})
                if body.get("stream") and not step.get("plain"):
                    return self.stream(step)
                message = {"role": "assistant", "content": step.get("content", "")}
                if step.get("tool_calls"):
                    message["tool_calls"] = [
                        {
                            "id": "call-%d" % i,
                            "type": "function",
                            "function": {"name": name, "arguments": json.dumps(arguments)},
                        }
                        for i, (name, arguments) in enumerate(step["tool_calls"])
                    ]
                if step.get("reasoning"):
                    message["reasoning_content"] = step["reasoning"]
                self.reply(200, {"choices": [{"message": message}]})

        class Server(ThreadingHTTPServer):
            def handle_error(self, request, client_address):
                pass  # the client hung up on purpose (Stop)

        self.server = Server(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = "http://127.0.0.1:%d/v1" % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.release.set()
        self.server.shutdown()
        self.server.server_close()


def unused_url():
    import socket

    with closing(socket.socket()) as s:
        s.bind(("127.0.0.1", 0))
        return "http://127.0.0.1:%d/v1" % s.getsockname()[1]


def workspace(store):
    project = store.command("project.save", {"name": "Work", "project_key": "WRK"})
    report = store.command(
        "ticket.save",
        {
            "project_id": project["id"],
            "title": "Quarterly report",
            "due_date": "2026-12-09",
            "labels": ["finance"],
        },
    )
    store.command("ticket.save", {"project_id": project["id"], "title": "Fix login page", "status": "ready"})
    store.command("ticket.save", {"project_id": project["id"], "title": "Old idea", "status": "done"})
    store.command(
        "event.save",
        {"title": "Team meeting", "date": "2026-12-08", "start_time": "10:00", "end_time": "11:00"},
    )
    return project, report


NOW = int(datetime(2026, 12, 7, 14, 0, tzinfo=TOKYO).timestamp() * 1000)


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeModel(models=(("big-model", "unloaded"), ("test-model", "loaded")))

    def tearDown(self):
        self.fake.close()

    def test_only_addresses_on_this_computer_are_accepted(self):
        for good in ("http://127.0.0.1:9931/v1", "http://localhost:8080/v1/", "https://[::1]:9/v1", ""):
            llm.check_address(good)
        for bad in (
            "http://192.168.1.20:9931/v1",
            "https://api.example.com/v1",
            "ftp://127.0.0.1/",
            "http://u:p@127.0.0.1/",
        ):
            with self.assertRaises(ValueError):
                llm.check_address(bad)
        PREFS.validate({"aiUrl": "http://127.0.0.1:9931/v1", "aiModel": "m", "aiLauncher": r"E:\LLMLauncher"})
        with self.assertRaisesRegex(ValueError, "on this computer"):
            PREFS.validate({"aiUrl": "http://10.0.0.5:9931/v1"})

    def test_status_prefers_the_loaded_model(self):
        status = llm.Client(self.fake.url).status()
        self.assertTrue(status["running"])
        self.assertEqual(status["models"], ["big-model", "test-model"])
        self.assertEqual(status["model"], "test-model")
        self.assertEqual(llm.Client(self.fake.url, "big-model").status()["model"], "big-model")
        stopped = llm.Client(unused_url()).status()
        self.assertFalse(stopped["running"])
        self.assertIn("not running", stopped["error"])

    def test_chat_reads_tool_calls_and_drops_thinking(self):
        self.fake.script = [
            {"content": "<think>hmm</think>Hello", "tool_calls": [("find_tickets", {"text": "report"})]},
        ]
        result = llm.Client(self.fake.url, "test-model").chat(
            [{"role": "user", "content": "hi"}], tools=A.schemas()
        )
        self.assertEqual(result["content"], "Hello")
        self.assertEqual(result["reasoning"], "<think>hmm</think>")
        self.assertEqual(
            result["tool_calls"], [{"id": "call-0", "name": "find_tickets", "arguments": {"text": "report"}}]
        )
        sent = self.fake.requests[-1]
        self.assertEqual(sent["model"], "test-model")
        self.assertEqual(sent["tool_choice"], "auto")
        self.assertIn("create_ticket", [t["function"]["name"] for t in sent["tools"]])

    def test_server_errors_and_abort(self):
        self.fake.script = [{"status": 500, "message": "context full"}]
        with self.assertRaisesRegex(llm.LocalModelError, "context full"):
            llm.Client(self.fake.url).chat([{"role": "user", "content": "hi"}])
        client = llm.Client(self.fake.url)
        self.fake.script = [{"wait": True}]
        threading.Timer(0.3, client.abort).start()
        started = time.monotonic()
        with self.assertRaises(llm.Aborted):
            client.chat([{"role": "user", "content": "slow"}])
        self.assertLess(time.monotonic() - started, 5)

    def test_answers_read_when_the_server_closes_each_connection(self):
        # llama-server ends every answer with "Connection: close"; http.client then closes its
        # socket at once, and the answer must still be read from the open socket file.
        self.fake.close_connections = True
        self.fake.script = [{"reasoning": "Small sum.", "content": "391"}, {"content": "Plain 391."}]
        client = llm.Client(self.fake.url)
        pieces = []
        streamed = client.chat(
            [{"role": "user", "content": "17*23?"}], on_delta=lambda k, t: pieces.append(k)
        )
        self.assertEqual((streamed["content"], streamed["reasoning"]), ("391", "Small sum."))
        self.assertIn("reasoning", pieces)
        self.assertEqual(client.chat([{"role": "user", "content": "again"}])["content"], "Plain 391.")
        self.assertTrue(client.status()["running"])

    def test_a_streamed_answer_arrives_in_pieces_and_stops_on_abort(self):
        self.fake.script = [
            {
                "reasoning": "The owner wants the report.",
                "content": "Let me look.",
                "tool_calls": [("find_tickets", {"text": "report"})],
            }
        ]
        pieces = []
        result = llm.Client(self.fake.url).chat(
            [{"role": "user", "content": "hi"}], on_delta=lambda kind, text: pieces.append((kind, text))
        )
        self.assertTrue(self.fake.requests[-1]["stream"])
        self.assertEqual(result["reasoning"], "The owner wants the report.")
        self.assertEqual(result["content"], "Let me look.")
        self.assertEqual(
            result["tool_calls"], [{"id": "call-0", "name": "find_tickets", "arguments": {"text": "report"}}]
        )
        self.assertEqual([k for k, _ in pieces], ["reasoning", "reasoning", "content", "content"])
        # A server that does not stream answers with JSON, which reads the same.
        self.fake.script = [{"content": "Plain.", "plain": True}]
        self.assertEqual(
            llm.Client(self.fake.url).chat([{"role": "user", "content": "hi"}], on_delta=lambda *_: None)[
                "content"
            ],
            "Plain.",
        )
        # Stop wakes a read that waits in the middle of a streamed answer.
        client = llm.Client(self.fake.url)
        self.fake.script = [{"reasoning": "Thinking for a long time", "hold": True}]
        threading.Timer(0.3, client.abort).start()
        started = time.monotonic()
        with self.assertRaises(llm.Aborted):
            client.chat([{"role": "user", "content": "slow"}], on_delta=lambda *_: None)
        self.assertLess(time.monotonic() - started, 5)

    def test_launcher_command_needs_the_launcher_and_its_environment(self):
        folder = BASE / uuid.uuid4().hex
        folder.mkdir(parents=True)
        self.assertIsNone(llm.launcher_command(folder))
        (folder / "launcher.pyw").write_text("")
        self.assertIsNone(llm.launcher_command(folder))
        scripts = folder / ".venv" / ("Scripts" if llm.sys.platform == "win32" else "bin")
        scripts.mkdir(parents=True)
        python = scripts / ("pythonw.exe" if llm.sys.platform == "win32" else "python3")
        python.write_text("")
        self.assertEqual(llm.launcher_command(folder), [str(python), str(folder / "launcher.pyw")])
        with self.assertRaisesRegex(ValueError, "not found"):
            llm.start_launcher(BASE / "missing-launcher")


class ToolTests(unittest.TestCase):
    def setUp(self):
        self.s = Store(BASE / uuid.uuid4().hex)
        self.s.register("owner", "pw")
        self.project, self.report = workspace(self.s)
        self.key = "WRK-" + self.report["id"][:6].upper()

    def tearDown(self):
        self.s.close()

    def context(self):
        return A.Context(self.s.snapshot(), NOW)

    def test_read_tools_answer_from_the_snapshot(self):
        ctx = self.context()
        overview = A.run_tool(ctx, "overview", {})
        self.assertEqual(overview["now"], "2026-12-07 14:00")
        self.assertEqual(overview["projects"], [{"name": "Work", "key": "WRK", "open_tickets": 2}])
        self.assertEqual([t["key"] for t in overview["due_this_week"]], [self.key])
        found = A.run_tool(ctx, "find_tickets", {"text": "report"})
        self.assertEqual(found["count"], 1)
        self.assertEqual(found["tickets"][0]["status"], "Not Started")
        self.assertEqual(
            A.run_tool(ctx, "find_tickets", {"status": "in progress"})["tickets"][0]["title"],
            "Fix login page",
        )
        self.assertEqual(A.run_tool(ctx, "find_tickets", {})["count"], 2)
        self.assertEqual(A.run_tool(ctx, "find_tickets", {"include_done": True})["count"], 3)
        ticket = A.run_tool(ctx, "get_ticket", {"ticket": self.key.replace("-", " · ")})
        self.assertEqual(ticket["title"], "Quarterly report")
        self.assertEqual(ticket["labels"], ["finance"])
        week = A.run_tool(ctx, "calendar", {"start": "2026-12-06", "end": "2026-12-12"})
        self.assertEqual([i["title"] for i in week["items"]], ["Team meeting", "Due · Quarterly report"])
        self.assertIn("error", A.run_tool(ctx, "calendar", {"start": "2026-01-01", "end": "2026-06-01"}))
        report = A.run_tool(ctx, "time_report", {})
        self.assertEqual(report["week_start"], "2026-12-06")
        self.assertIn("error", A.run_tool(ctx, "get_ticket", {"ticket": "WRK-000000"}))
        self.assertIn("error", A.run_tool(ctx, "no_such_tool", {}))

    def test_translation_jobs_show_where_each_job_stands(self):
        for title, client, status, details in (
            ("Manual", "Acme", "ready", {"segments": 40, "translated": 40, "approved": 10, "qa_issues": 2}),
            ("Menu", "Kaiju Games", "ready", {}),
            ("Letter", "Acme", "done", {"segments": 5, "translated": 5, "approved": 5}),
        ):
            if details:
                details["locforge_document"] = "7"
            self.s.command(
                "ticket.save",
                {
                    "project_id": self.project["id"],
                    "title": title,
                    "status": status,
                    "due_date": "2026-12-10" if title == "Manual" else "",
                    "estimate_min": 90,
                    "ticket_type": "translation",
                    "details": {"client": client, "direction": "ja>en", **details},
                },
            )
        ctx = self.context()
        jobs = A.run_tool(ctx, "translation_jobs", {})
        self.assertEqual([j["title"] for j in jobs["jobs"]], ["Manual", "Menu"])
        manual, menu = jobs["jobs"]
        self.assertEqual(manual["state"], "Reviewing")
        self.assertEqual(manual["approved_percent"], 25)
        self.assertEqual(manual["qa_issues"], 2)
        self.assertEqual(
            (manual["due"], manual["direction"], manual["estimate"]), ("2026-12-10", "JA→EN", "1h 30m")
        )
        self.assertEqual(menu["state"], "Not in LocForge")
        self.assertNotIn("lines", menu)
        acme = A.run_tool(ctx, "translation_jobs", {"client": "acme", "include_delivered": True})
        self.assertEqual(sorted(j["state"] for j in acme["jobs"]), ["Delivered", "Reviewing"])
        self.assertEqual(
            A.activity_line("translation_jobs", {}, acme), "Looked up translation jobs (2 found)"
        )

    def test_sessions_and_work_blocks_can_be_found_changed_and_removed(self):
        def ms(day, clock):
            return int(datetime.fromisoformat(day + "T" + clock).replace(tzinfo=TOKYO).timestamp() * 1000)

        runaway = self.s.command(
            "time.add",
            {
                "ticket_id": self.report["id"],
                "start_at": ms("2026-12-01", "15:32"),
                "end_at": ms("2026-12-06", "09:31"),
            },
        )
        real = self.s.command(
            "time.add",
            {
                "ticket_id": self.report["id"],
                "start_at": ms("2026-12-01", "14:03"),
                "end_at": ms("2026-12-01", "15:31"),
            },
        )
        block = self.s.command(
            "block.save",
            {
                "ticket_id": self.report["id"],
                "date": "2026-12-08",
                "start_time": "10:00",
                "end_time": "11:00",
            },
        )
        ctx = self.context()
        self.assertEqual(A.run_tool(ctx, "overview", {})["sessions_to_review"], 1)
        found = A.run_tool(ctx, "find_sessions", {"needs_review": True})
        self.assertEqual([s["id"] for s in found["sessions"]], [runaway["id"]])
        self.assertEqual(found["sessions"][0]["minutes"], 6839)  # Tue 15:32 to Sun 09:31
        self.assertEqual(
            A.run_tool(ctx, "find_sessions", {"start": "2026-12-01", "end": "2026-12-01"})["count"], 2
        )
        self.assertEqual(A.run_tool(ctx, "find_sessions", {"general": True})["count"], 0)
        moved = A.run_tool(ctx, "update_session", {"session": runaway["id"][:8], "end": "2026-12-01 18:00"})
        self.assertIn("2026-12-01 15:32–18:00", moved["proposed"])
        self.assertIn(
            "error", A.run_tool(ctx, "update_session", {"session": real["id"], "end": "2026-12-01 13:00"})
        )
        removed = A.run_tool(ctx, "remove_sessions", {"sessions": [runaway["id"], real["id"]]})
        self.assertEqual(removed["proposed"].count("Remove session"), 2)
        week = A.run_tool(ctx, "calendar", {"start": "2026-12-06", "end": "2026-12-12"})
        work = next(i for i in week["items"] if i["kind"] == "block")
        self.assertEqual(work["id"], block["id"])
        A.run_tool(
            ctx,
            "schedule_work_block",
            {"block": block["id"], "date": "2026-12-09", "start_time": "13:00", "end_time": "14:00"},
        )
        A.run_tool(ctx, "remove_work_block", {"block": block["id"]})
        self.assertEqual(
            [p["method"] for p in ctx.proposals],
            ["time.add", "time.remove", "time.remove", "block.save", "block.save"],
        )
        self.assertEqual(self.s.read("entry", runaway["id"])["end_at"], runaway["end_at"])
        # Applying a removal, then undoing it, brings the session back.
        p = ctx.proposals[1]
        before = self.s.read("entry", runaway["id"])
        self.s.command(p["method"], p["payload"])
        after = self.s.read("entry", runaway["id"])
        self.assertNotIn(runaway["id"], [e["id"] for e in self.s.snapshot()["entry"]])
        plan = A.undo_plan(p, before, after)
        self.assertEqual(A.undo_blocker(plan, after), "")
        self.s.command(plan["method"], plan["payload"])
        self.assertIn(runaway["id"], [e["id"] for e in self.s.snapshot()["entry"]])

    def test_write_tools_only_propose_and_later_proposals_see_new_records(self):
        ctx = self.context()
        created = A.run_tool(
            ctx,
            "create_ticket",
            {"project": "wrk", "title": "Write slides", "due_date": "tomorrow", "status": "todo"},
        )
        self.assertTrue(created["key"].startswith("WRK-"))
        comment = A.run_tool(ctx, "add_comment", {"ticket": created["key"], "text": "Start from the report."})
        self.assertIn("proposed", comment)
        block = A.run_tool(
            ctx,
            "schedule_work_block",
            {"ticket": created["key"], "date": "2026-12-08", "start_time": "9:00", "end_time": "10:30"},
        )
        self.assertIn("proposed", block)
        self.assertEqual(len(ctx.proposals), 3)
        self.assertEqual(len(self.s.list("ticket")), 3, "nothing is written by proposing")
        first = ctx.proposals[0]
        self.assertEqual(first["method"], "ticket.capture")
        self.assertEqual(first["payload"]["ticket"]["due_date"], "2026-12-08")
        self.assertEqual(ctx.proposals[2]["payload"]["start_time"], "09:00")
        self.assertIn(
            "error", A.run_tool(ctx, "update_ticket", {"ticket": self.key, "title": "Quarterly report"})
        )
        self.assertIn(
            "error",
            A.run_tool(
                ctx,
                "schedule_work_block",
                {"ticket": self.key, "date": "2026-12-08", "start_time": "11:00", "end_time": "10:00"},
            ),
        )
        self.assertIn(
            "error",
            A.run_tool(ctx, "log_time", {"date": "2026-12-08", "start_time": "09:00", "end_time": "10:00"}),
        )
        self.assertIn("error", A.run_tool(ctx, "run_command", {"method": "workspace.clear", "payload": {}}))
        self.assertIn("error", A.run_tool(ctx, "create_project", {"name": "work"}))
        for p in ctx.proposals:
            self.s.command(p["method"], p["payload"])
        ticket = self.s.read("ticket", first["record_id"])
        self.assertEqual(ticket["title"], "Write slides")
        self.assertEqual(self.s.list("post")[0]["ticket_id"], ticket["id"])
        self.assertEqual(self.s.list("block")[0]["ticket_id"], ticket["id"])

    def test_undo_restores_what_changed_unless_edited_again(self):
        ctx = self.context()
        A.run_tool(ctx, "update_ticket", {"ticket": self.key, "status": "Complete", "due_date": ""})
        A.run_tool(ctx, "save_event", {"title": "Dentist", "date": "2026-12-10", "start_time": "15:00"})
        A.run_tool(ctx, "save_week_summary", {"text": "Finished the report."})
        A.run_tool(
            ctx,
            "log_time",
            {
                "ticket": self.key,
                "date": "2026-12-07",
                "start_time": "09:00",
                "end_time": "10:00",
                "note": "Figures",
            },
        )
        update, event, summary, entry = ctx.proposals
        self.assertIn("Not Started → Complete", update["summary"])
        self.assertEqual(event["payload"]["end_time"], "16:00")
        plans = []
        for p in (update, event, summary, entry):
            before = self.s.read(p["kind"], p["record_id"])
            self.s.command(p["method"], p["payload"])
            plans.append(A.undo_plan(p, before, self.s.read(p["kind"], p["record_id"])))
        undo_update, undo_event, undo_summary, undo_entry = plans
        self.assertEqual(undo_entry["method"], "time.add")
        self.assertEqual(undo_entry["payload"], {"id": entry["record_id"], "archived": 1})
        self.assertEqual(undo_event["payload"], {"id": event["record_id"], "archived": 1})
        for plan in (undo_update, undo_event, undo_summary):
            current = self.s.read(plan["kind"], plan["id"])
            self.assertEqual(A.undo_blocker(plan, current), "")
            self.s.command(plan["method"], plan["payload"])
        report = self.s.read("ticket", self.report["id"])
        self.assertEqual((report["status"], report["due_date"]), ("inbox", "2026-12-09"))
        self.assertEqual(self.s.read("event", event["record_id"])["archived"], 1)
        self.assertEqual(self.s.read("workweek", "2026-12-06")["summary"], "")
        ctx = self.context()
        A.run_tool(ctx, "update_ticket", {"ticket": self.key, "priority": "high"})
        (p,) = ctx.proposals
        before = self.s.read("ticket", self.report["id"])
        self.s.command(p["method"], p["payload"])
        plan = A.undo_plan(p, before, self.s.read("ticket", self.report["id"]))
        self.s.command("ticket.save", {"id": self.report["id"], "priority": "urgent"})
        self.assertIn("changed again", A.undo_blocker(plan, self.s.read("ticket", self.report["id"])))

    def test_answer_runs_tools_until_the_model_replies(self):
        class Scripted:
            def __init__(self, steps):
                self.steps = steps
                self.seen = []

            def chat(self, messages, tools=None, **_):
                self.seen.append(json.loads(json.dumps(messages)))
                step = self.steps.pop(0)
                calls = [
                    {"id": "c%d" % i, "name": name, "arguments": args}
                    for i, (name, args) in enumerate(step.get("tool_calls", []))
                ]
                return {"content": step.get("content", ""), "tool_calls": calls, "reasoning": ""}

        key = self.key
        client = Scripted(
            [
                {"tool_calls": [("find_tickets", {"text": "report"})]},
                {
                    "tool_calls": [
                        ("update_ticket", {"ticket": key, "status": "Review"}),
                        ("get_ticket", {"ticket": "nope"}),
                    ]
                },
                {"content": "I proposed moving the report to Review."},
            ]
        )
        result = A.answer(
            client, [{"role": "user", "content": "Move the report to review"}], self.s.snapshot(), NOW
        )
        self.assertEqual(result["reply"], "I proposed moving the report to Review.")
        self.assertEqual(len(result["proposals"]), 1)
        self.assertEqual(
            [m["role"] for m in result["messages"]],
            ["assistant", "tool", "assistant", "tool", "tool", "assistant"],
        )
        self.assertTrue(result["activity"][0].startswith("Looked up tickets"))
        self.assertTrue(result["activity"][2].startswith("✗ get_ticket"))
        self.assertEqual(
            [s["kind"] for s in result["thinking"]["steps"]], ["tool", "tool", "tool"], result["thinking"]
        )
        system = client.seen[0][0]
        self.assertEqual(system["role"], "system")
        self.assertIn("2026-12-07 14:00", system["content"])
        self.assertEqual(self.s.read("ticket", self.report["id"])["status"], "inbox")

        looping = Scripted([{"tool_calls": [("overview", {})]}] * A.MAX_ROUNDS + [{"content": "Summary."}])
        result = A.answer(looping, [{"role": "user", "content": "Loop"}], self.s.snapshot(), NOW)
        self.assertEqual(result["reply"], "Summary.")
        with self.assertRaises(A.Cancelled):
            A.answer(
                looping, [{"role": "user", "content": "x"}], self.s.snapshot(), NOW, cancelled=lambda: True
            )

    def test_the_trace_keeps_reasoning_tools_and_words_as_steps(self):
        trace = A.Trace()
        trace.delta("reasoning", "Which report? ")
        trace.delta("reasoning", "Look it up.")
        trace.delta("content", "Checking.")
        trace.end_round({"content": "Checking.", "tool_calls": [{"name": "find_tickets"}], "reasoning": ""})
        trace.tool("Looked up tickets (1 found)")
        # A server without a reasoning parser writes the thinking inline.
        trace.delta("content", "<think>It is due Wednesday")
        version, steps, reply, _ = trace.view()
        self.assertEqual(steps[-1], {"kind": "think", "text": "It is due Wednesday"})
        self.assertEqual(reply, "")
        trace.delta("content", "</think>Due on the 9th.")
        self.assertEqual(trace.view()[2], "Due on the 9th.")
        self.assertGreater(trace.view()[0], version)
        trace.end_round({"content": "Due on the 9th.", "tool_calls": [], "reasoning": ""})
        record = trace.record()
        self.assertEqual(
            record["steps"],
            [
                {"kind": "think", "text": "Which report? Look it up."},
                {"kind": "note", "text": "Checking."},
                {"kind": "tool", "text": "Looked up tickets (1 found)"},
                {"kind": "think", "text": "It is due Wednesday"},
            ],
        )
        # Reasoning that was not streamed still becomes a step.
        plain = A.Trace()
        plain.end_round({"content": "Hi", "tool_calls": [], "reasoning": "<think>short</think>"})
        self.assertEqual(plain.record()["steps"], [{"kind": "think", "text": "short"}])

    def test_history_is_trimmed_to_whole_owner_turns(self):
        history = []
        for n in range(30):
            history += [
                {"role": "user", "content": "question %d" % n},
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {"id": "x", "type": "function", "function": {"name": "overview", "arguments": "{}"}}
                    ],
                },
                {"role": "tool", "tool_call_id": "x", "content": "y" * 3000},
                {"role": "assistant", "content": "answer %d" % n},
            ]
        kept = A.fit_history(history)
        self.assertEqual(kept[0]["role"], "user")
        self.assertEqual(kept[-1]["content"], "answer 29")
        self.assertLessEqual(sum(A._size(m) for m in kept), A.HISTORY_CHARS + 3000)
        self.assertTrue(all(len(m["content"]) < 2000 for m in kept[:-4] if m["role"] == "tool"))
        stored = A.compact_messages(history)
        self.assertEqual(len(stored), len(history))
        self.assertEqual(len(stored[-2]["content"]), 3000)
        self.assertLess(len(stored[2]["content"]), 2000)


class ChatStoreTests(unittest.TestCase):
    def setUp(self):
        self.root = BASE / uuid.uuid4().hex
        self.s = Store(self.root)
        self.s.register("owner", "pw")

    def tearDown(self):
        self.s.close()

    def test_conversations_stay_on_this_device(self):
        chat = {
            "id": "c1",
            "title": "Plans",
            "messages": [{"role": "user", "content": "日本語"}],
            "items": [],
            "proposals": [],
        }
        queued = self.s.db.execute("SELECT count(*) FROM outbox").fetchone()[0]
        saved = self.s.save_chat(chat)
        self.assertEqual(saved["messages"][0]["content"], "日本語")
        self.assertEqual([c["id"] for c in self.s.chats()], ["c1"])
        self.assertEqual(self.s.db.execute("SELECT count(*) FROM outbox").fetchone()[0], queued)
        self.s.logout()
        with self.assertRaises(Exception):
            self.s.chats()
        self.s.login("owner", "pw")
        self.assertEqual(self.s.chat("c1")["title"], "Plans")
        self.s.remove_chat("c1")
        self.assertEqual(self.s.chats(), [])

    def test_only_the_newest_conversations_are_kept_and_size_is_limited(self):
        for n in range(MAX_CHATS + 3):
            self.s.save_chat({"id": "c%d" % n, "title": str(n), "messages": []})
        self.assertEqual(len(self.s.chats()), MAX_CHATS)
        with self.assertRaisesRegex(ValueError, "too long"):
            self.s.save_chat({"id": "big", "messages": ["x" * 2_100_000]})
        self.s.command("workspace.clear")
        self.assertEqual(self.s.chats(), [])

    def test_schema_10_profiles_gain_the_conversation_table(self):
        self.s.close()
        with closing(sqlite3.connect(self.root / "timemanager.db")) as db:
            db.execute("DROP TABLE assistant_chats")
            db.execute("DELETE FROM schema_migrations WHERE version>10")
            db.commit()
        self.s = Store(self.root)
        self.assertEqual(
            self.s.db.execute("SELECT max(version) FROM schema_migrations").fetchone()[0], SCHEMA_VERSION
        )
        self.s.login("owner", "pw")
        self.s.save_chat({"id": "c", "messages": []})
        self.assertEqual(len(self.s.chats()), 1)


class WindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from dayframe.ui.window import DayFrame

        self.fake = FakeModel()
        self.root = BASE / uuid.uuid4().hex
        self.s = Store(self.root / "profile")
        self.s.register("owner", "pw")
        self.project, self.report = workspace(self.s)
        # Never the real LLMLauncher: point the window at the fake server first.
        self.s.settings({"aiUrl": self.fake.url})
        self.w = DayFrame(self.s)
        self.w.sync.persist_tokens = False
        self.w.show()
        self.settle()

    def tearDown(self):
        from PySide6.QtCore import QEvent, QThreadPool

        self.fake.close()
        QThreadPool.globalInstance().waitForDone()
        self.w.draft_reader = None
        self.w.close()
        self.w.deleteLater()
        self.w = None
        self.app.processEvents()
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.s.close()

    def settle(self, rounds=4):
        for _ in range(rounds):
            self.app.processEvents()

    def wait(self, condition, seconds=10):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.app.processEvents()
            if condition():
                self.settle()
                return
            time.sleep(0.02)
        self.fail("timed out")

    def test_assistant_page_shows_the_connection_and_answers_with_proposals(self):
        from PySide6.QtWidgets import QLabel, QPushButton

        self.w.navigate("Assistant")
        self.wait(lambda: self.w.assistant_status is not None)
        state = self.w.findChild(QLabel, "assistantState")
        self.assertEqual(state.text(), "Ready · test-model")
        key = "WRK-" + self.report["id"][:6].upper()
        self.fake.script = [
            {"tool_calls": [("find_tickets", {"text": "report"})]},
            {
                "tool_calls": [
                    ("update_ticket", {"ticket": key, "priority": "high"}),
                    ("create_ticket", {"project": "Work", "title": "Book a room"}),
                ]
            },
            {"content": "I proposed two changes."},
        ]
        self.w.assistant_draft = "Raise the report and add a room booking"
        self.w.send_assistant()
        self.assertIsNotNone(self.w.assistant_job)
        self.wait(lambda: self.w.assistant_job is None)
        chat = self.w.assistant_chat
        self.assertEqual(chat["title"], "Raise the report and add a room booking")
        self.assertEqual([p["status"] for p in chat["proposals"]], ["pending", "pending"])
        texts = [b.text() for b in self.w.findChildren(QPushButton) if b.isVisible()]
        self.assertIn("Apply all (2)", texts)
        self.assertEqual(self.fake.requests[0]["model"], "test-model")
        self.assertEqual(self.s.read("ticket", self.report["id"])["priority"], "medium")

        self.w.apply_all_proposals()
        self.assertEqual(self.s.read("ticket", self.report["id"])["priority"], "high")
        created = self.s.read("ticket", chat["proposals"][1]["record_id"])
        self.assertEqual(created["title"], "Book a room")
        self.assertEqual(self.s.chat(chat["id"])["proposals"][0]["status"], "applied")
        self.w.undo_proposal(chat["proposals"][0]["id"])
        self.assertEqual(self.s.read("ticket", self.report["id"])["priority"], "medium")
        self.w.undo()  # Ctrl+Z is not set by Apply all; nothing else changes
        self.assertEqual(self.s.read("ticket", created["id"])["archived"], 0)

        # The next question tells the model what became of its proposals.
        self.fake.script = [{"content": "Noted."}]
        self.w.send_assistant("Thanks")
        self.wait(lambda: self.w.assistant_job is None)
        system = self.fake.requests[-1]["messages"][0]["content"]
        self.assertIn("undone: WRK-", system)
        self.assertIn("applied: New ticket “Book a room”", system)

    def test_thinking_shows_while_answering_and_folds_with_the_reply(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        from dayframe.ui.views.thinking import ThinkingSection

        self.w.navigate("Assistant")
        self.fake.script = [
            {"reasoning": "The owner asks about the report.", "hold": True, "tool_calls": [("overview", {})]},
            {"reasoning": "Nothing is overdue.", "content": "Nothing is overdue."},
        ]
        box = self.w.assistant_input
        QTest.keyClicks(box, "Anything overdue?")
        QTest.keyClick(box, Qt.Key_Return)  # Enter starts a new line
        self.assertIsNone(self.w.assistant_job)
        QTest.keyClick(box, Qt.Key_Return, Qt.ShiftModifier)  # Shift+Enter sends
        self.assertIsNotNone(self.w.assistant_job)
        self.assertEqual(self.w.assistant_chat["items"][-1]["text"], "Anything overdue?")

        def live():
            section = self.w.findChild(ThinkingSection, "assistantLive")
            return section if section is not None and section.labels else None

        self.wait(live)
        self.assertTrue(live().ladder.isVisible())
        self.assertIn("The owner asks", live().labels[0].text())
        self.assertTrue(live().toggle.text().startswith("Thinking…"))
        self.fake.release.set()
        self.wait(lambda: self.w.assistant_job is None)
        self.settle()
        chat = self.w.assistant_chat
        thinking = next(i for i in chat["items"] if i["type"] == "thinking")
        self.assertEqual(
            [s["kind"] for s in thinking["steps"]], ["think", "tool", "think"], thinking["steps"]
        )
        self.assertEqual(
            chat["items"][-1], {**chat["items"][-1], "type": "assistant", "text": "Nothing is overdue."}
        )

        def shown(name):
            # A refreshed page leaves its old widgets hidden until they are deleted.
            return [w for w in self.w.findChildren(ThinkingSection, name) if w.isVisible()]

        self.assertEqual(shown("assistantLive"), [])
        (folded,) = shown("assistantThinking")
        self.assertFalse(folded.ladder.isVisible())
        self.assertIn("3 steps", folded.toggle.text())
        folded.toggle.click()
        self.assertTrue(folded.ladder.isVisible())
        self.w.refresh_page()
        self.settle()
        self.assertTrue(shown("assistantThinking")[0].ladder.isVisible())

    def test_a_failing_change_in_apply_all_applies_nothing(self):
        self.w.navigate("Assistant")
        self.fake.script = [
            {
                "tool_calls": [
                    ("create_ticket", {"project": "Work", "title": "First"}),
                    ("run_command", {"method": "ticket.save", "payload": {"id": "missing", "title": ""}}),
                ]
            },
            {"content": "Proposed."},
        ]
        self.w.send_assistant("Make two changes")
        self.wait(lambda: self.w.assistant_job is None)
        self.w.apply_all_proposals()
        chat = self.w.assistant_chat
        self.assertEqual([p["status"] for p in chat["proposals"]], ["pending", "pending"])
        self.assertTrue(chat["proposals"][1]["error"])
        self.assertIsNone(self.s.read("ticket", chat["proposals"][0]["record_id"]))
        self.w.apply_proposal(chat["proposals"][0]["id"])
        self.assertEqual(chat["proposals"][0]["status"], "applied")
        self.w.skip_proposals([chat["proposals"][1]["id"]])
        self.assertEqual(chat["proposals"][1]["status"], "skipped")

    def test_not_running_stop_and_logout(self):
        self.s.settings({"aiUrl": unused_url()})
        self.w.data = self.s.snapshot()
        self.w.navigate("Assistant")
        self.wait(lambda: self.w.assistant_status is not None)
        self.assertFalse(self.w.assistant_status["running"])
        self.w.send_assistant("Hello?")
        self.wait(lambda: self.w.assistant_job is None)
        self.assertEqual(self.w.assistant_chat["items"][-1]["type"], "error")

        self.s.settings({"aiUrl": self.fake.url})
        self.w.data = self.s.snapshot()
        self.fake.script = [{"wait": True}]
        self.w.send_assistant("Slow one")
        self.settle()
        self.w.stop_assistant()
        self.wait(lambda: self.w.assistant_job is None)
        self.assertEqual(self.w.assistant_chat["items"][-1], {"type": "note", "text": "Stopped."})
        self.w.logout()
        self.assertIsNone(self.w.assistant_chat)
        self.assertIsNone(self.w.assistant_status)

    def test_settings_and_weekly_summary_draft(self):
        from PySide6.QtWidgets import QLineEdit, QPlainTextEdit

        self.w.navigate("Settings")
        panel = self.w.settings_panel
        address = panel.fields["aiUrl"]
        self.assertIsInstance(address, QLineEdit)
        # A remote address is refused by the preference check (see ClientTests); that path
        # shows a modal error, so it is not driven here.
        panel.fields["aiUrl"].setText(self.fake.url)
        panel.check_local_ai()
        self.wait(lambda: panel.ai_state.text().startswith("Connected"))
        self.assertEqual(panel.ai_model.currentText(), "test-model")
        panel.apply_local_ai()
        self.assertEqual(self.s.settings()["aiModel"], "test-model")

        self.w.navigate("Time")
        self.fake.script = [{"content": "```\n- Finished the report\n```"}]
        self.w.draft_summary_with_ai()
        self.wait(lambda: self.w.assistant_job is None)
        editor = self.w.findChild(QPlainTextEdit, "weekSummary")
        self.assertEqual(editor.toPlainText(), "- Finished the report")
        sent = self.fake.requests[-1]["messages"]
        self.assertIn("English", sent[1]["content"])
        self.assertIsNone(
            self.s.read("workweek", self.w.time_sunday().isoformat()),
            "the draft is not saved until Save summary",
        )


if __name__ == "__main__":
    unittest.main()
