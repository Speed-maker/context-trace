from __future__ import annotations

import difflib
from pathlib import Path

from .extractor import extract_turn_summary
from .models import MessageDiff, MessageSummary, SessionPair, TurnFiles, TurnSummary


def _truncate(text: str, limit: int) -> str:
    compact = " ".join(text.split())
    if len(compact) <= limit:
        return compact
    return f"{compact[: limit - 3]}..."


def _system_diff_snippets(
    native: str, lossless: str, *, limit: int
) -> tuple[list[str], list[str]]:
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
        if len(native_only) >= limit and len(lossless_only) >= limit:
            break
    return native_only[:limit], lossless_only[:limit]


def _message_signature(message: MessageSummary) -> str:
    prefix = _truncate(message.text, 80)
    length_bucket = message.length // 20
    return f"{message.role}|{length_bucket}|{prefix}"


def align_messages(
    native_messages: list[MessageSummary], lossless_messages: list[MessageSummary]
) -> list[MessageDiff]:
    matcher = difflib.SequenceMatcher(
        a=[_message_signature(message) for message in native_messages],
        b=[_message_signature(message) for message in lossless_messages],
        autojunk=False,
    )
    aligned: list[MessageDiff] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        if tag == "delete":
            for native in native_messages[i1:i2]:
                aligned.append(MessageDiff(kind="delete", native=native))
        elif tag == "insert":
            for lossless in lossless_messages[j1:j2]:
                aligned.append(MessageDiff(kind="insert", lossless=lossless))
        elif tag == "replace":
            aligned.extend(
                _align_replace_messages_by_role(
                    native_messages[i1:i2], lossless_messages[j1:j2]
                )
            )
    return aligned


def _align_replace_messages_by_role(
    native_messages: list[MessageSummary], lossless_messages: list[MessageSummary]
) -> list[MessageDiff]:
    matcher = difflib.SequenceMatcher(
        a=[message.role for message in native_messages],
        b=[message.role for message in lossless_messages],
        autojunk=False,
    )
    aligned: list[MessageDiff] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for native, lossless in zip(
                native_messages[i1:i2], lossless_messages[j1:j2]
            ):
                aligned.append(MessageDiff(kind="replace", native=native, lossless=lossless))
        elif tag == "delete":
            for native in native_messages[i1:i2]:
                aligned.append(MessageDiff(kind="delete", native=native))
        elif tag == "insert":
            for lossless in lossless_messages[j1:j2]:
                aligned.append(MessageDiff(kind="insert", lossless=lossless))
        elif tag == "replace":
            for native in native_messages[i1:i2]:
                aligned.append(MessageDiff(kind="delete", native=native))
            for lossless in lossless_messages[j1:j2]:
                aligned.append(MessageDiff(kind="insert", lossless=lossless))
    return aligned


def _group_message_diffs(
    native_messages: list[MessageSummary], lossless_messages: list[MessageSummary]
) -> dict[str, list[MessageDiff]]:
    diffs = align_messages(native_messages, lossless_messages)
    grouped = {"insert": [], "delete": [], "replace": []}
    for diff in diffs:
        if diff.kind in grouped:
            grouped[diff.kind].append(diff)
    return grouped


def diff_text_snippets(
    native_text: str, lossless_text: str, *, limit: int
) -> tuple[list[str], list[str]]:
    native_only: list[str] = []
    lossless_only: list[str] = []
    diff = difflib.ndiff(native_text.splitlines(), lossless_text.splitlines())
    for line in diff:
        if line.startswith("- "):
            snippet = _truncate(line[2:], 120)
            if snippet:
                native_only.append(snippet)
        elif line.startswith("+ "):
            snippet = _truncate(line[2:], 120)
            if snippet:
                lossless_only.append(snippet)
        if len(native_only) >= limit and len(lossless_only) >= limit:
            break
    return native_only[:limit], lossless_only[:limit]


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
        findings.append(f"tools 数量从 {native.tools_count} 变为 {lossless.tools_count}。")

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


