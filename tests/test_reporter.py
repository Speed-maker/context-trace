import json
import tempfile
import unittest
from pathlib import Path

from compare_tools.models import MessageSummary
from compare_tools.organizer import ensure_compare_layout
from compare_tools.reporter import align_messages, render_session_report


class ReporterTests(unittest.TestCase):
    def test_align_messages_handles_insert_without_cascading_replace(self):
        native = [
            MessageSummary(index=0, role="system", length=6, preview="system", text="system"),
            MessageSummary(index=1, role="user", length=5, preview="hello", text="hello"),
            MessageSummary(index=2, role="assistant", length=5, preview="reply", text="reply"),
        ]
        lossless = [
            MessageSummary(index=0, role="system", length=6, preview="system", text="system"),
            MessageSummary(
                index=1, role="system", length=13, preview="extra context", text="extra context"
            ),
            MessageSummary(index=2, role="user", length=5, preview="hello", text="hello"),
            MessageSummary(index=3, role="assistant", length=5, preview="reply", text="reply"),
        ]

        diffs = align_messages(native, lossless)

        self.assertEqual(len(diffs), 1)
        self.assertEqual(diffs[0].kind, "insert")
        self.assertEqual(diffs[0].lossless.text, "extra context")

    def test_render_session_report(self):
        native_payload = {
            "body": {
                "model": "model-a",
                "messages": [
                    {"role": "system", "content": "native system"},
                    {"role": "user", "content": "hello"},
                ],
                "tools": [],
                "stream": True,
            }
        }
        lossless_payload = {
            "body": {
                "model": "model-a",
                "messages": [
                    {"role": "system", "content": "native system\nextra injected rule"},
                    {"role": "user", "content": "hello"},
                    {"role": "assistant", "content": "cached context"},
                ],
                "tools": [{"type": "function"}],
                "tool_choice": "auto",
                "stream": True,
            }
        }

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "context-compare"
            ensure_compare_layout(root)
            native_dir = root / "openclaw-native" / "session-001"
            native_dir.mkdir(parents=True, exist_ok=True)
            lossless_dir = root / "lossless-claw" / "session-001"
            lossless_dir.mkdir(parents=True, exist_ok=True)

            (native_dir / "turn-001-request.json").write_text(
                json.dumps(native_payload, ensure_ascii=False),
                encoding="utf-8",
            )
            (lossless_dir / "turn-001-request.json").write_text(
                json.dumps(lossless_payload, ensure_ascii=False),
                encoding="utf-8",
            )

            report = render_session_report(root, "session-001")

        self.assertIn("### 摘要", report)
        self.assertIn("tools 数量: 0 -> 1", report)
        self.assertIn("lossless-claw 新增片段", report)
        self.assertIn("### Messages 差异概览", report)
        self.assertIn("#### 新增消息", report)
        self.assertIn("cached context", report)

    def test_render_session_report_verbose(self):
        native_payload = {
            "body": {
                "model": "model-a",
                "messages": [
                    {"role": "system", "content": "line-a\nline-b"},
                    {"role": "user", "content": "hello"},
                ],
                "tools": [],
                "stream": True,
            }
        }
        lossless_payload = {
            "body": {
                "model": "model-a",
                "messages": [
                    {"role": "system", "content": "line-a\nline-b\nline-c"},
                    {"role": "user", "content": "hello"},
                    {"role": "assistant", "content": "ctx-1"},
                    {"role": "assistant", "content": "ctx-2"},
                    {"role": "assistant", "content": "ctx-3"},
                    {"role": "assistant", "content": "ctx-4"},
                    {"role": "assistant", "content": "ctx-5"},
                    {"role": "assistant", "content": "ctx-6"},
                ],
                "tools": [{"type": "function"}],
                "tool_choice": "auto",
                "stream": True,
            }
        }

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "context-compare"
            ensure_compare_layout(root)
            native_dir = root / "openclaw-native" / "session-002"
            native_dir.mkdir(parents=True, exist_ok=True)
            lossless_dir = root / "lossless-claw" / "session-002"
            lossless_dir.mkdir(parents=True, exist_ok=True)

            (native_dir / "turn-001-request.json").write_text(
                json.dumps(native_payload, ensure_ascii=False),
                encoding="utf-8",
            )
            (lossless_dir / "turn-001-request.json").write_text(
                json.dumps(lossless_payload, ensure_ascii=False),
                encoding="utf-8",
            )

            report = render_session_report(root, "session-002", verbose=True)

        self.assertIn("ctx-6", report)
        self.assertIn("lossless 新增", report)


if __name__ == "__main__":
    unittest.main()
