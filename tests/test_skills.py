"""Skills for the local AI (D-129): reading SKILL.md folders, choosing the few that fit a
request, reading them piece by piece, and the use_skill tool. Skills are made up here, in
throwaway folders under build/test-data."""

import json
import unittest
import uuid
from pathlib import Path

from dayframe.data.store import Store
from dayframe.integrations import assistant as A
from dayframe.integrations import skills as SK

BASE = Path("build/test-data")


def write_skill(folder, name, description, body="Do it well.\n", extra=""):
    path = Path(folder) / name
    path.mkdir(parents=True, exist_ok=True)
    (path / "SKILL.md").write_text(
        "---\nname: %s\ndescription: %s\n%s---\n\n%s" % (name, description, extra, body), encoding="utf-8"
    )
    return path


class SkillFileTests(unittest.TestCase):
    def setUp(self):
        self.root = BASE / uuid.uuid4().hex

    def test_front_matter_reads_the_fields_the_format_uses(self):
        fields, body = SK.front_matter(
            "﻿---\n"
            'name: "slides"\n'
            "description: >\n  Make decks\n  and talks.\n"
            "metadata:\n  author: someone\n  version: '2'\n"
            "license: 'MIT'\n"
            "---\n\n# Body\n"
        )
        self.assertEqual(fields, {"name": "slides", "description": "Make decks and talks.", "license": "MIT"})
        self.assertEqual(body, "# Body\n")
        self.assertEqual(SK.front_matter("# No front matter"), ({}, "# No front matter"))
        literal, _ = SK.front_matter("---\ndescription: |\n  one\n  two\n---\n")
        self.assertEqual(literal["description"], "one\ntwo")

    def test_skills_are_found_in_folders_and_the_owners_win(self):
        shipped = SK.find([(SK.builtin_folder(), "DayFrame")])
        names = [s["name"] for s in shipped]
        self.assertIn("knowledge-notes", names)
        self.assertIn("presentations", names)
        for skill in shipped:
            self.assertTrue(SK.NAME.match(skill["name"]), skill["name"])
            self.assertEqual(skill["folder"].name, skill["name"])
            self.assertLessEqual(len(skill["description"]), SK.MAX_DESCRIPTION)

        own = self.root / "skills"
        write_skill(own, "presentations", "Our own house style for slide decks.")
        # A cloned repository keeps its skills deeper down; dot folders are left alone.
        write_skill(own / "repo" / "skills", "team-style", "How the team writes memos.")
        write_skill(own / ".hidden", "secret", "Never found.")
        write_skill(own, "no-description", "")
        odd = write_skill(own, "Odd Name", "A skill whose name breaks the rules.")
        found = SK.find([(SK.builtin_folder(), "DayFrame"), (own, "Yours"), (self.root / "missing", "None")])
        by_name = {s["name"]: s for s in found}
        self.assertEqual(by_name["presentations"]["source"], "Yours")
        self.assertEqual(by_name["presentations"]["description"], "Our own house style for slide decks.")
        self.assertIn("team-style", by_name)
        self.assertNotIn("secret", by_name)
        self.assertNotIn("no-description", by_name)
        self.assertEqual(by_name["odd-name"]["folder"], odd)

    def test_only_skills_that_fit_the_request_are_chosen(self):
        skills = SK.find([(SK.builtin_folder(), "DayFrame")])

        def chosen(*texts, used=()):
            return [s["name"] for s in SK.relevant(skills, list(texts), used=used)]

        self.assertEqual(chosen("Make a presentation for the Acme kickoff"), ["presentations"])
        self.assertEqual(chosen("Put together slides for Monday"), ["presentations"])
        self.assertEqual(chosen("プレゼン資料を作って"), ["presentations"])
        self.assertEqual(chosen("Write meeting notes from this"), ["knowledge-notes"])
        self.assertEqual(chosen("議事録をまとめて"), ["knowledge-notes"])
        self.assertEqual(chosen("File this under the project note"), ["knowledge-notes"])
        # Unrelated requests bring no skill, so nothing is added to the prompt.
        for text in ("What is due this week?", "Plan my day around my calendar", "Take a screenshot", ""):
            self.assertEqual(chosen(text), [], text)
        # A short follow-up still finds the skill the request before it needed.
        self.assertEqual(chosen("yes, do that", "Make slides for the kickoff"), ["presentations"])
        # A skill the conversation already read stays.
        self.assertEqual(chosen("thanks", used=["knowledge-notes"]), ["knowledge-notes"])
        self.assertEqual(SK.named(skills, "Knowledge Notes")["name"], "knowledge-notes")
        self.assertIsNone(SK.named(skills, "nothing"))

    def test_a_skill_is_read_in_pieces_and_its_files_only_inside_it(self):
        folder = write_skill(self.root, "long-one", "A long skill.", "line of text\n" * 2000)
        (folder / "references").mkdir()
        (folder / "references" / "guide.md").write_text("# Guide\nUse it.", encoding="utf-8")
        (folder / "logo.png").write_bytes(b"\x89PNG")
        (self.root / "outside.md").write_text("Not part of the skill", encoding="utf-8")
        skill = SK.find([(self.root, "Yours")])[0]
        first = SK.read(skill)
        self.assertLessEqual(len(first["text"]), SK.PIECE)
        self.assertTrue(first["text"].endswith("\n"))
        self.assertEqual(first["files"], ["logo.png", "references/guide.md"])
        second = SK.read(skill, offset=first["next_offset"])
        self.assertNotIn("files", second)
        self.assertEqual(SK.read(skill, "references/guide.md")["text"], "# Guide\nUse it.")
        for bad in ("../outside.md", "logo.png", "nothing.md"):
            with self.assertRaises(SK.SkillError, msg=bad):
                SK.read(skill, bad)


