"""Unit tests for Freehand's manual conversation pruner.

Run from the patch root:
    python -m unittest discover -s tests -v
"""
from __future__ import annotations

import copy
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from freehand import less_context_buttons as cp  # noqa: E402


def item(role, content, **extra):
    return {"role": role, "content": content, **extra}


def sample():
    items = [
        item("user", "<context>\n<environment>\ncwd: C:\\work\n</environment>\n</context>\n\nhello"),
        item("assistant", "working", reasoning_content="think 1",
             tool_calls=[{"id": "c1", "type": "function", "function": {"name": "bash", "arguments": "{}"}}]),
        item("tool", "output", tool_call_id="c1"),
        item("assistant", "final answer", reasoning_content="think 3"),
        item("user", "继续"),
        item("assistant", "second answer", reasoning_content="think 5"),
    ]
    events = [
        {"type": "user", "n": 0, "text": "hello", "at": 100.0},
        {"type": "assistant", "turn": 1, "text": "working", "at": 101.0},
        {"type": "thought", "text": "think 1", "at": 101.5},
        {"type": "tool", "name": "bash", "at": 102.0},
        {"type": "assistant", "turn": 3, "text": "final answer", "at": 103.0},
        {"type": "user", "n": 1, "text": "继续", "at": 200.0},
        {"type": "assistant", "turn": 4, "text": "second draft", "at": 201.0},
        {"type": "assistant", "turn": 5, "text": "second answer", "at": 202.0},
    ]
    return items, events


class StateFileTests(unittest.TestCase):
    def test_default_state_round_trip(self):
        with tempfile.TemporaryDirectory() as home:
            state = cp.load_state(home, "s1")
            self.assertEqual(state["schema"], cp.SCHEMA)
            self.assertEqual(state["session"], "s1")
            self.assertEqual(state["collapsed"], [])
            self.assertEqual(state["originals"], {})
            cp.save_state(home, "s1", state)
            path = cp.state_path(home, "s1")
            self.assertTrue(path.is_file())
            self.assertEqual(cp.load_state(home, "s1")["session"], "s1")

    def test_bad_or_foreign_state_is_normalized(self):
        with tempfile.TemporaryDirectory() as home:
            path = cp.state_path(home, "s1")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('{"schema": 99, "session": "other", "collapsed": "x", "hidden": [1, "user:0"]}',
                            encoding="utf-8")
            state = cp.load_state(home, "s1")
            self.assertEqual(state["schema"], cp.SCHEMA)
            self.assertEqual(state["session"], "s1")
            self.assertEqual(state["collapsed"], [])
            self.assertEqual(state["hidden"], ["user:0"])
            self.assertEqual(state["excluded"], [])

    def test_legacy_state_directory_is_read_when_new_is_absent(self):
        with tempfile.TemporaryDirectory() as home:
            legacy = cp.legacy_state_path(home, "s1")
            legacy.parent.mkdir(parents=True, exist_ok=True)
            legacy.write_text('{"hidden": ["user:0"], "originals": {"user:0": {"role": "user"}}}', encoding="utf-8")
            state = cp.load_state(home, "s1")
            self.assertEqual(state["hidden"], ["user:0"])
            cp.save_state(home, "s1", state)
            self.assertTrue(cp.state_path(home, "s1").is_file())


