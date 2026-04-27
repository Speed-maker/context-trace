import json
import tempfile
import unittest
from pathlib import Path

from compare_tools.organizer import ensure_compare_layout
from compare_tools.reporter import render_session_report


class ReporterTests(unittest.TestCase):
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
        self.assertIn("cached context", report)


if __name__ == "__main__":
    unittest.main()

