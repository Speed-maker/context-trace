from __future__ import annotations

import shutil
from pathlib import Path


SOURCE_DIR_MAP = {
    "native": "openclaw-native",
    "openclaw-native": "openclaw-native",
    "lossless": "lossless-claw",
    "lossless-claw": "lossless-claw",
}


def normalize_source(source: str) -> str:
    key = source.strip().lower()
    if key not in SOURCE_DIR_MAP:
        raise ValueError(f"Unsupported source: {source}")
    return SOURCE_DIR_MAP[key]


def ensure_compare_layout(root: Path) -> None:
    for relative in (
        "openclaw-native",
        "lossless-claw",
        "reports",
    ):
        (root / relative).mkdir(parents=True, exist_ok=True)


def organize_turn(
    compare_root: Path,
    source: str,
    session_name: str,
    turn_number: int,
    request_path: Path,
    response_path: Path | None,
) -> tuple[Path, Path | None]:
    ensure_compare_layout(compare_root)
    source_dir = normalize_source(source)
    session_dir = compare_root / source_dir / session_name
    session_dir.mkdir(parents=True, exist_ok=True)

    turn_prefix = f"turn-{turn_number:03d}"
    request_target = session_dir / f"{turn_prefix}-request.json"
    shutil.copy2(request_path, request_target)

    response_target = None
    if response_path is not None:
        response_target = session_dir / f"{turn_prefix}-response.txt"
        shutil.copy2(response_path, response_target)

    return request_target, response_target


def collect_batch_pairs(batch_dir: Path) -> list[tuple[Path, Path | None]]:
    request_paths = sorted(batch_dir.glob("*_request.json"))
    pairs: list[tuple[Path, Path | None]] = []
    for request_path in request_paths:
        response_path = request_path.with_name(
            request_path.name.replace("_request.json", "_response.txt")
        )
        pairs.append((request_path, response_path if response_path.exists() else None))
    return pairs


def organize_batch(
    compare_root: Path,
    source: str,
    session_name: str,
    batch_dir: Path,
    *,
    overwrite: bool = False,
) -> list[tuple[int, Path, Path | None]]:
    ensure_compare_layout(compare_root)
    source_dir = normalize_source(source)
    session_dir = compare_root / source_dir / session_name
    session_dir.mkdir(parents=True, exist_ok=True)

    batch_pairs = collect_batch_pairs(batch_dir)
    results: list[tuple[int, Path, Path | None]] = []
    for index, (request_path, response_path) in enumerate(batch_pairs, start=1):
        turn_prefix = f"turn-{index:03d}"
        request_target = session_dir / f"{turn_prefix}-request.json"
        response_target = session_dir / f"{turn_prefix}-response.txt"

        if not overwrite and request_target.exists():
            raise FileExistsError(
                f"Target already exists: {request_target}. Use --overwrite to replace."
            )

        shutil.copy2(request_path, request_target)

        copied_response: Path | None = None
        if response_path is not None:
            shutil.copy2(response_path, response_target)
            copied_response = response_target

        results.append((index, request_target, copied_response))

    return results