class MessageMapTests(unittest.TestCase):
    def test_only_final_assistant_per_user_block_is_visible(self):
        _, events = sample()
        events.insert(1, {"type": "user", "text": "queued", "queued": True, "at": 100.5})
        messages = cp.visible_messages(events)
        self.assertEqual([m["key"] for m in messages],
                         ["user:0", "assistant:3", "user:1", "assistant:5"])
        self.assertEqual(messages[0]["text"], "hello")
        self.assertEqual(messages[1]["text"], "final answer")

    def test_alignment_skips_context_prelude_and_tool_items(self):
        items, events = sample()
        messages = cp.visible_messages(events)
        mapping = cp.align_messages(messages, items)
        self.assertEqual(mapping, {"user:0": 0, "assistant:3": 3, "user:1": 4, "assistant:5": 5})

    def test_alignment_handles_repeated_text_in_order(self):
        items = [
            item("user", "继续"), item("assistant", "same answer"),
            item("user", "继续"), item("assistant", "same answer"),
        ]
        events = [
            {"type": "user", "n": 0, "text": "继续"},
            {"type": "assistant", "turn": 1, "text": "same answer"},
            {"type": "user", "n": 1, "text": "继续"},
            {"type": "assistant", "turn": 2, "text": "same answer"},
        ]
        mapping = cp.align_messages(cp.visible_messages(events), items)
        self.assertEqual(mapping, {"user:0": 0, "assistant:1": 1, "user:1": 2, "assistant:2": 3})

    def test_hidden_message_does_not_steal_later_repeated_text(self):
        items = [
            item("user", "继续"), item("assistant", "same answer"),
            item("user", "继续"), item("assistant", "same answer"),
        ]
        events = [
            {"type": "user", "n": 0, "text": "继续"},
            {"type": "assistant", "turn": 1, "text": "same answer"},
            {"type": "user", "n": 1, "text": "继续"},
            {"type": "assistant", "turn": 2, "text": "same answer"},
        ]
        with tempfile.TemporaryDirectory() as home:
            result = cp.prepare_action(home, "s", events, items, ["user:0", "assistant:1"], "hide")
            state = result["state"]
            self.assertIsNotNone(result["items"])
            cp.save_state(home, "s", state)
            shown = cp.state_for(home, "s", events, result["items"])
            by_key = {m["key"]: m for m in shown["messages"]}
            self.assertFalse(by_key["user:0"]["inContext"])
            self.assertFalse(by_key["assistant:1"]["inContext"])
            self.assertTrue(by_key["user:1"]["inContext"])
            self.assertTrue(by_key["assistant:2"]["inContext"])
            self.assertFalse(by_key["user:1"]["excluded"])
            self.assertEqual(state["hidden"], ["assistant:1", "user:0"])


