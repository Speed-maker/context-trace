import json
import tempfile
import unittest
from pathlib import Path

from compare_tools.organizer import ensure_compare_layout
from compare_tools.viewer_data import get_session, get_turn_compare, list_sessions


def write_turn(
    root: Path,
    source: str,
    session: str,
    turn: int,
    *,
    messages,
    tools=None,
    model="model-a",
    stream=True,
    response_text="assistant reply",
    finish_reason="stop",
):
    session_dir = root / source / session
    session_dir.mkdir(parents=True, exist_ok=True)
    turn_id = f"turn-{turn:03d}"
    request = {
        "body": {
            "model": model,
            "messages": messages,
            "tools": tools or [],
            "stream": stream,
            "store": False,
            "max_completion_tokens": 2048,
        }
    }
    response = {
        "id": f"response-{source}-{turn}",
        "object": "chat.completion",
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": response_text},
                "finish_reason": finish_reason,
            }
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12},
    }
    (session_dir / f"{turn_id}-request.json").write_text(
        json.dumps(request, ensure_ascii=False),
        encoding="utf-8",
    )
    (session_dir / f"{turn_id}-response.txt").write_text(
        json.dumps(response, ensure_ascii=False),
        encoding="utf-8",
    )


class ViewerDataTests(unittest.TestCase):
    def test_list_sessions_and_missing_sides(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "context-compare"
            ensure_compare_layout(root)
            write_turn(
                root,
                "openclaw-native",
                "session-001",
                1,
                messages=[{"role": "user", "content": "hello"}],
            )
            write_turn(
                root,
                "lossless-claw",
                "session-001",
                1,
                messages=[{"role": "user", "content": "hello"}],
            )
            write_turn(
                root,
                "openclaw-native",
                "session-002",
                1,
                messages=[{"role": "user", "content": "native only"}],
            )

            sessions = list_sessions(root)

        by_name = {session["name"]: session for session in sessions}
        self.assertEqual(by_name["session-001"]["paired_turn_count"], 1)
        self.assertEqual(by_name["session-002"]["paired_turn_count"], 0)
        self.assertEqual(by_name["session-002"]["missing_lossless_turns"], ["turn-001"])

    def test_get_session_returns_turn_summaries(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "context-compare"
            ensure_compare_layout(root)
            write_turn(
                root,
                "openclaw-native",
                "session-001",
                1,
                messages=[{"role": "user", "content": "hello world"}],
                response_text="native answer",
            )
            write_turn(
                root,
                "lossless-claw",
                "session-001",
                1,
                messages=[{"role": "user", "content": "hello world"}],
                response_text="lossless answer",
            )

            session = get_session(root, "session-001")

        self.assertEqual(session["session"]["name"], "session-001")
        self.assertEqual(session["turns"][0]["turn_id"], "question-001")
        self.assertEqual(session["turns"][0]["alignment"], "user-question")
        self.assertEqual(session["turns"][0]["native_turn_id"], "turn-001")
        self.assertEqual(session["turns"][0]["lossless_turn_id"], "turn-001")
        self.assertTrue(session["turns"][0]["paired"])
        self.assertIn("hello world", session["turns"][0]["last_user_preview"])

    def test_get_session_lists_final_context_questions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "context-compare"
            ensure_compare_layout(root)
            write_turn(
                root,
                "openclaw-native",
                "session-001",
                1,
                messages=[{"role": "user", "content": "weather in hangzhou"}],
                response_text="native final",
            )
            write_turn(
                root,
                "openclaw-native",
                "session-001",
                2,
                messages=[
                    {"role": "user", "content": "weather in hangzhou"},
                    {"role": "tool", "content": "sunny"},
                ],
                response_text="native asks tool",
                finish_reason="tool_calls",
            )
            write_turn(
                root,
                "lossless-claw",
                "session-001",
                1,
                messages=[{"role": "user", "content": "weather in hangzhou"}],
                response_text="lossless final",
            )

            session = get_session(root, "session-001")
            detail = get_turn_compare(root, "session-001", "final-context")

        self.assertEqual(len(session["turns"]), 1)
        self.assertEqual(session["turns"][0]["turn_id"], "question-001")
        self.assertEqual(session["turns"][0]["native_turn_ids"], ["turn-001", "turn-002"])
        self.assertEqual(session["turns"][0]["native_turn_id"], "turn-002")
        self.assertEqual(session["turns"][0]["lossless_turn_ids"], ["turn-001"])
        self.assertEqual(detail["alignment"], "final-context")
        self.assertEqual(detail["native_turn_ids"], ["turn-001"])
        self.assertEqual(detail["lossless_turn_ids"], ["turn-001"])
        self.assertEqual(detail["qa"]["native"]["assistant"], "native final")

    def test_turn_compare_extracts_qa_and_diffs(self):
        native_tool = {
            "type": "function",
            "function": {"name": "lookup", "parameters": {"type": "object"}},
        }
        changed_tool = {
            "type": "function",
            "function": {
                "name": "lookup",
                "parameters": {"type": "object", "required": ["q"]},
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "context-compare"
            ensure_compare_layout(root)
            write_turn(
                root,
                "openclaw-native",
                "session-001",
                1,
                messages=[
                    {"role": "system", "content": "system"},
                    {"role": "user", "content": "plan trip"},
                ],
                tools=[native_tool],
                model="model-a",
                response_text="native answer",
            )
            write_turn(
                root,
                "lossless-claw",
                "session-001",
                1,
                messages=[
                    {"role": "system", "content": "system with memory"},
                    {"role": "user", "content": "plan trip"},
                    {"role": "assistant", "content": "cached context"},
                ],
                tools=[changed_tool],
                model="model-b",
                response_text="lossless answer",
            )

            detail = get_turn_compare(root, "session-001", "turn-001")

        self.assertEqual(detail["qa"]["native"]["user"], "plan trip")
        self.assertEqual(detail["qa"]["lossless"]["assistant"], "lossless answer")
        self.assertGreaterEqual(len(detail["message_diffs"]), 1)
        self.assertEqual(detail["diff_summary"]["messages"]["replace"], 1)
        self.assertEqual(detail["diff_summary"]["messages"]["insert"], 1)
        self.assertEqual(detail["diff_summary"]["tools"]["replace"], 1)
        self.assertGreaterEqual(detail["diff_summary"]["params"]["total"], 1)
        changed_metrics = {
            item["key"]
            for item in detail["diff_summary"]["key_metrics"]
            if item["changed"]
        }
        self.assertIn("model", changed_metrics)
        self.assertIn("messages_count", changed_metrics)
        replace_rows = [
            row for row in detail["message_rows"] if row["kind"] == "replace"
        ]
        self.assertTrue(replace_rows)
        self.assertIn("text_diff", replace_rows[0])
        self.assertIn("row_id", replace_rows[0])
        self.assertEqual(replace_rows[0]["status"], "replace")
        self.assertEqual(replace_rows[0]["native_index"], 0)
        self.assertEqual(replace_rows[0]["lossless_index"], 0)
        self.assertEqual(detail["tool_diffs"][0]["kind"], "replace")
        param_keys = {diff["key"] for diff in detail["param_diffs"]}
        self.assertIn("model", param_keys)
        self.assertIn("response_model", param_keys)

    def test_message_rows_include_equal_rows_for_show_all(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "context-compare"
            ensure_compare_layout(root)
            write_turn(
                root,
                "openclaw-native",
                "session-001",
                1,
                messages=[
                    {"role": "system", "content": "same"},
                    {"role": "user", "content": "hello"},
                ],
            )
            write_turn(
                root,
                "lossless-claw",
                "session-001",
                1,
                messages=[
                    {"role": "system", "content": "same"},
                    {"role": "user", "content": "hello changed"},
                ],
            )

            detail = get_turn_compare(root, "session-001", "turn-001")

        self.assertEqual(detail["message_rows"][0]["kind"], "equal")
        self.assertEqual(detail["message_rows"][0]["native"]["content"], "same")
        self.assertEqual(detail["message_rows"][0]["text_diff"][0]["kind"], "equal")
        self.assertEqual(detail["message_rows"][1]["kind"], "delete")
        self.assertEqual(detail["message_rows"][1]["native"]["content"], "hello")
        self.assertEqual(detail["message_rows"][2]["kind"], "insert")
        self.assertEqual(detail["message_rows"][2]["lossless"]["content"], "hello changed")

    def test_message_rows_include_line_diff_for_replace_insert_and_delete(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "context-compare"
            ensure_compare_layout(root)
            write_turn(
                root,
                "openclaw-native",
                "session-001",
                1,
                messages=[
                    {"role": "system", "content": "same\nnative only\nkeep"},
                ],
            )
            write_turn(
                root,
                "lossless-claw",
                "session-001",
                1,
                messages=[
                    {"role": "system", "content": "same\nlossless only\nkeep"},
                ],
            )

            detail = get_turn_compare(root, "session-001", "turn-001")

        replace = next(row for row in detail["message_rows"] if row["kind"] == "replace")
        kinds = [line["kind"] for line in replace["text_diff"]]
        self.assertIn("equal", kinds)
        self.assertIn("removed", kinds)
        self.assertIn("added", kinds)
        paired_change = next(
            pair
            for pair in replace["text_diff_pairs"]
            if pair["native"]["kind"] == "removed"
        )
        self.assertEqual(paired_change["native"]["text"], "native only")
        self.assertEqual(paired_change["lossless"]["kind"], "added")
        self.assertEqual(paired_change["lossless"]["text"], "lossless only")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "context-compare"
            ensure_compare_layout(root)
            write_turn(
                root,
                "openclaw-native",
                "session-001",
                1,
                messages=[
                    {"role": "system", "content": "same"},
                    {"role": "assistant", "content": "removed message"},
                ],
            )
            write_turn(
                root,
                "lossless-claw",
                "session-001",
                1,
                messages=[{"role": "system", "content": "same"}],
            )
            detail = get_turn_compare(root, "session-001", "turn-001")
        delete = next(row for row in detail["message_rows"] if row["kind"] == "delete")
        self.assertEqual({line["kind"] for line in delete["text_diff"]}, {"removed"})

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "context-compare"
            ensure_compare_layout(root)
            write_turn(
                root,
                "openclaw-native",
                "session-001",
                1,
                messages=[{"role": "system", "content": "same"}],
            )
            write_turn(
                root,
                "lossless-claw",
                "session-001",
                1,
                messages=[
                    {"role": "system", "content": "same"},
                    {"role": "assistant", "content": "added message"},
                ],
            )
            detail = get_turn_compare(root, "session-001", "turn-001")
        insert = next(row for row in detail["message_rows"] if row["kind"] == "insert")
        self.assertEqual({line["kind"] for line in insert["text_diff"]}, {"added"})

    def test_message_rows_do_not_replace_different_roles(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "context-compare"
            ensure_compare_layout(root)
            write_turn(
                root,
                "openclaw-native",
                "session-001",
                1,
                messages=[
                    {"role": "user", "content": "weather"},
                    {"role": "assistant", "content": "I will check."},
                    {"role": "tool", "content": "{\"weather\":\"sunny\"}"},
                    {"role": "assistant", "content": "It is sunny."},
                ],
            )
            write_turn(
                root,
                "lossless-claw",
                "session-001",
                1,
                messages=[
                    {"role": "user", "content": "weather"},
                    {"role": "assistant", "content": "It is sunny."},
                ],
            )

            detail = get_turn_compare(root, "session-001", "question-001")

        cross_role_replaces = [
            row
            for row in detail["message_rows"]
            if row["kind"] == "replace"
            and row.get("native", {}).get("role") != row.get("lossless", {}).get("role")
        ]
        self.assertEqual(cross_role_replaces, [])
        deleted_roles = [
            row.get("native", {}).get("role")
            for row in detail["message_rows"]
            if row["kind"] == "delete"
        ]
        self.assertIn("tool", deleted_roles)

    def test_message_rows_align_blocks_by_user_question(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "context-compare"
            ensure_compare_layout(root)
            write_turn(
                root,
                "openclaw-native",
                "session-001",
                1,
                messages=[
                    {"role": "system", "content": "same system"},
                    {"role": "user", "content": "first question"},
                    {"role": "assistant", "content": "I need a tool."},
                    {"role": "tool", "content": "{\"result\":\"ok\"}"},
                    {"role": "assistant", "content": "first answer"},
                    {"role": "user", "content": "second question"},
                    {"role": "assistant", "content": "second answer"},
                ],
            )
            write_turn(
                root,
                "lossless-claw",
                "session-001",
                1,
                messages=[
                    {"role": "system", "content": "same system"},
                    {"role": "user", "content": "first question"},
                    {"role": "assistant", "content": "first answer"},
                    {"role": "user", "content": "second question"},
                    {"role": "assistant", "content": "second answer"},
                ],
            )

            detail = get_turn_compare(root, "session-001", "final-context")

        second_question_rows = [
            row
            for row in detail["message_rows"]
            if row.get("native", {}).get("content") == "second question"
            or row.get("lossless", {}).get("content") == "second question"
        ]
        self.assertEqual(len(second_question_rows), 1)
        self.assertEqual(second_question_rows[0]["kind"], "equal")
        self.assertEqual(second_question_rows[0]["native"]["role"], "user")
        self.assertEqual(second_question_rows[0]["lossless"]["role"], "user")
        question_rows = detail["question_rows"]
        first_question = next(row for row in question_rows if row["question"] == "first question")
        inner_roles = [
            (
                row["kind"],
                row.get("native", {}).get("role"),
                row.get("lossless", {}).get("role"),
            )
            for row in first_question["message_rows"]
        ]
        self.assertIn(("delete", "tool", None), inner_roles)
        self.assertEqual(
            [
                row
                for row in first_question["message_rows"]
                if row["kind"] == "replace"
                and row.get("native", {}).get("role") != row.get("lossless", {}).get("role")
            ],
            [],
        )

    def test_message_rows_align_user_questions_ignoring_envelope_timestamps(self):
        native_question = (
            'Sender (untrusted metadata):\n```json\n{"label":"openclaw-control-ui"}\n```\n\n'
            "[Wed 2026-05-27 14:32 GMT+8] "
            "我下个月要去伦敦出差一周，第一次去英国，能帮我梳理一下出行前的准备清单吗？"
        )
        lossless_question = (
            'Sender (untrusted metadata):\n```json\n{"label":"openclaw-control-ui"}\n```\n\n'
            "[Wed 2026-05-27 11:36 GMT+8] "
            "我下个月要去伦敦出差一周，第一次去英国，能帮我梳理一下出行前的准备清单吗？"
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "context-compare"
            ensure_compare_layout(root)
            write_turn(
                root,
                "openclaw-native",
                "session-001",
                1,
                messages=[
                    {"role": "user", "content": native_question},
                    {"role": "assistant", "content": "native answer"},
                ],
            )
            write_turn(
                root,
                "lossless-claw",
                "session-001",
                1,
                messages=[
                    {"role": "user", "content": lossless_question},
                    {"role": "assistant", "content": "lossless answer"},
                ],
            )

            detail = get_turn_compare(root, "session-001", "final-context")

        london_rows = [
            row
            for row in detail["question_rows"]
            if "我下个月要去伦敦出差一周" in row.get("question", "")
        ]
        self.assertEqual(len(london_rows), 1)
        self.assertEqual(london_rows[0]["kind"], "equal")
        self.assertEqual(london_rows[0]["native_messages"][0]["role"], "user")
        self.assertEqual(london_rows[0]["lossless_messages"][0]["role"], "user")

    def test_question_blocks_collapse_duplicate_user_anchors(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "context-compare"
            ensure_compare_layout(root)
            question = "灵隐寺需要提前预约门票吗？"
            write_turn(
                root,
                "openclaw-native",
                "session-001",
                1,
                messages=[
                    {"role": "user", "content": question},
                    {"role": "assistant", "content": "native answer"},
                ],
            )
            write_turn(
                root,
                "lossless-claw",
                "session-001",
                1,
                messages=[
                    {"role": "user", "content": question},
                    {"role": "user", "content": question},
                    {"role": "assistant", "content": "lossless answer"},
                ],
            )

            detail = get_turn_compare(root, "session-001", "question-001")

        row = detail["question_rows"][0]
        self.assertEqual(
            [message["role"] for message in row["lossless_messages"]],
            ["user", "assistant"],
        )
        self.assertEqual(
            [
                message_row
                for message_row in row["message_rows"]
                if message_row.get("lossless", {}).get("role") == "user"
            ],
            [row["message_rows"][0]],
        )

    def test_message_rows_preserve_assistant_tool_calls(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "context-compare"
            ensure_compare_layout(root)
            write_turn(
                root,
                "lossless-claw",
                "session-001",
                1,
                messages=[
                    {"role": "user", "content": "what did I ask about Canary Wharf?"},
                    {
                        "role": "assistant",
                        "content": "让我查一下完整的对话记录来确认：",
                        "tool_calls": [
                            {
                                "id": "call00UeliM8oX4KEWVDCsXu4Y7419",
                                "type": "function",
                                "function": {
                                    "name": "lcm_expand_query",
                                    "arguments": "{\"query\":\"canary wharf\"}",
                                },
                            }
                        ],
                    },
                ],
            )

            detail = get_turn_compare(root, "session-001", "question-001")

        assistant = detail["question_rows"][0]["lossless_messages"][1]
        self.assertIn("让我查一下完整的对话记录来确认：", assistant["content"])
        self.assertIn("tool_calls", assistant["content"])
        self.assertIn("lcm_expand_query", assistant["content"])
        self.assertGreater(assistant["length"], 16)

    def test_message_rows_preserve_non_text_content_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "context-compare"
            ensure_compare_layout(root)
            write_turn(
                root,
                "lossless-claw",
                "session-001",
                1,
                messages=[
                    {"role": "user", "content": "show image"},
                    {
                        "role": "assistant",
                        "content": [
                            {"type": "text", "text": "Here is the image."},
                            {"type": "image_url", "image_url": {"url": "https://example.test/a.png"}},
                        ],
                    },
                ],
            )

            detail = get_turn_compare(root, "session-001", "question-001")

        assistant = detail["question_rows"][0]["lossless_messages"][1]
        self.assertIn("Here is the image.", assistant["content"])
        self.assertIn("image_url", assistant["content"])

    def test_old_sse_response_is_supported(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "context-compare"
            ensure_compare_layout(root)
            write_turn(
                root,
                "openclaw-native",
                "session-001",
                1,
                messages=[{"role": "user", "content": "hello"}],
            )
            response_path = (
                root
                / "openclaw-native"
                / "session-001"
                / "turn-001-response.txt"
            )
            response_path.write_text(
                'data: {"choices":[{"delta":{"role":"assistant","content":"hi"},"finish_reason":null}]}\n\n'
                'data: {"choices":[{"delta":{"content":" there"},"finish_reason":"stop"}],"usage":{"total_tokens":3}}\n\n'
                "data: [DONE]\n\n",
                encoding="utf-8",
            )

            detail = get_turn_compare(root, "session-001", "turn-001")

        self.assertEqual(detail["qa"]["native"]["assistant"], "hi there")
        self.assertEqual(detail["native_detail"]["params"]["usage"]["total_tokens"], 3)


if __name__ == "__main__":
    unittest.main()
