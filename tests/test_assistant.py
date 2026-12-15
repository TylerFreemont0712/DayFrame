"""The local AI assistant: the loopback-only client, its tools and proposals, stored
conversations, the Assistant page and the weekly summary draft. A fake OpenAI-compatible
server stands in for LLMLauncher's llama-server; no test talks to a real model."""

import base64
import json
import sqlite3
import struct
import threading
import time
import unittest
import uuid
import zipfile
import zlib
from contextlib import closing
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

from dayframe.core import preferences as PREFS
from dayframe.data.store import MAX_CHATS, MAX_RUN_BYTES, SCHEMA_VERSION, Store
from dayframe.integrations import assistant as A
from dayframe.integrations import llm
from dayframe.integrations import trace as T

BASE = Path("build/test-data")
TOKYO = ZoneInfo("Asia/Tokyo")


class FakeModel:
    """An OpenAI-compatible server on 127.0.0.1 that answers from a script.

    A request with "stream": true gets the answer as chunked server-sent events, in pieces,
    like llama-server: prompt progress first when asked for, then the thinking and the words
    in halves (or word by word with "words"), tool calls, a finish reason, and timings and
    usage at the end. A step with "hold" sends its first piece and then waits for release;
    "pace" waits that many seconds after each piece; "drop" hangs up after the first piece;
    "plain" answers that step with JSON even when streaming was asked for; "finish" sets the
    finish reason. With close_connections every
    answer says "Connection: close", as llama-server's do. With props set, GET /props and
    /slots answer like llama-server; thinking_off and budget_field say which request fields
    change the thinking, as on a server that supports them."""

    def __init__(self, models=(("test-model", "loaded"),)):
        self.models = list(models)
        self.script = []
        self.requests = []
        self.release = threading.Event()
        self.close_connections = False
        self.props = None
        self.thinking_off = False
        self.budget_field = ""
        self.budget_message = "Time to stop thinking."
        self.default_reasoning = ""
        # Router requests (/models/load and /models/unload) and the models that read images.
        self.router = []
        self.vision = set()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def stream(self, step, body):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.closing()
                self.end_headers()

                def send(data):
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
                    self.wfile.flush()

                def event(payload):
                    payload.setdefault("model", "test-model")
                    send(("data: " + json.dumps(payload) + "\n\n").encode())

                def split(text):
                    if step.get("words"):
                        return [w + " " for w in text.split()]
                    return [text[: len(text) // 2], text[len(text) // 2 :]]

                if body.get("return_progress"):
                    for done in (0, 50, 100):
                        event(
                            {
                                "choices": [{"index": 0, "delta": {}}],
                                "prompt_progress": {
                                    "total": 100,
                                    "cache": 0,
                                    "processed": done,
                                    "time_ms": 5,
                                },
                            }
                        )
                pieces = [{"reasoning_content": t} for t in split(step.get("reasoning", "")) if t]
                pieces += [{"content": t} for t in split(step.get("content", "")) if t]
                for i, (name, arguments) in enumerate(step.get("tool_calls", [])):
                    pieces.append(
                        {
                            "tool_calls": [
                                {"index": i, "id": "call-%d" % i, "function": {"name": name, "arguments": ""}}
                            ]
                        }
                    )
                    text = arguments if isinstance(arguments, str) else json.dumps(arguments)
                    pieces += [
                        {"tool_calls": [{"index": i, "function": {"arguments": t}}]} for t in split(text)
                    ]
                for n, delta in enumerate(pieces):
                    chunk = {"choices": [{"index": 0, "delta": delta}]}
                    if body.get("timings_per_token"):
                        chunk["timings"] = {"predicted_n": n + 1, "predicted_per_second": 20.0}
                    event(chunk)
                    if step.get("pace"):
                        time.sleep(step["pace"])
                    if n == 0 and step.get("hold"):
                        fake.release.wait(10)
                    if n == 0 and step.get("drop"):
                        self.close_connection = True
                        self.wfile.flush()
                        self.connection.shutdown(2)
                        return
                finish = step.get("finish") or ("tool_calls" if step.get("tool_calls") else "stop")
                thinking = sum(1 for p in pieces if "reasoning_content" in p)
                last = {
                    "choices": [{"index": 0, "delta": {}, "finish_reason": finish}],
                    "timings": {
                        "prompt_n": 90,
                        "cache_n": 10,
                        "prompt_ms": 50.0,
                        "predicted_n": len(pieces),
                        "predicted_ms": 1000.0,
                        "predicted_per_second": float(len(pieces)),
                    },
                }
                event(last)
                if (body.get("stream_options") or {}).get("include_usage"):
                    event(
                        {
                            "choices": [],
                            "usage": {
                                "prompt_tokens": 100,
                                "completion_tokens": len(pieces),
                                "prompt_tokens_details": {"cached_tokens": 10},
                                "completion_tokens_details": {"reasoning_tokens": thinking},
                            },
                        }
                    )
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
                path = self.path.split("?")[0]
                if path == "/v1/models":
                    data = [
                        {
                            "id": name,
                            "status": {"value": state},
                            "architecture": {
                                "input_modalities": ["text", "image"] if name in fake.vision else ["text"]
                            },
                        }
                        for name, state in fake.models
                    ]
                    return self.reply(200, {"object": "list", "data": data})
                if path == "/props" and fake.props is not None:
                    return self.reply(200, fake.props)
                if path == "/slots" and fake.props is not None:
                    return self.reply(
                        200, [{"id": 0, "n_ctx": fake.props["default_generation_settings"]["n_ctx"]}]
                    )
                return self.reply(404, {"error": {"message": "not found"}})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path in ("/models/load", "/models/unload"):
                    # llama-server's router: one model in memory at a time.
                    fake.router.append((self.path, body.get("model")))
                    loading = self.path == "/models/load"
                    fake.models = [
                        (
                            name,
                            ("loaded" if name == body.get("model") else "unloaded")
                            if loading
                            else ("unloaded" if name == body.get("model") else state),
                        )
                        for name, state in fake.models
                    ]
                    return self.reply(200, {"success": True})
                fake.requests.append(body)
                step = dict(
                    fake.script.pop(0)
                    if fake.script
                    else {"reasoning": fake.default_reasoning, "content": "Done."}
                )
                if step.get("wait"):
                    fake.release.wait(10)
                if step.get("status"):
                    return self.reply(step["status"], {"error": {"message": step.get("message", "")}})
                if (
                    fake.thinking_off
                    and (body.get("chat_template_kwargs") or {}).get("enable_thinking") is False
                ):
                    step["reasoning"] = ""
                if (
                    fake.budget_field
                    and isinstance(body.get(fake.budget_field), int)
                    and step.get("reasoning")
                ):
                    words = step["reasoning"].split()[: body[fake.budget_field]]
                    step["reasoning"] = " ".join(words + [fake.budget_message])
                if body.get("stream") and not step.get("plain"):
                    return self.stream(step, body)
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
                self.reply(
                    200, {"choices": [{"message": message, "finish_reason": step.get("finish", "stop")}]}
                )

        class Server(ThreadingHTTPServer):
            def handle_error(self, request, client_address):
                pass  # the client hung up on purpose (Stop)

        self.server = Server(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = "http://127.0.0.1:%d/v1" % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def llama(self, context=16384):
        """Answer /props and /slots like llama-server."""
        self.props = {
            "default_generation_settings": {"n_ctx": context},
            "build_info": "b9999-test",
            "total_slots": 1,
        }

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


def png(width=1, height=1):
    """A plain grey PNG of the given size."""

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    rows = b"".join(b"\x00" + b"\x80\x80\x80" * width for _ in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )


def screenshot_comment(store, ticket, image, name="screen.png"):
    return store.command(
        "post.capture",
        {
            "post": {
                "ticket_id": ticket["id"],
                "body": "See the screenshot",
                "author": "owner",
                "created_at": NOW,
            },
            "attachments": [
                {
                    "name": name,
                    "media_type": "image/png",
                    "data": base64.b64encode(image).decode("ascii"),
                    "size": len(image),
                    "created_at": NOW,
                }
            ],
        },
    )


class StoreFiles:
    """The window's TicketFiles without Qt: the stored bytes, and pictures as they are."""

    def __init__(self, store):
        self.store = store

    def read(self, kind, record_id):
        if kind == "attachment":
            return base64.b64decode(self.store.read("attachment", record_id)["data"])
        if kind == "path":
            return Path(record_id).read_bytes()
        return self.store.read_file(record_id)

    def picture(self, kind, record_id):
        return self.read(kind, record_id), "image/png"


class FakeCamera:
    """The window's ScreenCamera without a screen: each picture is a small PNG."""

    def __init__(self, screens=2):
        self.screens = screens
        self.taken = []

    def take(self, what, number=None):
        if number is not None and not 1 <= number <= self.screens:
            raise ValueError("There are %d screens." % self.screens)
        self.taken.append((what, number))
        image = png(4, 3)
        return {
            "picture": {
                "name": "screenshot.png",
                "media_type": "image/png",
                "data": base64.b64encode(image).decode("ascii"),
                "size": len(image),
                "width": 4,
                "height": 3,
            },
            "screen": number or 1,
            "screens": self.screens,
        }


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
        self.assertEqual(status["states"], {"big-model": "unloaded", "test-model": "loaded"})

    def test_the_router_loads_and_unloads_models_and_says_which_read_images(self):
        self.fake.vision = {"big-model"}
        client = llm.Client(self.fake.url, "big-model")
        self.assertEqual(client.status()["vision"], {"big-model": True, "test-model": False})
        self.assertFalse(client.status()["loaded"])
        self.assertTrue(client.load_model("big-model"))
        self.assertEqual(self.fake.router, [("/models/load", "big-model")])
        status = client.status()
        self.assertEqual((status["model"], status["loaded"]), ("big-model", True))
        client.unload_model("big-model")
        self.assertFalse(client.status()["loaded"])

    def test_launcher_notes_name_every_model_and_mode(self):
        folder = BASE / uuid.uuid4().hex
        folder.mkdir(parents=True)
        (folder / "config.json").write_text(
            json.dumps(
                {
                    "api_key": "not read",
                    "models": {
                        "Fast-7B": {
                            "note": "Default: 32K.",
                            "modes": [{"name": "long", "note": "128K context."}],
                        },
                        "Broken": "not a model",
                    },
                }
            ),
            encoding="utf-8",
        )
        self.assertEqual(
            llm.launcher_models(str(folder)), {"Fast-7B": "Default: 32K.", "Fast-7B@long": "128K context."}
        )
        self.assertEqual(llm.launcher_models(str(folder / "missing")), {})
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

    def test_streamed_answers_report_progress_timings_usage_and_the_finish(self):
        self.fake.llama()
        self.fake.script = [
            {
                "reasoning": "Find it first.",
                "content": "Looking.",
                "tool_calls": [("find_tickets", {"text": "x"})],
            }
        ]
        client = llm.Client(self.fake.url, "test-model")
        client.llama = True
        seen = []
        result = client.chat(
            [{"role": "user", "content": "hi"}], on_event=lambda kind, data: seen.append((kind, data))
        )
        kinds = [k for k, _ in seen]
        for kind in (
            "open",
            "progress",
            "reasoning",
            "content",
            "tool_call",
            "timings",
            "usage",
            "finish",
            "model",
        ):
            self.assertIn(kind, kinds)
        self.assertLess(kinds.index("progress"), kinds.index("reasoning"))
        calls = [d for k, d in seen if k == "tool_call"]
        self.assertEqual((calls[0]["name"], calls[-1]["arguments"]), ("find_tickets", '{"text": "x"}'))
        self.assertEqual(result["finish_reason"], "tool_calls")
        self.assertEqual(result["usage"]["prompt_tokens"], 100)
        self.assertEqual(result["timings"]["cache_n"], 10)
        self.assertEqual(result["model"], "test-model")
        sent = self.fake.requests[-1]
        self.assertEqual(sent["stream_options"], {"include_usage": True})
        self.assertTrue(sent["timings_per_token"] and sent["return_progress"])
        # Another kind of server is not sent llama-server's own fields.
        client.llama = False
        client.chat([{"role": "user", "content": "hi"}], on_event=lambda *_: None)
        self.assertNotIn("return_progress", self.fake.requests[-1])

    def test_capabilities_learn_what_the_server_supports(self):
        self.fake.llama(16384)
        self.fake.thinking_off = True
        self.fake.budget_field = "reasoning_budget_tokens"
        self.fake.default_reasoning = " ".join("step%d" % n for n in range(60))
        self.fake.script = [{"reasoning": self.fake.default_reasoning, "content": "391", "words": True}]
        caps = llm.Client(self.fake.url, "test-model").capabilities()
        self.assertEqual((caps["server"], caps["build"], caps["context"]), ("llama.cpp", "b9999-test", 16384))
        for key in ("slots", "probed", "streams", "timings", "usage", "progress", "thinks", "thinking_off"):
            self.assertTrue(caps[key], key)
        self.assertEqual(caps["budget_field"], "reasoning_budget_tokens")
        self.assertEqual(A.levels(caps), ["off", "quick", "normal", "deep"])
        off = self.fake.requests[1]
        self.assertEqual(off["chat_template_kwargs"], {"enable_thinking": False})
        # A server without /props or thinking controls: only Normal is offered.
        plain = FakeModel()
        try:
            plain.default_reasoning = "Some thinking here."
            caps = llm.Client(plain.url).capabilities()
            self.assertEqual((caps["server"], caps["thinks"], caps["thinking_off"]), ("", True, False))
            self.assertEqual(caps["budget_field"], "")
            self.assertEqual(A.levels(caps), ["normal"])
            self.assertFalse(llm.Client(plain.url).capabilities(probe=False)["probed"])
        finally:
            plain.close()

    def test_a_lost_connection_keeps_what_arrived(self):
        self.fake.script = [{"reasoning": "Half of a thought", "content": "never", "drop": True}]
        run = A.Trace()
        run.begin_round()
        with self.assertRaises(llm.LocalModelError):
            llm.Client(self.fake.url).chat([{"role": "user", "content": "hi"}], on_event=run.event)
        self.assertTrue(run.received())
        self.assertEqual(run.view()[1][0]["text"], "Half of ")

    def test_launcher_presets_give_the_server_budget(self):
        folder = BASE / uuid.uuid4().hex
        folder.mkdir(parents=True)
        (folder / "models.ini").write_text(
            "; written by the launcher\nversion = 1\n\n[*]\nreasoning-budget = 4096\n"
            "reasoning-budget-message = Stop now.\nn-predict = 8192\n\n[big]\nreasoning-budget = 2048\n",
            encoding="utf-8",
        )
        self.assertEqual(llm.launcher_presets(folder)["reasoning-budget"], "4096")
        found = llm.launcher_presets(folder, "big")
        self.assertEqual((found["reasoning-budget"], found["n-predict"]), ("2048", "8192"))
        self.assertEqual(found["reasoning-budget-message"], "Stop now.")
        self.assertEqual(llm.launcher_presets(BASE / "missing-launcher"), {})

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

    def test_an_answer_caught_in_a_loop_is_stopped_there(self):
        loop = "Then the report is checked again. "
        self.assertEqual(T.repeated_end("Intro. " + loop * 30), (len(loop), 30))
        self.assertEqual(T.without_loop("Intro. " + loop * 30), "Intro. " + loop.strip())
        # Kept up to the end of the first copy, even when caught part way through one.
        self.assertEqual(T.without_loop("Intro. " + loop * 30 + "Then the"), "Intro. " + loop.strip())
        jp = "報告書を確認します。"
        self.assertEqual(T.without_loop("はじめに。" + jp * 120 + "報告"), "はじめに。" + jp)
        self.assertEqual(T.repeated_end(loop * 3), (0, 0))
        # Long answers that only look alike are left alone.
        glossary = "\n".join("- **Term %d** — a made-up explanation of it." % n for n in range(300))
        self.assertEqual(T.repeated_end(glossary), (0, 0))
        table = "| Day | Hours |\n|---|---|\n" + "".join("| %d | 7.5 |\n" % n for n in range(300))
        self.assertEqual(T.repeated_end(table), (0, 0))
        fake = FakeModel()
        try:
            fake.script = [{"content": "Here is the plan. " + loop * 400, "words": True}]
            result = A.answer(
                llm.Client(fake.url), [{"role": "user", "content": "Plan"}], self.s.snapshot(), NOW
            )
            self.assertEqual(result["reply"], "Here is the plan. " + loop.strip())
            self.assertEqual((result["outcome"], result["run"]["outcome"]), ("repeating", "repeating"))
            answer = [s for s in result["run"]["steps"] if s["kind"] == "answer"][0]
            self.assertEqual(answer["finish"], "repeat")
            # Stopped soon after the loop began, not after all 400 repeats.
            self.assertLess(result["run"]["rounds"][0]["answer_tokens"], 400)
            # A thought caught in a loop is cut, and the answer asked for from it once.
            fake.script = [
                {"reasoning": "It is about the report. " + "I should check the date. " * 300, "words": True},
                {"content": "It is due Friday."},
            ]
            result = A.answer(
                llm.Client(fake.url), [{"role": "user", "content": "When?"}], self.s.snapshot(), NOW
            )
            self.assertEqual((result["reply"], result["outcome"]), ("It is due Friday.", "answered"))
            event = [s for s in result["run"]["steps"] if s["kind"] == "event"][0]
            self.assertIn("began repeating itself", event["text"])
            asked = fake.requests[-1]["messages"][-1]["content"]
            self.assertIn("It is about the report.", asked)
            self.assertEqual(asked.count("I should check the date."), 1)
            think = [s for s in result["run"]["steps"] if s["kind"] == "think"][0]
            self.assertEqual(think["cut"], "repeat")
        finally:
            fake.close()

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
        self.assertEqual(menu["state"], "Not imported")
        self.assertNotIn("lines", menu)
        acme = A.run_tool(ctx, "translation_jobs", {"client": "acme", "include_delivered": True})
        self.assertEqual(sorted(j["state"] for j in acme["jobs"]), ["Delivered", "Reviewing"])
        self.assertEqual(
            A.activity_line("translation_jobs", {}, acme), "Looked up translation jobs (2 found)"
        )

    def apply(self, proposal):
        """Apply a proposal as the Assistant page does and return its undo plan."""
        kind, record_id = proposal["kind"], proposal["record_id"]
        before = self.s.read(kind, record_id) if kind and record_id else None
        result = self.s.command(proposal["method"], proposal["payload"])
        if proposal["method"] in A.RESULT_UNDO:
            proposal["result"] = json.loads(json.dumps(result))
        after = self.s.read(kind, record_id) if kind and record_id else None
        return A.undo_plan(proposal, before, after)

    def undo(self, plan):
        self.assertEqual(
            A.undo_blocker(plan, self.s.read(plan["kind"], plan["id"]) if plan["kind"] else None), ""
        )
        for method, payload in A.undo_steps(plan):
            self.s.command(method, payload)

    def test_meetings_go_on_the_timesheet_after_their_codes_are_chosen(self):
        standup = self.s.command(
            "event.capture",
            {
                "event": {
                    "title": "Standup",
                    "date": "2026-12-04",
                    "start_time": "09:00",
                    "end_time": "09:30",
                    "event_type": "meeting",
                }
            },
        )
        self.s.command("workcode.save", {"code_type": "project", "code": "P100", "name": "Made-up project"})
        self.s.command("workcode.save", {"code_type": "task", "code": "T100", "name": "Meetings"})
        ctx = self.context()
        asked = A.run_tool(ctx, "complete_events", {"all_past": True})
        self.assertNotIn("proposed", asked)
        self.assertEqual([r["item"] for r in asked["codes_not_decided"]], ["Standup"])
        self.assertIn("PJCD best guess", asked["codes_not_decided"][0])
        self.assertEqual(
            A.activity_line("complete_events", {}, asked), "Found 1 events whose codes need choosing"
        )
        # The Team meeting tomorrow has not started yet.
        team = next(e for e in self.s.list("event") if e["title"] == "Team meeting")
        early = A.run_tool(ctx, "complete_events", {"events": [team["id"]], "codes_unset_ok": True})
        self.assertIn("not started", early["error"])

        out = A.run_tool(
            ctx, "complete_events", {"events": [standup["id"]], "pj_code": "P100", "task_code": "T100"}
        )
        self.assertIn("“Standup” 2026-12-04 09:00–09:30 (0:30)", out["proposed"])
        self.assertIn("PJCD P100", out["proposed"])
        proposal = ctx.proposals[-1]
        self.assertEqual(proposal["method"], "work.complete_many")
        plan = self.apply(proposal)
        ticket = self.s.read("ticket", standup["ticket_id"])
        self.assertEqual(ticket["status"], "done")
        entries = [e for e in self.s.list("entry") if e["ticket_id"] == ticket["id"]]
        self.assertEqual(len(entries), 1)
        codes = {c["code"]: c["id"] for c in self.s.list("workcode")}
        self.assertEqual((ticket["pj_code"], ticket["task_code"]), (codes["P100"], codes["T100"]))
        later = A.run_tool(self.context(), "calendar", {"start": "2026-12-04", "end": "2026-12-04"})
        self.assertEqual(later["items"][0]["state"], "complete, on the timesheet")
        self.assertEqual(
            A.run_tool(self.context(), "complete_events", {"all_past": True})["error"][:5], "Every"
        )

        self.assertEqual(plan["method"], "work.uncomplete_many")
        self.undo(plan)
        self.assertFalse(
            [e for e in self.s.list("entry") if e["ticket_id"] == ticket["id"] and not e["archived"]]
        )
        ticket = self.s.read("ticket", standup["ticket_id"])
        self.assertNotEqual(ticket["status"], "done")
        self.assertEqual((ticket["pj_code"], ticket["task_code"]), ("", ""))

    def test_labels_book_codes_and_work_events_are_made_as_tickets(self):
        old = self.s.command(
            "workcode.save",
            {"code_type": "task", "code": "T1", "name": "Old meetings", "labels": ["Meeting"]},
        )
        self.s.command("workcode.save", {"code_type": "task", "code": "T2", "name": "Meetings"})
        ctx = self.context()
        out = A.run_tool(ctx, "label_codes", {"label": "meeting", "task_code": "T2"})
        self.assertIn("“meeting” book 業務CD T2", out["proposed"])
        plan = self.apply(ctx.proposals[-1])
        labels = {c["code"]: c["labels"] for c in self.s.list("workcode")}
        self.assertEqual((labels["T1"], labels["T2"]), ([], ["meeting"]))
        self.assertIn(
            "error", A.run_tool(self.context(), "label_codes", {"label": "meeting", "task_code": "T2"})
        )
        self.undo(plan)
        self.assertEqual(self.s.read("workcode", old["id"])["labels"], ["Meeting"])

        ctx = self.context()
        out = A.run_tool(
            ctx,
            "save_event",
            {
                "title": "Design review",
                "date": "2026-12-10",
                "start_time": "13:00",
                "end_time": "14:00",
                "event_type": "meeting",
                "project": "Work",
                "task_code": "T2",
            },
        )
        self.assertTrue(
            out["proposed"].startswith(
                "New meeting “Design review” on 2026-12-10 13:00–14:00 in Work · 業務CD T2"
            )
        )
        proposal = ctx.proposals[-1]
        self.assertEqual(proposal["method"], "event.capture")
        plan = self.apply(proposal)
        event = self.s.read("event", proposal["record_id"])
        ticket = self.s.read("ticket", event["ticket_id"])
        self.assertEqual((ticket["project_id"], ticket["labels"]), (self.project["id"], ["Meeting"]))
        self.assertTrue(ticket["task_code"])
        changed = A.run_tool(
            self.context(), "save_event", {"event": event["id"], "labels": ["Meeting", "design"]}
        )
        self.assertIn("labels Meeting → Meeting, design", changed["proposed"])
        self.assertEqual(plan["method"], "trash.delete")
        self.undo(plan)
        self.assertTrue(self.s.read("ticket", ticket["id"])["deleted_at"])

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

    def test_a_project_description_can_be_rewritten(self):
        ctx = self.context()
        made = A.run_tool(
            ctx, "update_project", {"project": "wrk", "description": "## Goal\n\nShip the report."}
        )
        self.assertIn("proposed", made)
        self.assertIn("error", A.run_tool(ctx, "update_project", {"project": "wrk"}))
        for p in ctx.proposals:
            self.s.command(p["method"], p["payload"])
        project = self.s.read("project", self.project["id"])
        self.assertEqual(project["description"], "## Goal\n\nShip the report.")
        self.assertIn("update_project", A.AUTO_TOOLS)

    def test_changes_the_owner_allows_are_made_and_the_rest_wait(self):
        ctx = A.Context(self.s.snapshot(), NOW, auto=A.AUTO_TOOLS)
        made = A.run_tool(ctx, "create_ticket", {"project": "wrk", "title": "Write slides"})
        self.assertIn("made", made)
        self.assertIn("undo", made["status"])
        waiting = A.run_tool(ctx, "delete", {"kind": "ticket", "id": self.key})
        self.assertIn("proposed", waiting, waiting)
        self.assertEqual([p["auto"] for p in ctx.proposals], [True, False])
        self.assertEqual(len(self.s.list("ticket")), 3, "tools still never write")
        self.assertEqual(A.activity_line("create_ticket", {}, made), "Made: " + made["made"])
        # Deleting, time, the timesheet, codes, the timer and commands always wait.
        for name in (
            "delete",
            "remove_sessions",
            "log_time",
            "book_sessions",
            "timer",
            "run_command",
            "run_shell",
        ):
            self.assertNotIn(name, A.AUTO_TOOLS)
            self.assertIn(name, A.TOOLS)
        self.assertTrue(set(A.AUTO_TOOLS) <= {n for n, t in A.TOOLS.items() if t["write"]})
        rule = A.system_message(ctx)["content"]
        self.assertIn("saved when your answer ends", rule)
        self.assertNotIn("Every change is a proposal", rule)
        self.assertIn("Every change is a proposal", A.system_message(self.context())["content"])
        # Proposals from different tools in one result keep their own wording.
        self.assertEqual(A.joined([made, made])["made"], made["made"] + "; " + made["made"])

    def test_screenshots_and_pictures_go_into_comments(self):
        camera = FakeCamera()
        blind = A.Context(self.s.snapshot(), NOW, camera=camera, auto=A.AUTO_TOOLS)
        shot = A.run_tool(blind, "take_screenshot", {})
        self.assertEqual((shot["picture"], shot["screens"], shot["size"]), ("screenshot-1", 2, "4×3"))
        self.assertIn("cannot see pictures", shot["note"])
        self.assertEqual(blind.images, [])
        self.assertIn("2 screens", A.run_tool(blind, "take_screenshot", {"screen": 3})["error"])
        self.assertIn("screen or window", A.run_tool(blind, "take_screenshot", {"of": "desk"})["error"])
        self.assertEqual(
            A.activity_line("take_screenshot", {"of": "window"}, {}), "Took a screenshot of DayFrame's window"
        )
        comment = A.run_tool(
            blind, "add_comment", {"ticket": self.key, "text": "The error", "pictures": ["screenshot-1"]}
        )
        self.assertIn("with 1 picture", comment["made"])
        proposal = blind.proposals[-1]
        self.assertEqual(proposal["method"], "post.capture")
        self.s.command(proposal["method"], proposal["payload"])
        post = self.s.read("post", proposal["record_id"])
        self.assertEqual(post["body"], "The error")
        stored = [a for a in self.s.list("attachment") if a["post_id"] == post["id"]]
        self.assertEqual(len(stored), 1)
        self.assertEqual(base64.b64decode(stored[0]["data"]), png(4, 3))
        self.assertTrue(
            stored[0]["name"].startswith("Screenshot 2026-") or stored[0]["name"].startswith("Screenshot ")
        )
        self.assertIn(
            "No picture called nothing",
            A.run_tool(blind, "add_comment", {"ticket": self.key, "text": "x", "pictures": ["nothing"]})[
                "error"
            ],
        )

        screenshot_comment(self.s, self.report, png(2, 2), "error dialog.png")
        seeing = A.Context(self.s.snapshot(), NOW, camera=camera, vision=True, files=StoreFiles(self.s))
        A.run_tool(seeing, "take_screenshot", {"of": "window"})
        self.assertEqual(seeing.images[0]["name"], "screenshot-1")
        self.assertTrue(seeing.images[0]["url"].startswith("data:image/png;base64,"))
        # An image it looked at can go into a comment too.
        looked = A.run_tool(seeing, "view_image", {"ticket": self.key, "image": "error dialog"})
        self.assertEqual(looked["picture"], "error dialog.png")
        A.run_tool(
            seeing,
            "add_comment",
            {"ticket": self.key, "text": "Both", "pictures": ["error dialog", "screenshot-1"]},
        )
        self.assertEqual(len(seeing.proposals[-1]["payload"]["attachments"]), 2)
        self.assertIn("take_screenshot", A.system_message(seeing)["content"])
        # No camera: no tool, and the tool says how to allow it.
        self.assertIn("Settings", A.run_tool(self.context(), "take_screenshot", {})["error"])
        for _ in range(A.MAX_SCREENSHOTS - 1):
            A.run_tool(seeing, "take_screenshot", {})
        self.assertIn("the most one answer may", A.run_tool(seeing, "take_screenshot", {})["error"])

    def test_undo_restores_what_changed_unless_edited_again(self):
        ctx = self.context()
        A.run_tool(ctx, "update_ticket", {"ticket": self.key, "status": "Complete", "due_date": ""})
        # A personal plan stays a plain calendar entry; work events are tickets (D-110).
        A.run_tool(
            ctx,
            "save_event",
            {"title": "Dentist", "date": "2026-12-10", "start_time": "15:00", "event_type": "personal"},
        )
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

    def test_the_assistant_reads_ticket_files_in_pieces_and_finds_words(self):
        guide = "\n".join("Line %d of the style guide." % i for i in range(1, 801))
        self.s.command(
            "file.add",
            {
                "owner_id": self.report["id"],
                "name": "guide.txt",
                "content": guide.encode(),
                "role": "reference",
            },
        )
        self.s.command("file.add", {"owner_id": self.report["id"], "name": "chart.png", "content": png()})
        self.s.command("file.add", {"owner_id": self.report["id"], "name": "tool.exe", "content": b"MZ"})
        screenshot_comment(self.s, self.report, png())
        ctx = A.Context(self.s.snapshot(), NOW, files=StoreFiles(self.s))
        ticket = A.run_tool(ctx, "get_ticket", {"ticket": self.key})
        files = {f["name"]: f for f in ticket["files"]}
        self.assertEqual((files["guide.txt"]["reads_as"], files["guide.txt"]["role"]), ("text", "reference"))
        self.assertEqual(files["chart.png"]["reads_as"], "image")
        self.assertEqual(files["tool.exe"]["reads_as"], "cannot be read")
        self.assertNotIn("screen.png", files)
        self.assertEqual(ticket["comments"][-1]["files"], ["screen.png"])

        first = A.run_tool(ctx, "read_file", {"ticket": self.key, "file": "GUIDE"})
        self.assertEqual((first["file"], first["characters"], first["offset"]), ("guide.txt", len(guide), 0))
        self.assertTrue(first["text"].startswith("Line 1 of the style guide.\n"))
        self.assertTrue(first["text"].endswith("\n"), "a piece ends at a line break")
        self.assertLessEqual(len(json.dumps(first, ensure_ascii=False)), A.MAX_TOOL_TEXT)
        second = A.run_tool(
            ctx, "read_file", {"ticket": self.key, "file": "guide.txt", "offset": first["next_offset"]}
        )
        self.assertTrue(second["text"].startswith("Line "), second["text"][:40])
        self.assertEqual(guide.index(second["text"]), first["next_offset"])
        found = A.run_tool(ctx, "read_file", {"ticket": self.key, "file": "guide.txt", "find": "line 700 of"})
        self.assertTrue(found["found"])
        self.assertTrue(found["text"].startswith("Line 700 of"), found["text"][:30])
        last = A.run_tool(
            ctx, "read_file", {"ticket": self.key, "file": "guide.txt", "offset": len(guide) - 30}
        )
        self.assertTrue(last["end"])
        self.assertFalse(
            A.run_tool(
                ctx, "read_file", {"ticket": self.key, "file": "guide.txt", "find": "nothing like it"}
            )["found"]
        )
        self.assertTrue(A.activity_line("read_file", {}, first).startswith("Read guide.txt ("))

        for name, reason in (
            ("chart.png", "cannot read images"),
            ("screen.png", "cannot read images"),
            ("tool.exe", "cannot read .exe"),
            ("missing.docx", "Its files: "),
        ):
            output = A.run_tool(ctx, "read_file", {"ticket": self.key, "file": name})
            self.assertIn(reason, output.get("error", ""), name)
        self.assertIn(
            "cannot read images",
            A.run_tool(ctx, "view_image", {"ticket": self.key, "image": "chart"})["error"],
        )
        nothing = A.Context(self.s.snapshot(), NOW)
        self.assertIn(
            "cannot be read here",
            A.run_tool(nothing, "read_file", {"ticket": self.key, "file": "guide"})["error"],
        )

    def test_the_assistant_sees_references_and_reads_linked_files_and_folders(self):
        folder = (BASE / uuid.uuid4().hex).resolve()
        (folder / "drafts").mkdir(parents=True)
        (folder / "brief.md").write_text("# Brief\nLaunch on Friday.", encoding="utf-8")
        (folder / "drafts" / "v1.txt").write_text("First draft", encoding="utf-8")
        outside = BASE / (uuid.uuid4().hex + ".txt")
        outside.write_text("Private", encoding="utf-8")
        refs = [
            {"kind": "path", "target": str(folder / "brief.md"), "title": ""},
            {"kind": "path", "target": str(folder), "title": "Job folder"},
            {"kind": "path", "target": str(folder / "gone.docx"), "title": ""},
            {"kind": "note", "target": "Clients/Acme.md", "title": ""},
            {"kind": "url", "target": "https://example.com/style", "title": "Style guide"},
        ]
        self.s.command("ticket.save", {"id": self.report["id"], "refs": refs})
        ctx = A.Context(self.s.snapshot(), NOW, files=StoreFiles(self.s))
        ticket = A.run_tool(ctx, "get_ticket", {"ticket": self.key})
        self.assertEqual(
            [r["kind"] for r in ticket["references"]],
            ["file", "folder", "missing on this device", "note", "web link"],
        )
        self.assertEqual(ticket["references"][4]["title"], "Style guide")
        self.assertNotIn("files", ticket)
        brief = A.run_tool(ctx, "read_file", {"ticket": self.key, "file": "brief.md"})
        self.assertEqual(brief["text"], "# Brief\nLaunch on Friday.")
        listing = A.run_tool(ctx, "read_file", {"ticket": self.key, "file": "Job folder"})
        self.assertEqual([e["name"] for e in listing["entries"]], ["drafts/", "brief.md"])
        self.assertEqual(
            A.activity_line("read_file", {}, listing), "Listed the folder %s (2 entries)" % folder.name
        )
        inside = A.run_tool(ctx, "read_file", {"ticket": self.key, "file": str(folder / "drafts" / "v1.txt")})
        self.assertEqual(inside["text"], "First draft")
        refused = A.run_tool(ctx, "read_file", {"ticket": self.key, "file": str(outside.resolve())})
        self.assertIn("has no file called", refused["error"])
        self.assertIn("error", A.run_tool(ctx, "read_file", {"ticket": self.key, "file": "gone.docx"}))

    def test_a_linked_deck_heavy_with_media_is_read_without_loading_it(self):
        deck = (BASE / uuid.uuid4().hex / "Pitch deck.pptx").resolve()
        deck.parent.mkdir(parents=True)
        slide = "<p:sld><a:p><a:t>Story mode overview</a:t></a:p></p:sld>"
        with zipfile.ZipFile(deck, "w") as archive:
            archive.writestr("ppt/slides/slide1.xml", slide)
            # 80 MB of video, more than the 64 MB limit for files read whole.
            archive.writestr("ppt/media/media1.mp4", bytes(80 << 20), zipfile.ZIP_STORED)
        self.assertGreater(deck.stat().st_size, 64 << 20)
        self.s.command("ticket.save", {"id": self.report["id"], "refs": [{"kind": "path", "target": str(deck), "title": ""}]})  # fmt: skip
        ctx = A.Context(self.s.snapshot(), NOW, files=StoreFiles(self.s))
        read = A.run_tool(ctx, "read_file", {"ticket": self.key, "file": "Pitch deck.pptx"})
        self.assertEqual(read["text"], "--- Slide 1 ---\nStory mode overview")

    def test_a_model_with_vision_looks_at_images_sent_with_this_answer_only(self):
        screenshot_comment(self.s, self.report, png(2, 2), "error dialog.png")
        self.s.command("file.add", {"owner_id": self.report["id"], "name": "notes.txt", "content": b"Notes"})

        class Scripted:
            def __init__(self, steps):
                self.steps = steps
                self.seen = []
                self.tools = []

            def chat(self, messages, tools=None, **_):
                self.seen.append(json.loads(json.dumps(messages)))
                self.tools.append([t["function"]["name"] for t in tools or []])
                step = self.steps.pop(0)
                calls = [
                    {"id": "c%d" % i, "name": n, "arguments": a}
                    for i, (n, a) in enumerate(step.get("tool_calls", []))
                ]
                return {"content": step.get("content", ""), "tool_calls": calls, "reasoning": ""}

        blind = Scripted([{"content": "No pictures."}])
        A.answer(blind, [{"role": "user", "content": "Hi"}], self.s.snapshot(), NOW, files=StoreFiles(self.s))
        self.assertIn("read_file", blind.tools[0])
        self.assertNotIn("view_image", blind.tools[0])
        self.assertIn("read_file reads a file's text", blind.seen[0][0]["content"])
        self.assertNotIn("view_image", blind.seen[0][0]["content"])

        client = Scripted(
            [
                {
                    "tool_calls": [
                        ("view_image", {"ticket": self.key, "image": "error dialog"}),
                        ("view_image", {"ticket": self.key, "image": "notes.txt"}),
                    ]
                },
                {"content": "The dialog says the disk is full."},
            ]
        )
        result = A.answer(
            client,
            [{"role": "user", "content": "What does the screenshot say?"}],
            self.s.snapshot(),
            NOW,
            files=StoreFiles(self.s),
            vision=True,
        )
        self.assertIn("view_image", client.tools[0])
        sent = client.seen[1]
        self.assertEqual([m["role"] for m in sent[-4:]], ["assistant", "tool", "tool", "user"])
        self.assertIn("not an image", sent[-2]["content"])
        text, picture = sent[-1]["content"]
        self.assertEqual(text, {"type": "text", "text": "The picture you asked for: error dialog.png"})
        self.assertEqual(
            picture["image_url"]["url"], "data:image/png;base64," + base64.b64encode(png(2, 2)).decode()
        )
        # The picture is not kept in the conversation: only the tool calls, replies and answer are.
        self.assertEqual([m["role"] for m in result["messages"]], ["assistant", "tool", "tool", "assistant"])
        self.assertNotIn("base64", json.dumps(result["messages"]) + json.dumps(result["run"]))
        self.assertEqual(result["activity"][0], "Looked at error dialog.png")

        ctx = A.Context(self.s.snapshot(), NOW, files=StoreFiles(self.s), vision=True)
        for _ in range(A.MAX_IMAGES):
            A.run_tool(ctx, "view_image", {"ticket": self.key, "image": "error dialog.png"})
        self.assertIn(
            "the most one answer may",
            A.run_tool(ctx, "view_image", {"ticket": self.key, "image": "error"})["error"],
        )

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
        steps = result["run"]["steps"]
        self.assertEqual([s["kind"] for s in steps], ["tool", "tool", "tool", "answer"], steps)
        self.assertEqual(steps[1]["arguments"], {"ticket": key, "status": "Review"})
        self.assertEqual(steps[1]["proposals"], [result["proposals"][0]["id"]])
        self.assertIn("No ticket matches", steps[2]["error"])
        self.assertEqual((result["outcome"], result["run"]["outcome"]), ("answered", "answered"))
        system = client.seen[0][0]
        self.assertEqual(system["role"], "system")
        self.assertIn("2026-12-07 14:00", system["content"])
        self.assertEqual(self.s.read("ticket", self.report["id"])["status"], "inbox")

        self.assertGreaterEqual(A.MAX_ROUNDS, 20)
        looping = Scripted([{"tool_calls": [("overview", {})]}] * A.MAX_ROUNDS + [{"content": "Summary."}])
        result = A.answer(looping, [{"role": "user", "content": "Loop"}], self.s.snapshot(), NOW)
        self.assertEqual(result["reply"], "Summary.")
        self.assertEqual(result["rounds_used"], A.MAX_ROUNDS)
        self.assertIn(
            "after %d rounds" % A.MAX_ROUNDS,
            [s for s in result["run"]["steps"] if s["kind"] == "event"][0]["text"],
        )
        # The last request says what happened, so the model says what is left rather than
        # that it has no tools.
        self.assertIn("say what is left", looping.seen[-1][-1]["content"])
        broken = Scripted([{"tool_calls": [("find_tickets", "{nope")] * A.MAX_UNREADABLE}])
        broken.steps[0]["tool_calls"] = [("find_tickets", {"_unreadable": "{nope"})] * A.MAX_UNREADABLE
        result = A.answer(broken, [{"role": "user", "content": "Find"}], self.s.snapshot(), NOW)
        self.assertEqual(result["reply"], A.UNREADABLE_REPLY)
        self.assertEqual(result["run"]["steps"][0]["raw"], "{nope")
        with self.assertRaises(A.Cancelled):
            A.answer(
                looping, [{"role": "user", "content": "x"}], self.s.snapshot(), NOW, cancelled=lambda: True
            )

    def test_the_run_keeps_rounds_thoughts_tools_and_numbers(self):
        run = A.Trace(budget=8, budget_message="Stop thinking.")
        run.begin_round()
        run.event("open", 200)
        run.event("progress", {"total": 200, "processed": 100})
        self.assertEqual(run.changes()["phase"], "reading")
        for piece in ("**Find the report** first.", "\n\nThen check its due date."):
            run.event("reasoning", piece)
        run.event("content", "Checking.")
        run.event("tool_call", {"index": 0, "name": "find_tickets", "arguments": ""})
        self.assertEqual(run.changes()["phase"], "tool_call")
        run.event(
            "timings",
            {"prompt_n": 150, "cache_n": 50, "prompt_ms": 80, "predicted_n": 6, "predicted_ms": 300},
        )
        run.end_round(
            {"content": "Checking.", "tool_calls": [{"name": "find_tickets"}], "finish_reason": "tool_calls"}
        )
        index = run.tool_start("find_tickets", {"text": "report"}, "Looking up tickets")
        self.assertEqual((run.changes()["phase"], run.changes()["detail"]), ("tool", "Looking up tickets"))
        run.tool_end(index, "Looked up tickets (1 found)", {"count": 1, "tickets": []}, ["p1"])
        known = {"version": run.version, "texts": [len(x["text"]) for x in run.view()[1]]}
        # A server without a reasoning parser writes the thinking inline, tags split anywhere.
        run.begin_round()
        for piece in ("<thi", "nk>It is due Wednesday", "</th", "ink>Due on the 9th."):
            run.event("content", piece)
        changes = run.changes(known)
        (index, meta, text, replace), *_ = [c for c in changes["steps"] if c[1]["kind"] == "think"]
        self.assertEqual((text, replace, changes["reply"]), ("It is due Wednesday", True, "Due on the 9th."))
        run.end_round({"content": "Due on the 9th.", "tool_calls": [], "finish_reason": "stop"})
        run.finish("answered")
        record = run.record()
        self.assertEqual([s["kind"] for s in record["steps"]], ["think", "note", "tool", "think", "answer"])
        first, second = record["rounds"]
        self.assertEqual(
            (first["prompt_tokens"], first["cached_tokens"], first["estimated"]), (200, 50, False)
        )
        self.assertEqual(first["thinking_tokens"] + first["answer_tokens"], 6)
        self.assertEqual(first["finish"], "tool_calls")
        tool = record["steps"][2]
        self.assertEqual(
            (tool["arguments"], tool["proposals"], tool["text"]),
            ({"text": "report"}, ["p1"], "Looked up tickets (1 found)"),
        )
        self.assertIn('"count": 1', tool["result"])
        self.assertEqual(T.headline(record["steps"][0]["text"]), "Find the report")
        self.assertEqual(record["steps"][3]["text"], "It is due Wednesday")
        summary = T.summary(record)
        self.assertEqual((summary["thoughts"], summary["tools"], summary["rounds"]), (2, 1, 2))
        self.assertEqual(
            [r["title"] for r in summary["rows"]][:3],
            ["Find the report", "Checking.", "Looked up tickets (1 found)"],
        )
        # The budget message in the thinking marks the budget as reached.
        hit = A.Trace(budget=4096, budget_message="Stop thinking.")
        hit.begin_round()
        hit.event("reasoning", "Long thought. Stop thinking.")
        hit.end_round({"content": "Answer", "tool_calls": []})
        self.assertTrue(hit.record()["steps"][0]["budget_hit"])
        # Reasoning that was not streamed still becomes a step.
        plain = A.Trace()
        plain.begin_round()
        plain.end_round({"content": "Hi", "tool_calls": [], "reasoning": "<think>short</think>"})
        self.assertEqual([(s["kind"], s["text"]) for s in plain.record()["steps"]][0], ("think", "short"))

    def test_titles_inline_tags_and_size_limits(self):
        self.assertEqual(
            T.headline("Okay, the owner wants the report. Let me look."), "Okay, the owner wants the report."
        )
        self.assertEqual(T.headline("## Plan\nCheck the calendar."), "Plan")
        self.assertEqual(T.headline("今日の予定を確認します。次に…"), "今日の予定を確認します。")
        self.assertLessEqual(len(T.headline("word " * 100)), 80)
        self.assertEqual(T.live_headline("First idea.\n\nSecond idea is being writ"), "First idea.")
        self.assertEqual(T.split_inline("<thi"), ("", "", True))
        self.assertEqual(T.split_inline("<think>abc</thi"), ("abc", "", True))
        self.assertEqual(T.split_inline("<think>abc"), ("abc", "", True))
        self.assertEqual(T.split_inline("Plain"), ("", "Plain", False))
        big = {
            "id": "r",
            "steps": [
                {"kind": "think", "text": "x" * 900_000},
                {"kind": "tool", "text": "", "result": "y" * 600_000},
            ],
            "inspect": {"a": "z" * 10},
        }
        kept = T.fit(big)
        self.assertLessEqual(T.size(kept), T.MAX_RUN_BYTES)
        self.assertIn("cut here", kept["steps"][0]["text"])
        self.assertIsNone(kept["inspect"])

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

    def test_pinned_conversations_stay_and_renames_keep_their_place(self):
        self.s.save_chat({"id": "keep", "title": "Keep", "messages": [], "pinned": True})
        for n in range(MAX_CHATS + 2):
            self.s.save_chat({"id": "c%d" % n, "title": str(n), "messages": []})
        chats = self.s.chats()
        self.assertEqual(len(chats), MAX_CHATS + 1)
        self.assertTrue(next(c for c in chats if c["id"] == "keep")["pinned"])
        order = [c["id"] for c in chats]
        renamed = self.s.chat(order[-1])
        renamed["title"] = "Renamed"
        self.s.save_chat(renamed, touch=False)
        self.assertEqual([c["id"] for c in self.s.chats()], order)

    def test_conversations_in_folders_are_kept_and_listed_by_folder(self):
        from dayframe.ui.views.conversations import FOLDER, folders_of, grouped

        self.s.save_chat(
            {"id": "filed", "title": "Glossary", "messages": [], "folder": "Clients", "mode": "translation"}
        )
        for n in range(MAX_CHATS + 2):
            self.s.save_chat({"id": "c%d" % n, "title": str(n), "messages": []})
        chats = self.s.chats()
        filed = next(c for c in chats if c["id"] == "filed")
        self.assertEqual((filed["folder"], filed["mode"]), ("Clients", "translation"))
        self.assertEqual(len(chats), MAX_CHATS + 1)
        self.assertEqual(folders_of(chats), ["Clients"])
        groups = grouped(chats, "Asia/Tokyo", int(time.time() * 1000))
        self.assertEqual(groups[0][0], FOLDER + "Clients")
        self.assertEqual([c["id"] for c in groups[0][1]], ["filed"])
        # Search looks at folder names too.
        found = grouped(chats, "Asia/Tokyo", int(time.time() * 1000), "clients")
        self.assertEqual([c["id"] for _, group in found for c in group], ["filed"])

    def test_modes_send_fewer_tools_and_say_what_to_focus_on(self):
        self.assertIsNone(A.mode_tools("general"))
        self.assertEqual(A.mode_of({"mode": "unknown"}), "general")
        for key, mode in A.MODES.items():
            names = A.mode_tools(key)
            self.assertTrue(names is None or set(names) <= set(A.TOOLS), key)
            self.assertTrue(mode["suggestions"], key)
        self.assertIn("create_from_template", A.mode_tools("translation"))
        self.assertNotIn("log_time", A.mode_tools("translation"))
        self.assertIn("log_time", A.mode_tools("time"))
        # Every mode reads and writes notes and can take screenshots (D-128).
        for key in A.MODES:
            if A.mode_tools(key) is not None:
                for name in A.NOTE_TOOLS + ("take_screenshot",):
                    self.assertIn(name, A.mode_tools(key), key)

    def test_conversation_groups_and_search(self):
        from dayframe.ui.views.conversations import grouped

        day = 86_400_000
        chats = [
            {"id": "a", "title": "Plan the week", "updated_at": NOW, "pinned": False, "size": 10},
            {"id": "b", "title": "Report draft", "updated_at": NOW - day, "pinned": False, "size": 10},
            {"id": "c", "title": "Old plan", "updated_at": NOW - 3 * day, "pinned": False, "size": 10},
            {"id": "d", "title": "Archive", "updated_at": NOW - 30 * day, "pinned": False, "size": 10},
            {"id": "e", "title": "Pinned plan", "updated_at": NOW - 90 * day, "pinned": True, "size": 10},
        ]
        groups = grouped(chats, "Asia/Tokyo", NOW)
        self.assertEqual(
            [(name, [c["id"] for c in found]) for name, found in groups],
            [
                ("Pinned", ["e"]),
                ("Today", ["a"]),
                ("Yesterday", ["b"]),
                ("Previous 7 days", ["c"]),
                ("Earlier", ["d"]),
            ],
        )
        self.assertEqual(
            [c["id"] for _, found in grouped(chats, "Asia/Tokyo", NOW, "PLAN") for c in found],
            ["e", "a", "c"],
        )

    def test_runs_are_kept_with_their_conversation_on_this_device(self):
        queued = self.s.db.execute("SELECT count(*) FROM outbox").fetchone()[0]
        self.s.save_chat({"id": "c1", "title": "One", "messages": [], "pinned": True})
        self.s.save_chat({"id": "c2", "title": "Two", "messages": []})
        run = {"id": "r1", "started_at": 1000, "steps": [{"kind": "think", "text": "考える " * 100}]}
        self.s.save_run("c1", run)
        self.s.save_run("c1", {"id": "r2", "started_at": 5000, "steps": []})
        self.s.save_run("c2", {"id": "r3", "started_at": 9000, "steps": []})
        self.assertEqual(self.s.run("r1")["steps"][0]["text"][:3], "考える")
        self.assertEqual([r["id"] for r in self.s.runs("c1")], ["r1", "r2"])
        sizes = {c["id"]: c for c in self.s.chats()}
        self.assertTrue(sizes["c1"]["pinned"])
        self.assertGreater(sizes["c1"]["size"], sizes["c2"]["size"])
        self.assertEqual(self.s.db.execute("SELECT count(*) FROM outbox").fetchone()[0], queued)
        with self.assertRaisesRegex(ValueError, "too long"):
            self.s.save_run("c1", {"id": "big", "steps": [{"text": "x" * MAX_RUN_BYTES}]})
        self.assertEqual(self.s.remove_runs(before=6000), 2)
        self.assertIsNone(self.s.run("r1"))
        self.s.save_run("c1", {"id": "r4", "started_at": 7000})
        self.assertEqual(self.s.remove_runs(ids=["r4", "nope"]), 1)
        self.s.remove_chat("c2")
        self.assertIsNone(self.s.run("r3"))
        self.s.save_run("c1", {"id": "r5", "started_at": 8000})
        self.assertGreater(self.s.runs_size(), 0)
        self.s.command("workspace.clear")
        self.assertEqual(self.s.runs("c1"), [])

    def test_only_the_latest_answers_keep_the_inspectors_data(self):
        for n in range(7):
            run = {
                "id": "r%d" % n,
                "started_at": 1000 * (n + 1),
                "steps": [{"kind": "think", "text": "kept"}],
            }
            run["inspect"] = {"system": "s" * 500, "history": [], "responses": ["data: {}"]}
            self.s.save_run("c", run)
        self.s.save_run("c", {"id": "plain", "started_at": 99_000, "inspect": None})
        before = {r["id"]: r["size"] for r in self.s.runs("c")}
        self.assertEqual(self.s.drop_inspected(keep=5), 2)
        self.assertIsNone(self.s.run("r0")["inspect"])
        self.assertEqual(self.s.run("r0")["steps"][0]["text"], "kept", "the thinking stays")
        self.assertIsNotNone(self.s.run("r2")["inspect"])
        after = {r["id"]: r["size"] for r in self.s.runs("c")}
        self.assertLess(after["r1"], before["r1"])
        self.assertEqual(after["r6"], before["r6"])
        self.assertEqual(self.s.drop_inspected(keep=5), 0)
        self.assertEqual(self.s.drop_inspected(keep=0), 5)
        self.assertIsNone(self.s.run("r6")["inspect"])

    def test_schema_13_profiles_gain_the_run_table(self):
        self.s.close()
        with closing(sqlite3.connect(self.root / "timemanager.db")) as db:
            db.execute("DROP TABLE assistant_runs")
            db.execute("DELETE FROM schema_migrations WHERE version>13")
            db.commit()
        self.s = Store(self.root)
        self.assertEqual(
            self.s.db.execute("SELECT max(version) FROM schema_migrations").fetchone()[0], SCHEMA_VERSION
        )
        self.s.login("owner", "pw")
        self.s.save_chat({"id": "c", "messages": []})
        self.s.save_run("c", {"id": "r"})
        self.assertEqual(self.s.run("r"), {"id": "r"})

    def test_thinking_preferences_are_checked(self):
        PREFS.validate(
            {
                "aiThinking": "deep",
                "aiThinkingDisplay": "closed",
                "aiKeepThinking": False,
                "aiThinkingDays": 30,
                "aiInspector": True,
                "aiCapabilities": {
                    "http://127.0.0.1:9931/v1|m": {"thinks": True, "context": 16384, "build": "b1"}
                },
            }
        )
        self.assertEqual(PREFS.AI_LEVELS, tuple(k for k, _ in T.LEVELS))
        for bad in (
            {"aiThinking": "max"},
            {"aiThinkingDisplay": "sometimes"},
            {"aiKeepThinking": "yes"},
            {"aiThinkingDays": 5},
            {"aiCapabilities": {"k": {"nested": {"no": 1}}}},
        ):
            with self.assertRaises(ValueError):
                PREFS.validate(bad)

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


class AnswerLinkTests(unittest.TestCase):
    def test_ticket_keys_and_dates_become_links_outside_code(self):
        from dayframe.ui.views.inspector import context_rows, history_text, round_rows
        from dayframe.ui.views.thinking import link_answer

        keys = {"WRK-1A2B3C": "t-1"}
        text = (
            "WRK-1A2B3C and wrk-1a2b3c are due 2026-12-09; XYZ-123456 is not ours, nor 2026-13-40 "
            "or 2026-12-09T10:00.\n`WRK-1A2B3C` [WRK-1A2B3C](https://x.test/2026-12-09)\n"
            "```\nWRK-1A2B3C 2026-12-09\n```\n| Ticket | Due |\n|---|---|\n| WRK-1A2B3C | 2026-12-09 |"
        )
        linked = link_answer(text, keys)
        self.assertEqual(linked.count("(dayframe:ticket/t-1)"), 3)
        self.assertEqual(linked.count("(dayframe:day/2026-12-09)"), 2)
        self.assertIn("[wrk-1a2b3c](dayframe:ticket/t-1)", linked)
        self.assertIn("XYZ-123456 is not ours, nor 2026-13-40 or 2026-12-09T10:00", linked)
        self.assertIn("`WRK-1A2B3C` [WRK-1A2B3C](https://x.test/2026-12-09)", linked)
        self.assertIn("```\nWRK-1A2B3C 2026-12-09\n```", linked)
        self.assertEqual(link_answer("", keys), "")

        # The Inspector's tables and texts, from a run's sizes and rounds.
        record = {
            "sizes": {
                "system": 600,
                "notes": 0,
                "tools": 3000,
                "history": 2400,
                "messages": 3,
                "left_out": 2,
            },
            "rounds": [
                {"n": 1, "prompt_tokens": 2000, "cached_tokens": 1500, "speed": 14.2, "finish": "tool_calls"},
                {"n": 2, "final": True, "prompt_tokens": 2400, "finish": "stop"},
            ],
        }
        parts = context_rows(record)
        self.assertEqual([p[0] for p in parts], ["System message", "Tool list", "Conversation"])
        self.assertEqual([p[3] for p in parts], [200, 1000, 800])
        self.assertEqual(parts[2][1], "3 messages sent, 2 older left out")
        rows = round_rows(record)
        self.assertEqual(rows[0][:3], ("1", "2,000", "1,500"))
        self.assertEqual(
            (rows[0][6], rows[0][7], rows[1][0], rows[1][7]),
            ("14.2 tok/s", "tool calls", "Final 2", "answered"),
        )
        sent = history_text(
            [
                {"role": "user", "content": "Due?"},
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{"function": {"name": "find_tickets", "arguments": '{"text": "x"}'}}],
                },
                {"role": "tool", "tool_call_id": "c1", "content": "[]"},
            ]
        )
        self.assertIn("── user\nDue?", sent)
        self.assertIn('→ find_tickets {\n  "text": "x"\n}', sent)
        self.assertIn("── tool (c1)\n[]", sent)


class ThinkingViewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])
        from PySide6.QtCore import QEvent, QObject

        class Resizes(QObject):
            count = 0

            def eventFilter(self, watched, event):
                if event.type() == QEvent.Resize:
                    Resizes.count += 1
                return False

        # Made once for the class: a Qt class made inside a test is left to the garbage collector.
        cls.Resizes = Resizes

    def dispose(self, widget):
        # Delete the window here, on the GUI thread. Its rows point back at it, so left to
        # Python it would wait for the garbage collector, which may run on a fake server's
        # thread in a later test and delete Qt widgets there.
        from PySide6.QtCore import QCoreApplication, QEvent

        widget.close()
        widget.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_a_long_answer_settles_at_its_full_height(self):
        # Qt lays a long answer out in stages. The view used to follow the partial heights it
        # reported, so its scroll bar came and went and the text wrapped again, without end:
        # the window stopped responding whenever the chat was opened.
        from PySide6.QtCore import QSizeF
        from PySide6.QtWidgets import QScrollArea, QVBoxLayout, QWidget

        from dayframe.ui.views.thinking import TextView

        Resizes = self.Resizes
        text = "A made-up glossary.\n\n" + "\n\n".join(
            "## Part %d\n\n" % part
            + "\n".join(
                "- **Term %d.%d** — an explanation long enough to wrap onto a second line in a "
                "narrow view, with a little more after it." % (part, n)
                for n in range(14)
            )
            for part in range(12)
        )
        area = QScrollArea()
        area.setWidgetResizable(True)
        holder = QWidget()
        layout = QVBoxLayout(holder)
        view = TextView(text, markdown=True, name="answerText")
        layout.addWidget(view)
        layout.addStretch()
        area.setWidget(holder)
        area.resize(880, 600)
        self.addCleanup(self.dispose, area)
        area.show()
        counter = Resizes()
        view.installEventFilter(counter)
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline:
            self.app.processEvents()
        Resizes.count = 0
        deadline = time.monotonic() + 0.5
        while time.monotonic() < deadline:
            self.app.processEvents()
        self.assertEqual(Resizes.count, 0)
        full = int(view.document().size().height()) + 4
        self.assertEqual(view.height(), full)
        self.assertFalse(view.verticalScrollBar().isVisible())
        # A height reported part way through a layout is not followed.
        view.fit(QSizeF(view.width(), 40))
        self.assertEqual(view.height(), full)

    def test_long_thinking_streams_without_growing_or_slowing(self):
        from PySide6.QtWidgets import QWidget

        from dayframe.ui.views.thinking import RunView, live_plain

        self.assertEqual(
            live_plain("**Check the report**\n\n## Next\nThen *"), "Check the report\n\nNext\nThen "
        )
        run = A.Trace(budget=0, context=16384)
        view = RunView(live=True, opened=True, on_stop=lambda: None, on_answer_now=lambda: None)
        self.addCleanup(self.dispose, view)
        view.resize(900, 700)
        view.show()
        took, counts = [], []
        pieces = 30000 // 8
        for n in range(8):
            run.begin_round(final=n == 7)
            for i in range(pieces):
                run.event("reasoning", "\n\nAnother idea. " if i % 60 == 0 else "word%d " % i)
                if i % 150 == 0:
                    start = time.perf_counter()
                    view.follow(run.changes(view.known()), run.sizes)
                    self.app.processEvents()
                    took.append(time.perf_counter() - start)
                    if n == 3:
                        counts.append(len(view.findChildren(QWidget)))
            if n < 7:
                run.end_round(
                    {"content": "", "tool_calls": [{"name": "overview"}], "finish_reason": "tool_calls"}
                )
                index = run.tool_start("overview", {}, "Reading the overview")
                run.tool_end(index, "Read the overview", {"projects": ["x" * 200] * 20})
            else:
                run.event("content", "Done.")
                run.end_round({"content": "Done.", "tool_calls": [], "finish_reason": "stop"})
        view.follow(run.changes(view.known()), run.sizes)
        self.app.processEvents()
        # While one thought streams, no widgets are added; only text is.
        self.assertEqual(len(set(counts[1:])), 1, counts)
        live = [r for r in view.rows if r.live_text is not None][-1]
        self.assertGreater(len(live.live_text.toPlainText()), 20000)
        self.assertEqual(sum(1 for r in view.rows if r.kind() == "think"), 8)
        self.assertEqual(sum(1 for r in view.rows if r.kind() == "tool"), 7)
        # Each update takes well under a frame on average, and none takes long.
        self.assertLess(sum(took) / len(took), 0.016, max(took))
        self.assertLess(max(took), 0.25)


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
        # Never the real LLMLauncher: point the window at the fake server first. These tests
        # follow proposals the owner applies; test_changes_are_made_without_asking turns
        # saving without asking back on.
        self.s.settings(
            {"aiUrl": self.fake.url, "aiLauncher": str(self.root / "no-launcher"), "aiAutoApply": False}
        )
        self.w = DayFrame(self.s)
        self.w.sync.persist_tokens = False
        self.w.probe_after_answer = False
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

    def test_each_conversation_picks_its_model_or_mode_and_loads_it(self):
        from PySide6.QtWidgets import QComboBox, QLabel

        self.fake.models = [("test-model", "loaded"), ("test-model@long", "unloaded"), ("other", "unloaded")]
        self.w.navigate("Assistant")
        self.wait(lambda: self.w.assistant_status is not None)
        picker = self.w.findChild(QComboBox, "assistantModel")
        self.assertEqual(picker.itemText(0), "Model: default · test-model")
        self.assertEqual(
            [picker.itemData(i) for i in range(1, picker.count())], ["test-model", "test-model@long", "other"]
        )
        self.assertTrue(picker.itemText(1).startswith("● "))
        picker.setCurrentIndex(picker.findData("test-model@long"))
        self.wait(lambda: self.fake.router == [("/models/load", "test-model@long")])
        self.wait(lambda: self.w.findChild(QLabel, "assistantState").text() == "Ready · test-model@long")
        self.assertEqual(self.w.assistant_chat["use_model"], "test-model@long")
        self.w.assistant_draft = "Hello"
        self.w.send_assistant()
        self.wait(lambda: self.w.assistant_job is None)
        self.assertEqual(self.fake.requests[-1]["model"], "test-model@long")
        # A new chat keeps the choice; the model goes with the conversation it was chosen in.
        first = self.w.assistant_chat["id"]
        self.w.new_assistant_chat()
        self.assertEqual(self.w.assistant_chat.get("use_model"), "test-model@long")
        self.w.choose_ai_model("")
        self.assertNotIn("use_model", self.w.assistant_chat)
        self.assertEqual(self.s.chat(first)["use_model"], "test-model@long")
        # The model that answered is kept apart from the choice, for the note when it changes.
        self.assertEqual(self.s.chat(first)["model"], "test-model@long")

    def test_ask_the_assistant_about_a_ticket_from_its_page_and_the_inspector(self):
        from PySide6.QtWidgets import QPushButton

        def visible(text=None, name=None):
            return [
                b
                for b in self.w.findChildren(QPushButton)
                if b.isVisible()
                and (text is None or b.text() == text)
                and (name is None or b.objectName() == name)
            ]

        self.w.open_ticket_details(self.report["id"])
        self.settle()
        (ask,) = visible("Ask")
        ask.click()
        self.wait(lambda: self.w.page == "Assistant")
        chat = self.w.assistant_chat
        self.assertEqual((chat["ticket_id"], chat["items"]), (self.report["id"], []))
        (about,) = visible(name="assistantTicket")
        key = self.w.ticket_key(self.report)
        self.assertEqual(about.text(), "About " + key + " · Quarterly report")
        for text in A.TICKET_SUGGESTIONS:
            self.assertEqual(len(visible(text)), 1, text)
        # Asking again about the same ticket keeps the empty conversation.
        self.w.ask_about_ticket(self.report["id"])
        self.assertIs(self.w.assistant_chat, chat)
        self.settle()

        self.fake.script = [{"content": "It is a quarterly finance report."}]
        visible(A.TICKET_SUGGESTIONS[0])[0].click()
        self.wait(lambda: self.w.assistant_job is None)
        system = self.fake.requests[-1]["messages"][0]["content"]
        self.assertIn("This conversation is about ticket WRK-" + self.report["id"][:6].upper(), system)
        stored = self.s.chat(chat["id"])
        self.assertEqual(stored["title"], A.chat_title(key + ": " + A.TICKET_SUGGESTIONS[0]))
        self.assertEqual(stored["ticket_id"], self.report["id"])

        # From the inspector's More menu, a new conversation about another ticket.
        other = next(t for t in self.w.data["ticket"] if t["title"] == "Fix login page")
        self.w.navigate("Projects")
        self.w.select_ticket(other["id"])
        self.settle()
        actions = [a for b in visible("More") if b.menu() for a in b.menu().actions()]
        (action,) = [a for a in actions if a.text() == "Ask the Assistant about it"]
        action.trigger()
        self.wait(lambda: self.w.page == "Assistant")
        self.assertEqual(self.w.assistant_chat["ticket_id"], other["id"])
        self.assertIsNot(self.w.assistant_chat, chat)

    def test_a_vision_model_sees_a_shrunken_screenshot_from_the_window(self):
        from dayframe.ui.window.assistant import PICTURE_SIDE, TicketFiles
        from PySide6.QtGui import QImage

        screenshot_comment(self.s, self.report, png(3000, 1000))
        attachment = self.s.list("attachment")[0]
        files = TicketFiles(self.s)
        data, media_type = files.picture("attachment", attachment["id"])
        image = QImage.fromData(data)
        self.assertEqual(
            (media_type, image.width(), image.height()), ("image/jpeg", PICTURE_SIDE, PICTURE_SIDE // 3)
        )
        stored = self.s.command(
            "file.add", {"owner_id": self.report["id"], "name": "a.txt", "content": b"Agenda"}
        )
        self.assertEqual(files.read("file", stored["id"]), b"Agenda")

        self.fake.vision = {"test-model"}
        key = "WRK-" + self.report["id"][:6].upper()
        self.fake.script = [
            {"tool_calls": [("view_image", {"ticket": key, "image": "screen.png"})]},
            {"content": "A grey picture."},
        ]
        self.w.navigate("Assistant")
        self.wait(lambda: self.w.assistant_status is not None)
        self.w.send_assistant("What is in the screenshot?")
        self.wait(lambda: self.w.assistant_job is None)
        last = self.fake.requests[-1]["messages"][-1]
        self.assertEqual(last["role"], "user")
        self.assertTrue(last["content"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,"))
        stored = self.s.chat(self.w.assistant_chat["id"])
        self.assertNotIn("base64", json.dumps(stored))
        self.assertEqual(stored["messages"][-1]["content"], "A grey picture.")

        other = Store(self.root / "profile")
        try:
            files.store = other
            with self.assertRaises(ValueError):
                files.read("file", stored["id"])
        finally:
            other.close()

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

        from dayframe.ui.views.thinking import RunView, TextView

        self.w.navigate("Assistant")
        self.fake.script = [
            {"reasoning": "The owner asks about the report.", "hold": True, "tool_calls": [("overview", {})]},
            {
                "reasoning": "**Nothing overdue**\n\nAll tickets are on time.",
                "content": "Nothing is overdue.",
            },
        ]
        box = self.w.assistant_input
        QTest.keyClicks(box, "Anything overdue?")
        QTest.keyClick(box, Qt.Key_Return)  # Enter starts a new line
        self.assertIsNone(self.w.assistant_job)
        QTest.keyClick(box, Qt.Key_Return, Qt.ShiftModifier)  # Shift+Enter sends
        self.assertIsNotNone(self.w.assistant_job)
        self.assertEqual(self.w.assistant_chat["items"][-1]["text"], "Anything overdue?")

        def live():
            section = self.w.findChild(RunView, "assistantLive")
            return section if section is not None and section.rows else None

        self.wait(live)
        self.assertTrue(live().timeline.isVisible())
        row = live().rows[0]
        self.assertTrue(row.opened, "a live thought is open")
        self.assertIn("The owner", row.live_text.toPlainText())
        self.assertTrue(live().toggle.text().startswith("Thinking…"))
        self.assertTrue(live().status.text.text().startswith("Thinking"), live().status.text.text())
        self.assertTrue(live().answer_now.isVisible())
        self.fake.release.set()
        self.wait(lambda: self.w.assistant_job is None)
        self.settle()
        chat = self.w.assistant_chat
        thinking = next(i for i in chat["items"] if i["type"] == "thinking")
        summary = thinking["summary"]
        self.assertEqual([r["kind"] for r in summary["rows"]], ["think", "tool", "think", "answer"], summary)
        self.assertEqual((summary["thoughts"], summary["tools"], summary["rounds"]), (2, 1, 2))
        self.assertEqual(summary["rows"][2]["title"], "Nothing overdue")
        run = self.s.run(thinking["run"])
        self.assertEqual(run["steps"][1]["name"], "overview")
        answer = chat["items"][-1]
        self.assertEqual((answer["type"], answer["text"]), ("assistant", "Nothing is overdue."))
        self.assertEqual(answer["stats"]["model"], "test-model")
        self.assertGreater(answer["stats"]["answer_tokens"], 0)

        def shown(name):
            # A refreshed page leaves its old widgets hidden until they are deleted.
            return [w for w in self.w.findChildren(RunView, name) if w.isVisible()]

        self.assertEqual(shown("assistantLive"), [])
        (folded,) = shown("assistantThinking")
        self.assertFalse(folded.timeline.isVisible())
        self.assertIn("2 thoughts · 1 tool", folded.toggle.text())
        folded.toggle.click()
        self.assertTrue(folded.timeline.isVisible())
        thought = folded.rows[2]
        self.assertIsNone(thought.body, "bodies are built when opened")
        thought.setFocus()
        QTest.keyClick(thought, Qt.Key_Return)
        self.assertIn("All tickets are on time.", thought.findChild(TextView).toPlainText())
        tool = folded.rows[1]
        tool.toggle()
        self.assertIn('"projects"', tool.findChildren(TextView)[-1].toPlainText())
        self.w.refresh_page()
        self.settle()
        self.assertTrue(shown("assistantThinking")[0].timeline.isVisible())
        # Ctrl+Shift+T folds and opens all thinking on the page.
        self.w.toggle_all_thinking()
        self.assertFalse(shown("assistantThinking")[0].timeline.isVisible())
        QTest.keyClick(self.w.assistant_input, Qt.Key_T, Qt.ControlModifier | Qt.ShiftModifier)
        self.assertTrue(shown("assistantThinking")[0].timeline.isVisible())

    def test_the_transcript_follows_a_growing_answer_until_the_owner_scrolls_up(self):
        items = []
        for n in range(20):
            items += [
                {"type": "user", "text": "Question %d" % n, "at": NOW},
                {"type": "assistant", "text": "Answer %d\n\nwith a second paragraph" % n, "at": NOW},
            ]
        self.s.save_chat({"id": "long", "title": "Long", "messages": [], "proposals": [], "items": items})
        self.w.assistant_chat = None
        self.w.navigate("Assistant")
        self.settle()

        def bar():
            # Sending rebuilds the page, so always the current transcript's bar.
            return self.w.assistant_scroll.verticalScrollBar()

        self.assertGreater(bar().maximum(), 0)
        self.assertEqual(bar().value(), bar().maximum(), "the page opens at its end")
        thought = " ".join("Step %d of the plan needs checking against the calendar." % n for n in range(40))
        self.fake.script = [
            {"tool_calls": [("overview", {})]},
            # A long thought arrives word by word, as from the real model, then a tool call.
            {
                "reasoning": thought,
                "words": True,
                "pace": 0.004,
                "tool_calls": [("find_tickets", {"text": "report"})],
            },
            {"reasoning": "Putting it all together. " * 40, "hold": True},
            {"content": "Here is the plan.\n\n" + "\n".join("- Step %d" % n for n in range(12))},
        ]
        self.w.send_assistant("Plan my day")
        jumped = False
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            self.app.processEvents()
            jumped = jumped or self.w.assistant_jump.isVisible()
            live = self.w.assistant_live
            if live is not None and len(live.rows) >= 4:
                break
            time.sleep(0.005)
        self.settle(10)
        self.assertFalse(jumped, "Jump to latest only appears when the owner scrolls up")
        self.assertEqual(bar().value(), bar().maximum(), "a growing answer is followed")
        # Reading further up stops following and offers Jump to latest.
        bar().setValue(0)
        self.wait(lambda: self.w.assistant_jump.isVisible(), 5)
        self.assertEqual(bar().value(), 0)
        self.w.jump_to_latest()
        self.settle()
        self.assertEqual(bar().value(), bar().maximum())
        self.assertFalse(self.w.assistant_jump.isVisible())
        self.fake.release.set()
        self.wait(lambda: self.w.assistant_job is None)
        self.settle(10)
        self.assertEqual(bar().value(), bar().maximum(), "the finished answer is in view")
        answer = self.w.assistant_widgets[id(self.w.assistant_chat["items"][-1])]
        bottom = answer.mapTo(self.w.assistant_scroll.widget(), answer.rect().bottomLeft()).y()
        self.assertLessEqual(bottom - bar().value(), self.w.assistant_scroll.viewport().height() + 4)

    def test_answer_now_and_escape(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        from dayframe.ui.views.thinking import RunView

        key = self.fake.url + "|test-model"
        self.s.settings(
            {
                "aiCapabilities": {
                    key: {
                        "url": self.fake.url,
                        "model": "test-model",
                        "probed": True,
                        "thinks": True,
                        "thinking_off": True,
                    }
                }
            }
        )
        self.w.data = self.s.snapshot()
        self.w.navigate("Assistant")
        self.fake.thinking_off = True
        self.fake.script = [
            {"reasoning": "Let me think about this for a long time", "hold": True},
            {"content": "Here is the short answer."},
        ]
        self.w.send_assistant("Think hard")
        self.wait(lambda: (self.w.findChild(RunView, "assistantLive") or RunView()).rows)
        self.w.findChild(RunView, "assistantLive").answer_now.click()
        self.wait(lambda: self.w.assistant_job is None)
        again = self.fake.requests[-1]
        self.assertEqual(again["chat_template_kwargs"], {"enable_thinking": False})
        self.assertNotIn("tools", again)
        self.assertIn("Your thinking so far", again["messages"][-1]["content"])
        chat = self.w.assistant_chat
        self.assertEqual(chat["items"][-1]["text"], "Here is the short answer.")
        summary = next(i for i in chat["items"] if i["type"] == "thinking")["summary"]
        self.assertEqual(summary["answer_now"], "owner")
        self.assertEqual(summary["rows"][0].get("cut"), "owner")
        self.assertNotIn("Your thinking so far", json.dumps(chat["messages"]))
        # Esc stops an answer.
        self.fake.release.clear()
        self.fake.script = [{"wait": True}]
        self.w.send_assistant("Slow one")
        self.settle()
        QTest.keyClick(self.w.assistant_input, Qt.Key_Escape)
        self.wait(lambda: self.w.assistant_job is None)
        self.assertEqual(
            self.w.assistant_chat["items"][-1], {"type": "note", "text": "Stopped.", "retry": True}
        )

    def test_old_thinking_and_the_capability_check(self):
        from dayframe.ui.views.thinking import RunView, TextView

        self.s.save_chat(
            {
                "id": "old",
                "title": "Before runs",
                "messages": [],
                "proposals": [],
                "items": [
                    {"type": "user", "text": "Hi", "at": NOW},
                    {
                        "type": "thinking",
                        "id": "t",
                        "steps": [{"kind": "think", "text": "An old thought."}],
                        "seconds": 3,
                    },
                    {"type": "assistant", "text": "Hello", "at": NOW},
                ],
            }
        )
        self.w.assistant_chat = None
        self.w.navigate("Assistant")
        self.settle()
        view = next(v for v in self.w.findChildren(RunView, "assistantThinking") if v.isVisible())
        self.assertEqual(view.toggle.text(), "Thought for 3 s · 1 step")
        view.toggle.click()
        view.rows[0].toggle()
        self.assertIn("An old thought.", view.rows[0].findChild(TextView).toPlainText())
        # After the first answer from a model, DayFrame learns quietly what the server supports.
        self.fake.llama()
        self.fake.thinking_off = True
        self.fake.default_reasoning = "a b c d e f g h"
        self.w.probe_after_answer = True
        self.fake.script = [{"content": "Hi there."}]
        self.w.send_assistant("Hello")
        self.wait(lambda: self.w.ai_caps("test-model").get("probed"), 20)
        caps = self.w.ai_caps("test-model")
        self.assertTrue(caps["thinking_off"])
        self.assertEqual(caps["context"], 16384)
        self.assertEqual(A.levels(caps), ["off", "quick", "normal"])

    def test_a_long_conversation_opens_at_its_latest_items(self):
        from PySide6.QtWidgets import QPushButton

        from dayframe.ui.views.thinking import RunView

        items = []
        for n in range(100):
            summary = T.summary(
                {
                    "steps": [{"kind": "think", "round": 1, "text": "Thought %d" % n, "start": 0, "end": 1}],
                    "rounds": [{"n": 1}],
                    "seconds": 2,
                    "outcome": "answered",
                }
            )
            items += [
                {"type": "user", "text": "Question %d" % n, "at": NOW},
                {"type": "thinking", "id": "t%d" % n, "run": "", "summary": summary},
                {"type": "assistant", "text": "Answer %d" % n, "at": NOW},
            ]
        self.s.save_chat({"id": "long", "title": "Long", "messages": [], "proposals": [], "items": items})
        self.w.assistant_chat = None
        start = time.perf_counter()
        self.w.navigate("Assistant")
        self.settle()
        self.assertLess(time.perf_counter() - start, 3)
        shown = [v for v in self.w.findChildren(RunView, "assistantThinking") if v.isVisible()]
        self.assertLessEqual(len(shown), 80 // 3 + 1)
        earlier = next(b for b in self.w.findChildren(QPushButton) if b.text().startswith("Show 220 earlier"))
        earlier.click()
        self.settle()
        shown = [v for v in self.w.findChildren(RunView, "assistantThinking") if v.isVisible()]
        self.assertEqual(len(shown), 100)

    def test_changes_are_made_without_asking_and_screenshots_kept(self):
        from PySide6.QtWidgets import QPushButton

        self.s.settings({"aiAutoApply": True})
        self.w.refresh()
        self.w.navigate("Assistant")
        key = "WRK-" + self.report["id"][:6].upper()
        self.fake.script = [
            {"tool_calls": [("take_screenshot", {"of": "window"})]},
            {
                "tool_calls": [
                    ("add_comment", {"ticket": key, "text": "How it looks", "pictures": ["screenshot-1"]}),
                    ("write_note", {"title": "Screen", "text": "What I saw.", "pictures": ["screenshot-1"]}),
                    ("update_ticket", {"ticket": key, "priority": "high"}),
                    ("delete", {"kind": "ticket", "id": key}),
                ]
            },
            {"content": "Done, and I proposed deleting the report."},
        ]
        self.w.send_assistant("Take a screenshot and file it")
        self.wait(lambda: self.w.assistant_job is None)
        chat = self.w.assistant_chat
        sent = json.dumps(self.fake.requests[0]["tools"])
        self.assertIn("take_screenshot", sent)
        self.assertIn('"pictures"', sent)
        # DayFrame's own skills reach the answer (D-129), named only when they fit the request.
        self.assertIn('"use_skill"', sent)
        self.assertNotIn("presentations:", self.fake.requests[0]["messages"][0]["content"])
        statuses = [(p["tool"], p["status"]) for p in chat["proposals"]]
        self.assertEqual(
            statuses,
            [
                ("add_comment", "applied"),
                ("write_note", "applied"),
                ("update_ticket", "applied"),
                ("delete", "pending"),
            ],
        )
        self.assertEqual(self.s.read("ticket", self.report["id"])["priority"], "high")
        self.assertFalse(self.s.read("ticket", self.report["id"])["deleted_at"])
        comment, note_proposal = chat["proposals"][0], chat["proposals"][1]
        attachments = [a for a in self.s.list("attachment") if a["post_id"] == comment["record_id"]]
        self.assertEqual(len(attachments), 1)
        self.assertGreater(attachments[0]["width"], 0)
        note = self.s.read("note", note_proposal["record_id"])
        file_id = note_proposal["files"][0]["id"]
        self.assertIn("](file:%s)" % file_id, note["body"])
        self.assertEqual(self.s.read("file", file_id)["owner_id"], note["id"])
        self.assertTrue(self.s.read_file(file_id))
        # Applied pictures are not kept twice in the conversation.
        stored = json.dumps(self.s.chat(chat["id"])["proposals"])
        self.assertNotIn(attachments[0]["data"][:40], stored)
        texts = [b.text() for b in self.w.findChildren(QPushButton) if b.isVisible()]
        self.assertIn("Undo", texts)
        self.assertIn("Apply", texts)

        self.w.undo()  # Ctrl+Z takes back everything the answer made, latest first
        self.assertEqual(self.s.read("ticket", self.report["id"])["priority"], "medium")
        self.assertEqual(self.s.read("note", note["id"])["archived"], 1)
        self.assertEqual(self.s.read("file", file_id)["archived"], 1)
        self.assertEqual(self.s.read("post", comment["record_id"])["archived"], 1)
        self.assertEqual([p["status"] for p in chat["proposals"]][:3], ["undone"] * 3)

        # Turned off, screenshots and skills are not offered and every change waits.
        self.s.settings({"aiAutoApply": False, "aiScreenshots": False, "aiSkills": False})
        self.w.refresh()
        self.fake.script = [
            {"tool_calls": [("update_ticket", {"ticket": key, "priority": "low"})]},
            {"content": "Proposed."},
        ]
        self.w.send_assistant("Lower it")
        self.wait(lambda: self.w.assistant_job is None)
        offered = [t["function"]["name"] for t in self.fake.requests[-1]["tools"]]
        self.assertNotIn("take_screenshot", offered)
        self.assertNotIn("use_skill", offered)
        self.assertEqual(chat["proposals"][-1]["status"], "pending")
        self.assertEqual(self.s.read("ticket", self.report["id"])["priority"], "medium")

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
        self.assertEqual(
            self.w.assistant_chat["items"][-1], {"type": "note", "text": "Stopped.", "retry": True}
        )
        self.w.logout()
        self.assertIsNone(self.w.assistant_chat)
        self.assertIsNone(self.w.assistant_status)

    def test_answers_that_end_early_keep_what_they_had_and_offer_retry(self):
        from PySide6.QtWidgets import QPushButton

        def button(text):
            found = [b for b in self.w.findChildren(QPushButton) if b.isVisible() and b.text() == text]
            return found[0] if found else None

        def press(text):
            # A page refresh after the answer can still be on its way; wait for the button.
            self.wait(lambda: button(text) is not None)
            button(text).click()

        self.w.navigate("Assistant")
        # A lost connection keeps the words that arrived and offers Retry.
        self.fake.script = [{"content": "Half of the answer", "drop": True}]
        self.w.send_assistant("Tell me everything")
        self.wait(lambda: self.w.assistant_job is None)
        chat = self.w.assistant_chat
        partial, failed = chat["items"][-2:]
        self.assertEqual((partial["text"], partial["partial"]), ("Half of t", "interrupted"))
        self.assertEqual((failed["type"], failed["retry"]), ("error", True))
        self.assertEqual(chat["messages"][-1]["role"], "user", "a broken answer is not sent back")
        self.fake.script = [{"content": "The whole answer."}]
        press("Retry")
        self.wait(lambda: self.w.assistant_job is None)
        self.assertEqual(self.fake.requests[-1]["messages"][-1]["content"], "Tell me everything")
        self.assertEqual(chat["items"][-1]["text"], "The whole answer.")
        self.assertIsNone(button("Retry"), "only the latest note offers Retry")

        # The length limit offers Continue; the model changing gets a note.
        chat["model"] = "older-model"
        self.fake.script = [{"content": "A very long list", "finish": "length"}]
        self.w.send_assistant("List it all")
        self.wait(lambda: self.w.assistant_job is None)
        self.assertEqual(
            [i["text"] for i in chat["items"] if i["type"] == "note"][-2:],
            [
                "Now answering with test-model (before: older-model).",
                "The answer reached the length limit and stops there.",
            ],
        )
        self.assertEqual(chat["messages"][-1]["content"], "A very long list")
        press("Continue")
        self.wait(lambda: self.w.assistant_job is None)
        self.assertEqual(self.fake.requests[-1]["messages"][-2]["content"], "A very long list")
        self.assertIn("Continue from where", self.fake.requests[-1]["messages"][-1]["content"])

        # Closing DayFrame during an answer keeps the thinking it had.
        self.fake.script = [{"reasoning": "Working through the plan carefully", "hold": True}]
        self.w.send_assistant("Plan my week")
        self.wait(lambda: self.w.assistant_job and self.w.assistant_job["trace"].thinking_so_far())
        self.w.close()
        kept = self.s.chat(chat["id"])
        self.assertEqual(
            kept["items"][-1],
            {"type": "note", "text": "Stopped because DayFrame was closing.", "retry": True},
        )
        thinking = kept["items"][-2]
        self.assertEqual(thinking["summary"]["outcome"], "closed")
        self.assertIn("Working", self.s.run(thinking["run"])["steps"][0]["text"])

    def test_thinking_levels_versions_and_editing(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QComboBox, QLabel, QPushButton

        def button(text):
            found = [b for b in self.w.findChildren(QPushButton) if b.isVisible() and b.text() == text]
            return found[0] if found else None

        def press(text):
            # A page refresh after the answer can still be on its way; wait for the button.
            self.wait(lambda: button(text) is not None)
            button(text).click()

        def answered():
            self.wait(lambda: self.w.assistant_job is None)
            self.settle()

        key = self.fake.url + "|test-model"
        caps = {"url": self.fake.url, "model": "test-model", "probed": True, "thinks": True}
        caps.update(thinking_off=True, budget_field="thinking_budget_tokens")
        self.s.settings({"aiCapabilities": {key: caps}})
        self.w.data = self.s.snapshot()
        self.fake.budget_field = "thinking_budget_tokens"
        self.w.navigate("Assistant")
        self.wait(lambda: self.w.assistant_status is not None)
        picker = next(b for b in self.w.findChildren(QComboBox, "assistantLevel") if b.isVisible())
        self.assertEqual(
            [picker.itemData(i) for i in range(picker.count())], ["off", "quick", "normal", "deep"]
        )
        picker.setCurrentIndex(picker.findData("quick"))
        chat = self.w.assistant_chat
        self.assertEqual(chat["level"], "quick")

        self.fake.script = [{"reasoning": "one two three", "content": "First plan."}]
        self.w.send_assistant("Plan the week")
        answered()
        self.assertEqual(self.fake.requests[-1]["thinking_budget_tokens"], T.QUICK_BUDGET)
        self.assertEqual(chat["items"][-1]["stats"]["level"], "quick")
        # Think harder asks again one level up and keeps both answers.
        self.fake.script = [{"content": "Second plan."}]
        press("Think harder")
        answered()
        self.assertNotIn("thinking_budget_tokens", self.fake.requests[-1])
        self.assertEqual(self.fake.requests[-1]["messages"][-1]["content"], "Plan the week")
        version = next(v for v in self.w.findChildren(QLabel, "assistantVersion") if v.isVisible())
        self.assertEqual(version.text(), "2 / 2 · Thought harder: Normal")
        self.w.show_version(0)
        self.settle()
        self.assertEqual(chat["items"][-1]["text"], "First plan.")
        self.assertEqual(chat["messages"][-1]["content"], "First plan.")
        self.fake.script = [{"content": "Third plan."}]
        press("Ask again")
        answered()
        self.assertEqual(self.fake.requests[-1]["thinking_budget_tokens"], T.QUICK_BUDGET)
        self.assertEqual(len(chat["alt"]["versions"]), 3)
        self.assertEqual([i["type"] for i in chat["items"]].count("user"), 1)

        # Edit the last message and send it; Ctrl+Z brings the earlier one back.
        press("Edit")
        self.settle()
        box = self.w.assistant_input
        self.assertEqual(box.toPlainText(), "Plan the week")
        box.setPlainText("Plan the month")
        self.fake.script = [{"content": "Month plan."}]
        self.w.send_assistant()
        answered()
        self.assertEqual(self.fake.requests[-1]["messages"][-1]["content"], "Plan the month")
        self.assertEqual(chat["items"][-1]["text"], "Month plan.")
        QTest.keyClick(self.w.assistant_input, Qt.Key_Z, Qt.ControlModifier)
        self.settle()
        self.assertEqual(chat["items"][-1]["text"], "Third plan.")
        self.assertEqual(len(chat["alt"]["versions"]), 3)

        # A one-off level applies to the next answer only; a new message keeps the version shown.
        self.w.set_next_level("deep")
        self.fake.script = [{"reasoning": "think", "content": "Noted."}]
        self.w.send_assistant("Thanks")
        answered()
        self.assertEqual(self.fake.requests[-1]["thinking_budget_tokens"], T.DEEP_BUDGET)
        self.assertNotIn("alt", chat)
        self.assertEqual(
            [i["text"] for i in chat["items"] if i["type"] == "assistant"], ["Third plan.", "Noted."]
        )
        kept = {r["id"] for r in self.s.runs(chat["id"])}
        shown = {i["run"] for i in chat["items"] if i["type"] == "thinking" and i.get("run")}
        self.assertEqual(kept, shown)
        self.fake.script = [{"content": "Again."}]
        self.w.send_assistant("Once more")
        answered()
        self.assertEqual(self.fake.requests[-1]["thinking_budget_tokens"], T.QUICK_BUDGET)

    def test_copy_export_find_and_the_conversation_list(self):
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QFileDialog, QInputDialog, QPushButton

        from dayframe.ui.views.conversations import ConversationList, FindBar
        from dayframe.ui.views.thinking import RunView

        self.w.navigate("Assistant")
        self.fake.script = [
            {
                "reasoning": "**Check the deadline**\n\nThe report is due on the ninth.",
                "content": "The report is due.",
            }
        ]
        self.w.send_assistant("When is the report due?")
        self.wait(lambda: self.w.assistant_job is None)
        chat = self.w.assistant_chat
        answer = chat["items"][-1]
        # Copy: the answer alone, or with its turn's thinking as a quoted block.
        self.w.copy_answer(answer)
        self.assertEqual(QGuiApplication.clipboard().text(), "The report is due.")
        self.w.copy_answer(answer, True)
        copied = QGuiApplication.clipboard().text()
        self.assertIn("> **Thought:** Check the deadline", copied)
        self.assertTrue(copied.endswith("The report is due."))

        # Export with thinking writes Markdown where the owner chose.
        target = self.root / "export.md"
        original = QFileDialog.getSaveFileName
        QFileDialog.getSaveFileName = staticmethod(lambda *args, **kwargs: (str(target), "Markdown (*.md)"))
        try:
            self.w.export_assistant_chat(True)
        finally:
            QFileDialog.getSaveFileName = original
        text = target.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("# When is the report due?"))
        self.assertIn("The report is due on the ninth.", text)

        # Ctrl+F finds inside folded thinking and opens it there.
        QTest.keyClick(self.w.assistant_input, Qt.Key_F, Qt.ControlModifier)
        bar = self.w.findChild(FindBar)
        self.assertIsNotNone(bar)
        bar.field.setText("ninth")
        self.settle()
        self.assertEqual(bar.count.text(), "1 of 1")
        view = next(v for v in self.w.findChildren(RunView, "assistantThinking") if v.isVisible())
        self.assertTrue(view.timeline.isVisible())
        self.assertTrue(view.rows[0].opened)
        bar.field.setText("report")
        self.settle()
        self.assertEqual(bar.count.text(), "1 of 4")
        bar.go(1)
        self.assertEqual(bar.count.text(), "2 of 4")
        QTest.keyClick(bar.field, Qt.Key_Escape)
        self.settle()
        self.assertIsNone(self.w.assistant_find)

        # The conversation list: rename, pin, delete with Undo.
        original = QInputDialog.getText
        QInputDialog.getText = staticmethod(lambda *args, **kwargs: ("Report date", True))
        try:
            self.w.rename_assistant_chat(chat["id"])
        finally:
            QInputDialog.getText = original
        self.assertEqual(self.s.chat(chat["id"])["title"], "Report date")
        self.w.pin_assistant_chat(chat["id"], True)
        self.settle()
        self.assertTrue(self.s.chats()[0]["pinned"])
        # The side pane lists the conversations; folded away, the header offers them instead.
        self.assertEqual(self.w.findChildren(QPushButton, "assistantConversations"), [])
        self.w.toggle_context()
        self.settle()
        button = next(b for b in self.w.findChildren(QPushButton, "assistantConversations") if b.isVisible())
        self.assertEqual(button.text(), "Report date")
        button.click()
        popup = self.w.findChild(ConversationList)
        self.assertIn("Pinned", [popup.list.item(i).text() for i in range(popup.list.count())])
        popup.close()
        self.w.toggle_context()
        run_ids = [r["id"] for r in self.s.runs(chat["id"])]
        self.w.delete_assistant_chat(chat["id"])
        self.assertIsNone(self.s.chat(chat["id"]))
        self.assertEqual(self.s.runs(chat["id"]), [])
        self.w.undo()
        self.assertEqual(self.s.chat(chat["id"])["title"], "Report date")
        self.assertEqual([r["id"] for r in self.s.runs(chat["id"])], run_ids)
        self.assertEqual(self.w.assistant_chat["id"], chat["id"])

    def test_conversation_side_pane_modes_folders_and_deleting_several(self):
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QInputDialog

        from dayframe.ui.views.conversations import ChatSidebar

        self.w.navigate("Assistant")
        self.fake.script = [{"content": "Two jobs are due."}]
        self.w.send_assistant("Which jobs are due?")
        self.wait(lambda: self.w.assistant_job is None)
        first = self.w.assistant_chat
        # Switching the mode keeps it with the conversation and sends only that mode's tools.
        self.w.set_chat_mode("translation")
        self.assertEqual(self.s.chat(first["id"])["mode"], "translation")
        self.fake.script = [{"content": "Nothing else."}]
        self.w.send_assistant("Anything else?")
        self.wait(lambda: self.w.assistant_job is None)
        sent = self.fake.requests[-1]
        names = [t["function"]["name"] for t in sent["tools"]]
        # Knowledge is open to the local AI by default, so its tools stay; a model that does
        # not read images gets no view_image, and with no translation database yet the
        # workbench's tools are left out.
        self.assertEqual(
            names,
            [n for n in A.mode_tools("translation") if n != "view_image" and n not in A.TRANSLATION_TOOLS],
        )
        self.assertIn("Mode: translation", sent["messages"][0]["content"])
        # A new chat starts in the same mode.
        self.w.new_assistant_chat()
        self.assertEqual(A.mode_of(self.w.assistant_chat), "translation")
        self.fake.script = [{"content": "Done."}]
        self.w.send_assistant("Second question")
        self.wait(lambda: self.w.assistant_job is None)
        second = self.w.assistant_chat
        self.settle()
        side = self.w.assistant_sidebar
        self.assertIsInstance(side, ChatSidebar)
        self.assertTrue(side.isVisible())
        self.assertEqual(side.mode.currentData(), "translation")
        titles = [side.list.item(i).text() for i in range(side.list.count())]
        self.assertIn("TODAY", titles)
        self.assertEqual(len([i for i in range(side.list.count()) if side.list.item(i).data(Qt.UserRole)]), 2)
        # File both in a new folder from the menu's helper, then delete both with one Undo.
        for i in range(side.list.count()):
            if side.list.item(i).data(Qt.UserRole):
                side.list.item(i).setSelected(True)
        original = QInputDialog.getText
        QInputDialog.getText = staticmethod(lambda *args, **kwargs: ("Clients", True))
        try:
            side.move_to(None)
        finally:
            QInputDialog.getText = original
        self.settle()
        self.assertEqual({c["folder"] for c in self.s.chats()}, {"Clients"})
        self.w.delete_assistant_chats([first["id"], second["id"]])
        self.assertEqual(self.s.chats(), [])
        self.w.undo()
        self.assertEqual({c["id"] for c in self.s.chats()}, {first["id"], second["id"]})
        self.assertEqual({c["folder"] for c in self.s.chats()}, {"Clients"})

    def test_inspector_links_in_answers_and_slow_answer_notices(self):
        from PySide6.QtCore import QUrl

        from dayframe.ui.views.inspector import InspectorDialog
        from dayframe.ui.views.thinking import TextView

        self.w.execute("settings.save", {"aiInspector": True})
        self.w.navigate("Assistant")
        key = "WRK-" + self.report["id"][:6].upper()
        self.fake.script = [
            {"reasoning": "Look it up.", "tool_calls": [("find_tickets", {"text": "report"})]},
            {"content": "%s is due on 2026-12-09." % key},
        ]
        self.w.send_assistant("When is the report due?")
        self.wait(lambda: self.w.assistant_job is None)
        chat = self.w.assistant_chat
        answer = chat["items"][-1]
        run_id = self.w.answer_run_id(answer)
        self.assertTrue(run_id)
        record = self.s.run(run_id)
        self.assertIn("You are the assistant inside DayFrame", record["inspect"]["system"])
        self.assertEqual(record["inspect"]["history"][-1]["content"], "When is the report due?")
        self.assertEqual(len(record["inspect"]["responses"]), 2)

        dialog = self.w.inspect_answer(answer)
        self.assertIsInstance(dialog, InspectorDialog)
        self.assertEqual(
            [dialog.tabs.tabText(i) for i in range(dialog.tabs.count())],
            ["Context", "System message", "Conversation sent", "Tools and request", "Responses"],
        )
        self.assertEqual(dialog.rounds.rowCount(), 2)
        self.assertIn("find_tickets", dialog.texts["Tools and request"])
        self.assertIn("── Round 2", dialog.texts["Responses"])
        dialog.close()
        self.settle()

        # An answer with no thinking still points at its run for the Inspector.
        self.fake.script = [{"content": "Nothing else is due."}]
        self.w.send_assistant("Anything else?")
        self.wait(lambda: self.w.assistant_job is None)
        plain = self.w.assistant_chat["items"][-1]
        self.assertTrue(plain.get("run"))
        self.assertIsNotNone(self.s.run(plain["run"])["inspect"])

        # Ticket keys and dates in an answer are links to the ticket and the calendar day.
        text = next(v for v in self.w.findChildren(TextView, "answerText") if key in v.toPlainText())
        self.assertIn("dayframe:ticket/" + self.report["id"], text.toHtml())
        self.assertIn("dayframe:day/2026-12-09", text.toHtml())
        self.w.open_answer_link(QUrl("dayframe:ticket/" + self.report["id"]))
        self.settle()
        self.assertEqual((self.w.page, self.w.selected), ("Projects", self.report["id"]))
        self.w.open_answer_link(QUrl("dayframe:day/2026-12-09"))
        self.settle()
        self.assertEqual((self.w.page, self.w.calendar_day), ("Calendar", "2026-12-09"))

        # A slow answer that finishes while the owner is elsewhere is announced once.
        slow = {"id": "slow-run", "seconds": 45, "outcome": "answered"}
        self.assertTrue(self.w.announce_answer(chat, slow, {"proposals": [{}, {}]}))
        self.assertFalse(self.w.announce_answer(chat, slow, {}))
        self.assertFalse(self.w.announce_answer(chat, {"id": "quick", "seconds": 5}, {}))
        self.assertFalse(self.w.announce_answer(chat, {"id": "stop", "seconds": 60}, {"cancelled": True}))
        notice = self.s.notices(5)[0]
        self.assertEqual((notice["source"], notice["title"]), ("assistant", "The local AI answered"))
        self.assertEqual(notice["body"], "“When is the report due?” · 45 s · 2 proposals")
        self.w.assistant_chat = None
        self.w.open_notice(notice)
        self.settle()
        self.assertEqual((self.w.page, self.w.assistant_chat["id"]), ("Assistant", chat["id"]))

        # Turning the Inspector off removes what it kept.
        self.w.settings_section = "integrations"
        self.w.navigate("Settings")
        panel = self.w.settings_panel
        self.assertTrue(panel.fields["aiInspector"].isChecked())
        panel.fields["aiInspector"].setChecked(False)
        panel.apply_ai_thinking()
        self.assertFalse(self.s.settings()["aiInspector"])
        self.assertIsNone(self.s.run(run_id)["inspect"])
        self.assertIsNotNone(self.s.run(run_id), "the thinking stays")

    def test_thinking_is_removed_after_its_time_and_on_request(self):
        from dayframe.ui.views import settings_panel

        day = 86_400_000
        now = int(time.time() * 1000)
        self.s.save_chat({"id": "c", "title": "Kept", "messages": [], "proposals": [], "items": []})
        for name, age in (("old", 40), ("week", 10), ("new", 1)):
            self.s.save_run("c", {"id": name, "started_at": now - age * day, "steps": []})
        self.s.settings({"aiThinkingDays": 30})
        self.w.data = self.s.snapshot()
        self.w.navigate("Assistant")
        self.assertEqual([r["id"] for r in self.s.runs("c")], ["week", "new"])
        self.w.settings_section = "integrations"
        self.w.navigate("Settings")
        panel = self.w.settings_panel
        self.assertIn("on this device", panel.ai_kept.text())
        panel.ai_remove_age.setCurrentIndex(panel.ai_remove_age.findData(7))
        original = settings_panel.confirm
        settings_panel.confirm = lambda *args, **kwargs: True
        try:
            panel.remove_old_thinking()
        finally:
            settings_panel.confirm = original
        self.assertEqual([r["id"] for r in self.s.runs("c")], ["new"])
        self.assertIsNotNone(self.s.chat("c"), "the conversation stays")
        panel.fields["aiKeepThinking"].setChecked(False)
        panel.fields["aiThinkingDisplay"].setCurrentIndex(panel.fields["aiThinkingDisplay"].findData("open"))
        panel.fields["aiThinking"].setCurrentIndex(panel.fields["aiThinking"].findData("deep"))
        panel.apply_ai_thinking()
        saved = self.s.settings()
        self.assertEqual(
            (saved["aiKeepThinking"], saved["aiThinkingDisplay"], saved["aiThinking"]),
            (False, "open", "deep"),
        )
        # Check what it supports runs the capability check and says what it found.
        panel = self.w.settings_panel
        self.assertIn("Not checked yet", panel.ai_supports.text())
        self.fake.llama()
        self.fake.thinking_off = True
        self.fake.default_reasoning = "a b c d e f g h"
        panel.check_ai_supports()
        self.wait(lambda: "llama.cpp" in self.w.settings_panel.ai_supports.text(), 30)
        text = self.w.settings_panel.ai_supports.text()
        self.assertIn("can switch thinking off", text)
        self.assertIn("Thinking levels: Off, Quick, Normal.", text)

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