class HideRestoreTests(unittest.TestCase):
    def test_hide_replaces_items_and_archives_originals(self):
        items, events = sample()
        before = copy.deepcopy(items)
        with tempfile.TemporaryDirectory() as home:
            result = cp.prepare_action(home, "s1", events, items, ["assistant:3"], "hide")
            new = result["items"]
            self.assertEqual(items, before, "caller's list must not be mutated")
            self.assertEqual(item_text(new[3]), "[hidden by user: assistant:3]")
            self.assertEqual(new[3]["role"], "assistant")
            self.assertNotIn("reasoning_content", new[3])
            self.assertEqual(new[0], before[0])
            state = result["state"]
            self.assertEqual(state["hidden"], ["assistant:3"])
            self.assertEqual(state["excluded"], ["assistant:3"])
            self.assertEqual(state["originals"]["assistant:3"], before[3])
            cp.save_state(home, "s1", state)
            self.assertEqual(cp.load_state(home, "s1")["originals"]["assistant:3"], before[3])

            shown = cp.state_for(home, "s1", events, new)
            by_key = {m["key"]: m for m in shown["messages"]}
            self.assertTrue(by_key["assistant:3"]["hidden"])
            self.assertTrue(by_key["assistant:3"]["excluded"])
            self.assertFalse(by_key["assistant:3"]["inContext"])
            self.assertTrue(by_key["user:0"]["inContext"])
            self.assertTrue(by_key["assistant:5"]["inContext"])
            self.assertEqual(shown["stats"], {
                "messages": 4, "inContext": 3, "collapsed": 0, "hidden": 1, "excluded": 1,
            })

    def test_hiding_user_keeps_freehand_context_prelude(self):
        items, events = sample()
        with tempfile.TemporaryDirectory() as home:
            result = cp.prepare_action(home, "s1", events, items, ["user:0"], "hide")
            content = result["items"][0]["content"]
            self.assertTrue(content.startswith("<context>"))
            self.assertTrue(content.endswith("[hidden by user: user:0]"))
            self.assertNotIn("hello", content)
            self.assertEqual(result["state"]["originals"]["user:0"], items[0])

    def test_hide_list_content_with_reasoning(self):
        items = [
            item("user", [{"type": "input_text", "text": "what is this?"}]),
            item("assistant", [{"type": "output_text", "text": "a picture"}],
                 reasoning_content="because", thinking={"hidden": True}),
        ]
        events = [
            {"type": "user", "n": 0, "text": "what is this?"},
            {"type": "assistant", "turn": 1, "text": "a picture"},
        ]
        with tempfile.TemporaryDirectory() as home:
            result = cp.prepare_action(home, "s1", events, items, ["assistant:1"], "hide")
            out = result["items"][1]
            self.assertEqual(out["content"], [{"type": "output_text", "text": "[hidden by user: assistant:1]"}])
            self.assertNotIn("reasoning_content", out)
            self.assertNotIn("thinking", out)

    def test_restore_puts_original_back(self):
        items, events = sample()
        with tempfile.TemporaryDirectory() as home:
            hidden = cp.prepare_action(home, "s1", events, items, ["user:0", "assistant:3"], "hide")
            cp.save_state(home, "s1", hidden["state"])
            restored = cp.prepare_action(home, "s1", events, hidden["items"],
                                         ["user:0", "assistant:3"], "restore")
            self.assertEqual(restored["items"], items)
            state = restored["state"]
            self.assertEqual(state["hidden"], [])
            self.assertEqual(state["excluded"], [])
            self.assertEqual(state["originals"], {})
            cp.save_state(home, "s1", state)
            shown = cp.state_for(home, "s1", events, restored["items"])
            self.assertTrue(all(m["inContext"] and not m["excluded"] for m in shown["messages"]))

    def test_restore_without_placeholder_reveals_but_stays_excluded(self):
        items, events = sample()
        with tempfile.TemporaryDirectory() as home:
            hidden = cp.prepare_action(home, "s1", events, items, ["user:0"], "hide")
            cp.save_state(home, "s1", hidden["state"])
            compacted = [it for it in hidden["items"] if cp._marker_key(it) != "user:0"]
            restored = cp.prepare_action(home, "s1", events, compacted, ["user:0"], "restore")
            self.assertIsNone(restored["items"])
            state = restored["state"]
            self.assertNotIn("user:0", state["hidden"])
            self.assertIn("user:0", state["excluded"])
            self.assertIn("user:0", state["originals"])
            cp.save_state(home, "s1", state)
            shown = cp.state_for(home, "s1", events, compacted)
            by_key = {m["key"]: m for m in shown["messages"]}
            self.assertFalse(by_key["user:0"]["hidden"])
            self.assertTrue(by_key["user:0"]["excluded"])
            self.assertFalse(by_key["user:0"]["inContext"])

    def test_hide_rejects_tool_calling_message(self):
        items = [
            item("user", "hello"),
            item("assistant", "working", tool_calls=[{"id": "c1", "type": "function",
                                                      "function": {"name": "bash", "arguments": "{}"}}]),
            item("tool", "output", tool_call_id="c1"),
            item("user", "next"),
            item("assistant", "done"),
        ]
        events = [
            {"type": "user", "n": 0, "text": "hello"},
            {"type": "assistant", "turn": 1, "text": "working"},
            {"type": "user", "n": 1, "text": "next"},
            {"type": "assistant", "turn": 3, "text": "done"},
        ]
        with tempfile.TemporaryDirectory() as home:
            with self.assertRaisesRegex(ValueError, "tool calls"):
                cp.prepare_action(home, "s", events, items, ["assistant:1"], "hide")
            # A batch is all or nothing: the first message is not hidden either.
            with self.assertRaises(ValueError):
                cp.prepare_action(home, "s", events, items, ["user:0", "assistant:1"], "hide")
            self.assertEqual(cp.load_state(home, "s")["hidden"], [])
            self.assertEqual(items[0], item("user", "hello"))