class SkillToolTests(unittest.TestCase):
    def setUp(self):
        self.s = Store(BASE / uuid.uuid4().hex)
        self.s.register("owner", "pw")
        self.skills = SK.find([(SK.builtin_folder(), "DayFrame")])

    def tearDown(self):
        self.s.close()

    def test_use_skill_reads_finds_and_says_when_there_are_none(self):
        ctx = A.Context(self.s.snapshot(), skills=self.skills)
        read = A.run_tool(ctx, "use_skill", {"skill": "presentations"})
        self.assertIn("storyline", read["text"].lower())
        self.assertEqual(read["files"], ["references/marp.md"])
        self.assertEqual(
            A.activity_line("use_skill", {"skill": "presentations"}, read), "Read the skill presentations"
        )
        marp = A.run_tool(ctx, "use_skill", {"skill": "presentations", "file": "references/marp.md"})
        self.assertIn("marp: true", marp["text"])
        found = A.run_tool(ctx, "use_skill", {"skill": "slides for a talk"})
        self.assertEqual([s["name"] for s in found["skills"]], ["presentations"])
        listed = A.run_tool(ctx, "use_skill", {"skill": "gardening"})
        self.assertEqual(listed["found"], 0)
        self.assertIn("knowledge-notes", listed["skills"])
        self.assertIn("error", A.run_tool(ctx, "use_skill", {"skill": "presentations", "file": "../x.md"}))
        self.assertIn(
            "Settings", A.run_tool(A.Context(self.s.snapshot()), "use_skill", {"skill": "x"})["error"]
        )

    def test_the_answer_names_only_the_skills_that_fit(self):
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

        client = Scripted(
            [{"tool_calls": [("use_skill", {"skill": "presentations"})]}, {"content": "Here is the outline."}]
        )
        history = [{"role": "user", "content": "Make a presentation about the Q1 plan"}]
        result = A.answer(client, history, self.s.snapshot(), skills=self.skills)
        system = client.seen[0][0]["content"]
        self.assertIn("presentations: Plan and write presentations", system)
        self.assertNotIn("knowledge-notes", system)
        self.assertIn("use_skill", client.tools[0])
        # The skill's text reaches the model only because it asked for it.
        self.assertNotIn("understand the brief", system.lower())
        self.assertIn("understand the brief", client.seen[1][-1]["content"].lower())

        # The next turn keeps the skill it read, even for a short reply.
        later = history + result["messages"] + [{"role": "user", "content": "Shorter, please"}]
        client = Scripted([{"content": "Done."}])
        A.answer(client, later, self.s.snapshot(), skills=self.skills)
        self.assertIn("presentations: Plan", client.seen[0][0]["content"])

        client = Scripted([{"content": "Tuesday."}])
        A.answer(
            client,
            [{"role": "user", "content": "What is due this week?"}],
            self.s.snapshot(),
            skills=self.skills,
        )
        system = client.seen[0][0]["content"]
        self.assertIn("use_skill with a few words finds one (2 set up)", system)
        self.assertNotIn("presentations:", system)

        client = Scripted([{"content": "Hi."}])
        A.answer(client, [{"role": "user", "content": "Make slides"}], self.s.snapshot())
        self.assertNotIn("use_skill", client.tools[0])
        self.assertNotIn("Skills are", client.seen[0][0]["content"])

    def test_every_mode_can_read_skills(self):
        for key in A.MODES:
            names = A.mode_tools(key)
            self.assertTrue(names is None or "use_skill" in names, key)