def render_session_report(
    compare_root: Path, session_name: str, *, verbose: bool = False
) -> str:
    pair = build_session_pair(compare_root, session_name)
    turn_ids = sorted(set(pair.native_turns) & set(pair.lossless_turns))
    if not turn_ids:
        raise ValueError(f"No matching turns found for session: {session_name}")

    system_limit = 8 if verbose else 5
    message_limit = 10 if verbose else 5
    replace_snippet_limit = 2 if verbose else 1

    lines = [f"# {session_name}", ""]
    for turn_id in turn_ids:
        native = extract_turn_summary(pair.native_turns[turn_id].request_path)
        lossless = extract_turn_summary(pair.lossless_turns[turn_id].request_path)
        native_only, lossless_only = _system_diff_snippets(
            native.system_text, lossless.system_text, limit=system_limit
        )
        message_diffs = _group_message_diffs(native.messages, lossless.messages)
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

        inserts = message_diffs["insert"]
        deletes = message_diffs["delete"]
        replaces = message_diffs["replace"]

        lines.extend(
            [
                "",
                "### Messages 差异概览",
                f"- 新增消息：{len(inserts)} 条",
                f"- 删除消息：{len(deletes)} 条",
                f"- 改写消息：{len(replaces)} 条",
                "",
                "### Messages 差异",
            ]
        )
        if not inserts and not deletes and not replaces:
            lines.append("- 未发现明显 message 差异")
        else:
            if inserts:
                lines.append("#### 新增消息")
                for diff in inserts[:message_limit]:
                    assert diff.lossless is not None
                    lines.append(
                        f"- role={diff.lossless.role}: `{_truncate(diff.lossless.preview, 120)}`"
                    )
                if len(inserts) > message_limit:
                    lines.append(f"- 其余 {len(inserts) - message_limit} 条未展开")

            if deletes:
                lines.append("#### 删除消息")
                for diff in deletes[:message_limit]:
                    assert diff.native is not None
                    lines.append(
                        f"- role={diff.native.role}: `{_truncate(diff.native.preview, 120)}`"
                    )
                if len(deletes) > message_limit:
                    lines.append(f"- 其余 {len(deletes) - message_limit} 条未展开")

            if replaces:
                lines.append("#### 改写消息")
                for diff in replaces[:message_limit]:
                    assert diff.native is not None and diff.lossless is not None
                    native_fragments, lossless_fragments = diff_text_snippets(
                        diff.native.text,
                        diff.lossless.text,
                        limit=replace_snippet_limit,
                    )
                    lines.append(f"- role={diff.native.role}->{diff.lossless.role}")
                    if native_fragments:
                        for fragment in native_fragments:
                            lines.append(f"  - 原生特有: `{fragment}`")
                    else:
                        lines.append(
                            f"  - 原生摘要: `{_truncate(diff.native.preview, 100)}`"
                        )
                    if lossless_fragments:
                        for fragment in lossless_fragments:
                            lines.append(f"  - lossless 新增: `{fragment}`")
                    else:
                        lines.append(
                            f"  - lossless 摘要: `{_truncate(diff.lossless.preview, 100)}`"
                        )
                if len(replaces) > message_limit:
                    lines.append(f"- 其余 {len(replaces) - message_limit} 条未展开")

        lines.extend(
            [
                "",
                "### 参数差异",
                f"- stream: {native.stream} -> {lossless.stream}",
                f"- token limit: {native.token_limit} -> {lossless.token_limit}",
            ]
        )
        if (
            native.model == lossless.model
            and native.stream == lossless.stream
            and native.token_limit == lossless.token_limit
        ):
            lines.append("- 其他参数无明显变化")

        lines.extend(["", "### 结论"])
        lines.extend([f"- {finding}" for finding in findings])
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def write_session_report(
    compare_root: Path, session_name: str, *, verbose: bool = False
) -> Path:
    report_text = render_session_report(compare_root, session_name, verbose=verbose)
    report_dir = compare_root / "reports"
    report_dir.mkdir(parents=True, exist_ok=True)
    suffix = ".verbose" if verbose else ""
    report_path = report_dir / f"{session_name}{suffix}.md"
    report_path.write_text(report_text, encoding="utf-8")
    return report_path