class ViewStateTests(unittest.TestCase):
    def test_collapse_and_expand_are_presentation_only(self):
        items, events = sample()
        with tempfile.TemporaryDirectory() as home:
            collapsed = cp.prepare_action(home, "s1", events, items, ["user:0", "assistant:5"], "collapse")
            self.assertIsNone(collapsed["items"])
            self.assertEqual(collapsed["state"]["collapsed"], ["assistant:5", "user:0"])
            self.assertEqual(collapsed["state"]["hidden"], [])
            cp.save_state(home, "s1", collapsed["state"])
            shown = cp.state_for(home, "s1", events, items)
            by_key = {m["key"]: m for m in shown["messages"]}
            self.assertTrue(by_key["user:0"]["collapsed"])
            self.assertTrue(by_key["assistant:5"]["collapsed"])
            self.assertTrue(all(m["inContext"] and not m["excluded"] for m in shown["messages"]))
            self.assertEqual(shown["stats"]["collapsed"], 2)

            expanded = cp.prepare_action(home, "s1", events, items, ["user:0"], "expand")
            self.assertEqual(expanded["state"]["collapsed"], ["assistant:5"])
            self.assertEqual(expanded["state"]["hidden"], [])

    def test_hiding_a_collapsed_message_removes_the_collapse_flag(self):
        items, events = sample()
        with tempfile.TemporaryDirectory() as home:
            cp.save_state(home, "s1", cp.prepare_action(home, "s1", events, items, ["user:1"], "collapse")["state"])
            hidden = cp.prepare_action(home, "s1", events, items, ["user:1"], "hide")
            self.assertEqual(hidden["state"]["collapsed"], [])
            self.assertEqual(hidden["state"]["hidden"], ["user:1"])

    def test_compacted_or_model_removed_messages_are_reported_out_of_context(self):
        items, events = sample()
        compacted = [items[0], items[3], items[4], items[5]]      # intermediate work gone; all visible messages stay
        with tempfile.TemporaryDirectory() as home:
            shown = cp.state_for(home, "s1", events, compacted)
            by_key = {m["key"]: m for m in shown["messages"]}
            self.assertTrue(all(m["inContext"] for m in by_key.values()))
            compacted = [items[0], items[3], items[4]]            # the second user message's answer gone
            shown = cp.state_for(home, "s1", events, compacted)
            by_key = {m["key"]: m for m in shown["messages"]}
            self.assertTrue(by_key["user:1"]["inContext"])
            self.assertFalse(by_key["user:1"]["excluded"])
            self.assertFalse(by_key["assistant:5"]["inContext"])
            self.assertTrue(by_key["assistant:5"]["excluded"])

    def test_invalid_actions_and_keys(self):
        items, events = sample()
        with tempfile.TemporaryDirectory() as home:
            with self.assertRaises(ValueError):
                cp.prepare_action(home, "s1", events, items, [], "collapse")
            with self.assertRaises(ValueError):
                cp.prepare_action(home, "s1", events, items, ["nope"], "collapse")
            with self.assertRaises(ValueError):
                cp.prepare_action(home, "s1", events, items, ["user:0"], "delete")
            with self.assertRaises(ValueError):
                cp.prepare_action(home, "s1", events, items, ["x"] * 501, "collapse")
            self.assertEqual(cp.load_state(home, "s1")["hidden"], [])

    def test_fork_state_carries_hidden_messages_kept_by_the_branch(self):
        items, events = sample()
        branch_events = [
            event for event in events
            if not (event.get("type") == "user" and event.get("n") == 1)
            and not (event.get("type") == "assistant" and event.get("turn") in (4, 5))
        ]
        with tempfile.TemporaryDirectory() as home:
            hidden = cp.prepare_action(home, "source", events, items, ["user:0", "assistant:3"], "hide")
            cp.save_state(home, "source", hidden["state"])
            collapsed = cp.prepare_action(
                home, "source", events, hidden["items"], ["user:1", "assistant:5"], "collapse")
            cp.save_state(home, "source", collapsed["state"])
            carried = cp.fork_state(home, "source", "branch", branch_events)
            self.assertEqual(carried["session"], "branch")
            self.assertEqual(carried["hidden"], ["assistant:3", "user:0"])
            self.assertEqual(carried["collapsed"], [])
            self.assertEqual(set(carried["originals"]), {"assistant:3", "user:0"})
            cp.save_state(home, "branch", carried)
            branch_items = hidden["items"][:4]
            restored = cp.prepare_action(
                home, "branch", branch_events, branch_items, ["user:0", "assistant:3"], "restore")
            self.assertEqual(restored["items"], items[:4])
            self.assertEqual(restored["state"]["hidden"], [])


