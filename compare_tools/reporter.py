from __future__ import annotations

import difflib
from pathlib import Path

from .extractor import extract_turn_summary
from .models import MessageSummary, SessionPair, TurnFiles, TurnSummary


def _truncate(text: str, limit: int) -> str:
    compact = " ".join(text.split())
    if len(compact) <= limit:
        return compact
    return f"{compact[: limit - 3]}..."


def _system_diff_snippets(native: str, lossless: str) -> tuple[list[str], list[str]]:
    native_only: list[str] = []
    lossless_only: list[str] = []
    diff = difflib.ndiff(native.splitlines(), lossless.splitlines())
    for line in diff:
        if line.startswith("- "):
            snippet = _truncate(line[2:], 180)
            if snippet:
                native_only.append(snippet)
        elif line.startswith("+ "):
            snippet = _truncate(line[2:], 180)
            if snippet:
                lossless_only.append(snippet)
        if len(native_only) >= 5 and len(lossless_only) >= 5:
            break
    return native_only[:5], lossless_only[:5]


def _message_diff_snippets(
    native_messages: list[MessageSummary], lossless_messages: list[MessageSummary]
) -> list[str]:
    snippets: list[str] = []
    max_count = max(len(native_messages), len(lossless_messages))
    for index in range(max_count):
        native = native_messages[index] if index < len(native_messages) else None
        lossless = lossless_messages[index] if index < len(lossless_messages) else None
        if native is None and lossless is not None:
            snippets.append(
                f"新增 role={lossless.role}: `{_truncate(lossless.preview, 120)}`"
            )
        elif native is not None and lossless is None:
            snippets.append(
                f"删除 role={native.role}: `{_truncate(native.preview, 120)}`"
            )
        elif native and lossless:
            if native.role != lossless.role or native.text != lossless.text:
                snippets.append(
                    "改写 "
                    f"role {native.role}->{lossless.role}: "
                    f"原生 `{_truncate(native.preview, 100)}` / "
                    f"lossless `{_truncate(lossless.preview, 100)}`"
                )
        if len(snippets) >= 8:
            break
    return snippets


def _summarize_changes(native: TurnSummary, lossless: TurnSummary) -> list[str]:
    findings: list[str] = []
    if lossless.system_length > native.system_length:
        findings.append("lossless-claw 增加了 system 上下文或规则注入。")
    elif lossless.system_length < native.system_length:
        findings.append("lossless-claw 缩短了 system 上下文。")

    delta_messages = lossless.message_count - native.message_count
    if delta_messages > 0:
        findings.append(f"lossless-claw 比原生多注入了 {delta_messages} 条 messages。")
    elif delta_messages < 0:
        findings.append(f"lossless-claw 比原生少发送了 {abs(delta_messages)} 条 messages。")

    if native.tools_count != lossless.tools_count:
        findings.append(
            f"tools 数量从 {native.tools_count} 变为 {lossless.tools_count}。"
        )

    if native.tool_choice != lossless.tool_choice:
        findings.append(
            f"tool_choice 从 {native.tool_choice} 变为 {lossless.tool_choice}。"
        )

    if not findings:
        findings.append("本轮未发现明显结构性差异。")
    return findings


def _load_turns(source_dir: Path) -> dict[str, TurnFiles]:
    turns: dict[str, TurnFiles] = {}
    if not source_dir.exists():
        return turns

    for request_path in sorted(source_dir.glob("turn-*-request.json")):
        turn_id = request_path.stem.removesuffix("-request")
        response_path = request_path.with_name(f"{turn_id}-response.txt")
        turns[turn_id] = TurnFiles(
            turn_id=turn_id,
            request_path=request_path,
            response_path=response_path if response_path.exists() else None,
        )
    return turns


def build_session_pair(compare_root: Path, session_name: str) -> SessionPair:
    native_dir = compare_root / "openclaw-native" / session_name
    lossless_dir = compare_root / "lossless-claw" / session_name
    return SessionPair(
        session_name=session_name,
        native_turns=_load_turns(native_dir),
        lossless_turns=_load_turns(lossless_dir),
    )


def render_session_report(compare_root: Path, session_name: str) -> str:
    pair = build_session_pair(compare_root, session_name)
    turn_ids = sorted(set(pair.native_turns) & set(pair.lossless_turns))
    if not turn_ids:
        raise ValueError(f"No matching turns found for session: {session_name}")

    lines = [f"# {session_name}", ""]
    for turn_id in turn_ids:
        native = extract_turn_summary(pair.native_turns[turn_id].request_path)
        lossless = extract_turn_summary(pair.lossless_turns[turn_id].request_path)
        native_only, lossless_only = _system_diff_snippets(
            native.system_text, lossless.system_text
        )
        message_snippets = _message_diff_snippets(native.messages, lossless.messages)
        findings = _summarize_changes(native, lossless)

        lines.extend(
            [
                f"## {turn_id.replace('-', ' ').title()}",
                "",
                "### 摘要",
                f"- model: {native.model} -> {lossless.model}",
                f"- messages 数量: {native.message_count} -> {lossless.message_count}",
                f"- system 长度: {native.system_length} -> {lossless.system_length}",
                f"- tools 数量: {native.tools_count} -> {lossless.tools_count}",
                f"- tool_choice: {native.tool_choice} -> {lossless.tool_choice}",
                "",
                "### System 差异",
            ]
        )

        if native_only:
            lines.append("- 原生特有片段：")
            lines.extend([f"  - `{snippet}`" for snippet in native_only])
        if lossless_only:
            lines.append("- lossless-claw 新增片段：")
            lines.extend([f"  - `{snippet}`" for snippet in lossless_only])
        if not native_only and not lossless_only:
            lines.append("- 未发现明显 system 差异片段")

        lines.extend(["", "### Messages 差异"])
        if message_snippets:
            lines.extend([f"- {snippet}" for snippet in message_snippets])
        else:
            lines.append("- 未发现明显 message 差异")

        lines.extend(
            [
                "",
                "### 参数差异",
                f"- stream: {native.stream} -> {lossless.stream}",
                f"- token limit: {native.token_limit} -> {lossless.token_limit}",
            ]
        )
        if native.model == lossless.model and native.stream == lossless.stream and native.token_limit == lossless.token_limit:
            lines.append("- 其他参数无明显变化")

        lines.extend(["", "### 结论"])
        lines.extend([f"- {finding}" for finding in findings])
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def write_session_report(compare_root: Path, session_name: str) -> Path:
    report_text = render_session_report(compare_root, session_name)
    report_dir = compare_root / "reports"
    report_dir.mkdir(parents=True, exist_ok=True)
    report_path = report_dir / f"{session_name}.md"
    report_path.write_text(report_text, encoding="utf-8")
    return report_path

