"""Local hints for a foreground conversation. Never resolve links or open accounts."""

import re
from pathlib import Path

from audit import collect, validate, RESERVED
from core import within, project_parent
from deliverables import original, work_paths
from takeover import discover

# A label is only a lead. Never derive a person's identity or a grant from text.
SIGNALS = {
    "飞书": r"飞书|feishu|larksuite|\blark\b|妙[记计]",
    "钉钉": r"钉钉|dingtalk|钉闪记",
    "企业微信": r"企业微信|企微|wecom|wxwork|qywx|work\.weixin\.qq\.com",
    "Teams": r"(?<![a-z0-9])teams(?![a-z0-9])|msteams:",
    "微信": r"(?<!企业)微信|wechat|(?<!work\.)weixin\.qq\.com",
    "其他协作平台": r"slack|腾讯会议|zoom\.us",
    "私聊": r"私聊|单聊|一对一|direct.message|\bp2p\b",
    "群聊": r"群聊|项目群|工作群|群消息|群公告|group.chat",
    "在线文档": r"云文档|在线文档|飞书文档|知识库链接|腾讯文档|石墨文档|/(?:wiki|docx?|sheets?|base|slides|drive)/|docs\.(?:google|qq)\.com|sharepoint\.com",
    "会议记录": r"会议纪要|会议笔记|会议回顾|智能纪要|meeting[ _-]notes|妙[记计]|闪记|录音|转写|逐字稿|会议记录|minutes|transcript|/minutes/|\.vtt\b",
    "邮件": r"邮件|邮箱|outlook|gmail|e-?mail|\.(?:eml|msg|mbox)\b|message-id:",
    "本地文档": r"\.(?:pdf|docx?|xlsx?|pptx?|xlsm|csv|odt|ods|odp)\b",
    "工作区对话": r"对话记录|会话导出|聊天导出|codex|agent.session",
}

TEXT = {".txt", ".md", ".csv", ".eml", ".html", ".vtt", ".srt", ".url"}
LIMIT = 65536


def guide(root, project):
    managed = project is not None
    loose, excluded, errors = discover(root, managed=managed, human=not managed)
    evidence = []
    hits = {}
    truncated = 0

    def add(label, location):
        item = hits.setdefault(label, {"count": 0, "examples": []})
        item["count"] += 1
        if len(item["examples"]) < 3:
            item["examples"].append(location)

    def inspect(text, location):
        for label, pattern in SIGNALS.items():
            if re.search(pattern, text, re.I):
                add(label, location)

    # Generated instructions and template examples must not suggest platforms.
    docs, issues = collect(within(root, "knowledge")) if managed else ({}, [])
    errors.extend(issues)
    for name, path in sorted(docs.items()):
        if path.name in RESERVED or name.startswith("deliverables/"):
            continue
        loc = "knowledge/" + name
        if path.suffix != ".md":
            evidence.append(loc)
            continue
        try:
            data, body = validate(name, path.read_text())
            if name != "project.md" or "尚未录入业务背景" not in body or data.get("sources"):
                evidence.append(loc)
            if not data.get("sources"):
                continue
            inspect(body, loc)
            for src in data["sources"]:
                ref = loc + "#" + str(src["id"])
                kind = src["x-pw-kind"]
                if kind == "session":
                    add(
                        (
                            "本人输入"
                            if src.get("author") == "human:owner"
                            else "工作区对话"
                        ),
                        ref,
                    )
                elif kind == "agent-output":
                    add("Agent 产物", ref)
                inspect(
                    " ".join(
                        str(src.get(k, ""))
                        for k in (
                            "resource",
                            "x-pw-kind",
                            "x-pw-origin",
                            "x-pw-locator",
                        )
                    ),
                    ref,
                )
        except Exception:
            errors.append("knowledge/" + name)

    work = []
    if managed:
        for name in ("README.md", "AGENTS.md"):
            pending = ".workspace/pending-" + name + ".txt"
            if within(root, pending).is_file():
                evidence.append(pending)
        try:
            work.extend(work_paths(root))
        except OSError as exc:
            errors.append(str(Path(exc.filename).relative_to(root)))
    # Older installations used a marker instead of a private input.
    if managed and within(root, "README.md").is_file():
        try:
            intro, marker, _ = within(root, "README.md").read_text().partition(
                "<!-- ai-native-workspace -->"
            )
            if marker:
                evidence.append("README.md")
                inspect(intro, "README.md")
        except (OSError, UnicodeError):
            errors.append("README.md")

    pending_docs = [name for name in evidence if name.startswith(".workspace/")]
    parent = project_parent(root) if managed else None
    for rel in sorted(loose + work + pending_docs):
        text = rel
        if Path(rel).suffix.lower() in TEXT:
            try:
                with original(root, rel, parent=parent).open("rb") as stream:
                    raw = stream.read(LIMIT + 1)
                truncated += int(len(raw) > LIMIT)
                text += "\n" + raw[:LIMIT].decode("utf-8", errors="ignore")
            except (OSError, ValueError):
                errors.append(rel)
        inspect(text, rel)

    # A path points the Agent to an original. It never establishes identity.
    candidates = evidence + loose + work
    if candidates:
        action = "confirm_project"
    elif errors or excluded:
        action = "check_scope"
    else:
        action = "ask_project"
    return {
        "project": project,
        "intake": {
            "action": action,
            "read_first": candidates[:6],
            "confirm_sources": True,
            "ask_if_missing": [
                "要接手哪个项目、哪些工作？有哪些别名或容易混淆的范围？",
                "本轮可以查哪些来源？例如飞书、钉钉、企业微信、Teams、邮箱、本地文件夹。企微和 Teams 优先查项目聊天与会议纪要，私聊另行指定。有哪些时间、目录或聊天范围限制？",
                "有没有必须能答对的问题或要马上继续的事？没有也可以直接开始。",
            ],
        },
        "mode": "local_hints_only",
        "external_queries": 0,
        "hints": hits,
        "inventory": {
            "loose": len(loose),
            "work": len(work),
            "excluded": len(excluded),
            "truncated_text": truncated,
            "unreadable": errors,
        },
        "check_separately": [
            "本人输入和纠正",
            "Agent 产物",
            "私聊",
            "群聊",
            "在线文档和附件",
            "本地文件",
            "会议记录",
            "邮件及回执",
            "其他项目系统",
        ],
        "next": {
            "confirm_project": "先读代表性原件，说明判断依据，向本人确认项目及边界。",
            "check_scope": "先核对未读和排除范围，无法判断项目时主动询问本人。",
            "ask_project": "主动询问项目名称和本次目标，不用目录名或配置编号代答。",
        }[action] + "搭建时接着确认来源，逐渠道查证并追问关键缺口。已答过的跳过。",
    }
