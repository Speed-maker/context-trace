import json
import tempfile
import unittest
from pathlib import Path

from compare_tools.organizer import collect_batch_pairs, organize_batch


class OrganizerTests(unittest.TestCase):
    def test_collect_batch_pairs_and_organize_batch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            batch_dir = root / "payload_batches" / "native-session-001"
            batch_dir.mkdir(parents=True, exist_ok=True)
            compare_root = root / "context-compare"

            for prefix in ("20260425_103926_e4458c7c", "20260425_104039_89e68273"):
                (batch_dir / f"{prefix}_request.json").write_text(
                    json.dumps({"body": {"messages": []}}, ensure_ascii=False),
                    encoding="utf-8",
                )
                (batch_dir / f"{prefix}_response.txt").write_text(
                    "ok", encoding="utf-8"
                )

            pairs = collect_batch_pairs(batch_dir)
            self.assertEqual(len(pairs), 2)

            results = organize_batch(
                compare_root=compare_root,
                source="native",
                session_name="session-001",
                batch_dir=batch_dir,
            )

            self.assertEqual(len(results), 2)
            self.assertTrue(
                (
                    compare_root
                    / "openclaw-native"
                    / "session-001"
                    / "turn-001-request.json"
                ).exists()
            )
            self.assertTrue(
                (
                    compare_root
                    / "openclaw-native"
                    / "session-001"
                    / "turn-002-response.txt"
                ).exists()
            )


if __name__ == "__main__":
    unittest.main()