class ProviderShapeTests(unittest.TestCase):
    def test_openai_responses_message_items(self):
        items = [
            {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "hello"}]},
            {"type": "message", "role": "assistant", "id": "msg_1",
             "content": [{"type": "output_text", "text": "answer"}]},
            {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "next"}]},
            {"type": "message", "role": "assistant", "id": "msg_2",
             "content": [{"type": "output_text", "text": "done"}]},
        ]
        events = [
            {"type": "user", "n": 0, "text": "hello"},
            {"type": "assistant", "turn": 1, "text": "answer"},
            {"type": "user", "n": 1, "text": "next"},
            {"type": "assistant", "turn": 2, "text": "done"},
        ]
        with tempfile.TemporaryDirectory() as home:
            hidden = cp.prepare_action(home, "s", events, items, ["assistant:1"], "hide")
            out = hidden["items"][1]
            self.assertEqual(out["type"], "message")
            self.assertEqual(out["role"], "assistant")
            self.assertEqual(out["content"], [{"type": "output_text", "text": "[hidden by user: assistant:1]"}])
            cp.save_state(home, "s", hidden["state"])
            shown = cp.state_for(home, "s", events, hidden["items"])
            self.assertEqual([m["inContext"] for m in shown["messages"]], [True, False, True, True])
            restored = cp.prepare_action(home, "s", events, hidden["items"], ["assistant:1"], "restore")
            self.assertEqual(restored["items"], items)

    def test_anthropic_thinking_block_is_removed_on_hide(self):
        items = [
            {"role": "user", "content": [{"type": "text", "text": "hello"}]},
            {"role": "assistant", "content": [
                {"type": "thinking", "thinking": "secret", "signature": "sig"},
                {"type": "text", "text": "answer"},
            ]},
            {"role": "user", "content": [{"type": "text", "text": "next"}]},
            {"role": "assistant", "content": [{"type": "text", "text": "done"}]},
        ]
        events = [
            {"type": "user", "n": 0, "text": "hello"},
            {"type": "assistant", "turn": 1, "text": "answer"},
            {"type": "user", "n": 1, "text": "next"},
            {"type": "assistant", "turn": 2, "text": "done"},
        ]
        with tempfile.TemporaryDirectory() as home:
            hidden = cp.prepare_action(home, "s", events, items, ["assistant:1"], "hide")
            self.assertEqual(hidden["items"][1]["content"],
                             [{"type": "text", "text": "[hidden by user: assistant:1]"}])
            self.assertEqual(hidden["state"]["originals"]["assistant:1"], items[1])


def item_text(item):
    return cp.item_text(item)


if __name__ == "__main__":
    unittest.main()
