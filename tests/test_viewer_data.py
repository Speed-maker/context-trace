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
                "finish_reason": "stop",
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
        self.assertEqual(session["turns"][0]["turn_id"], "turn-001")
        self.assertTrue(session["turns"][0]["paired"])
        self.assertIn("hello world", session["turns"][0]["last_user_preview"])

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
        self.assertEqual(detail["message_rows"][1]["kind"], "replace")
        self.assertEqual(detail["message_rows"][0]["native"]["content"], "same")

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
