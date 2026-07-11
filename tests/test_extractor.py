import json
import tempfile
import unittest
from pathlib import Path

from compare_tools.extractor import extract_turn_summary


class ExtractorTests(unittest.TestCase):
    def test_extract_turn_summary(self):
        payload = {
            "body": {
                "model": "moonshot/kimi-k2.6",
                "messages": [
                    {"role": "system", "content": "system rule"},
                    {"role": "user", "content": "hello world"},
                ],
                "tools": [{"type": "function"}],
                "tool_choice": "auto",
                "stream": True,
                "max_tokens": 2048,
            }
        }

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "turn-001-request.json"
            path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            summary = extract_turn_summary(path)

        self.assertEqual(summary.model, "moonshot/kimi-k2.6")
        self.assertEqual(summary.message_count, 2)
        self.assertEqual(summary.system_text, "system rule")
        self.assertEqual(summary.tools_count, 1)
        self.assertEqual(summary.tool_choice, "auto")
        self.assertEqual(summary.stream, "true")
        self.assertEqual(summary.token_limit, "2048")

    def test_extract_turn_summary_preserves_message_extra_fields(self):
        payload = {
            "body": {
                "model": "model-a",
                "messages": [
                    {
                        "role": "assistant",
                        "content": "让我查一下完整的对话记录来确认：",
                        "tool_calls": [
                            {
                                "id": "call-1",
                                "type": "function",
                                "function": {
                                    "name": "lcm_expand_query",
                                    "arguments": "{\"query\":\"canary wharf\"}",
                                },
                            }
                        ],
                    }
                ],
            }
        }

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "turn-001-request.json"
            path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            summary = extract_turn_summary(path)

        message = summary.messages[0]
        self.assertIn("让我查一下完整的对话记录来确认：", message.text)
        self.assertIn("tool_calls", message.text)
        self.assertIn("lcm_expand_query", message.text)


if __name__ == "__main__":
    unittest.main()

