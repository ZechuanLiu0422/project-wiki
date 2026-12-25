"""Observable knowledge signals. These do not establish truth or task success."""

import re
from collections import defaultdict

from changes import live_facts, UNKNOWN, fact_phase
from core import date, require
from lifecycle import explicit_scope, phase


DIMENSIONS = (
    "项目目标", "成功标准", "项目历史", "当前阶段", "人员与关系",
    "关键约束", "决策逻辑", "隐性规则", "术语与别名", "个人策略",
)


def validate_understanding(name, data, cited):
    if "x-pw-understanding" not in data:
        return
    rows = data["x-pw-understanding"]
    require(
        name == "project.md" and data["type"] == "Project" and isinstance(rows, dict),
        "项目认知清单仅用于项目背景",
    )
    sources = {s["id"]: s for s in data.get("sources", [])}
    for key, row in rows.items():
        require(
            key in DIMENSIONS and isinstance(row, dict) and set(row) <= {"state", "refs"},
            "项目认知维度或字段无效",
        )
        state = row.get("state")
        require(
            state in ("已知", "部分已知", "待核实", "未知", "不适用"),
            key + "认知状态无效",
        )
        refs = row.get("refs", [])
        require(
            isinstance(refs, list)
            and all(isinstance(r, str) and r in cited for r in refs)
            and bool(refs) == (state != "未知"),
            key + "须按状态关联正文引证",
        )
        if key == "个人策略" and refs:
            require(data["x-pw-audience"] == "private", "个人策略仅限私人项目背景")
        if state in ("已知", "部分已知", "不适用"):
            evidence = [
                sources[r] for r in refs
                if sources[r]["x-pw-kind"] != "agent-output"
                and sources[r].get("author") != "agent"
            ]
            require(evidence, key + "不能仅凭 Agent 推断认定")
            if key == "个人策略":
                require(
                    any(s.get("author") == "human:owner" for s in evidence),
                    "个人策略须有本人依据",
                )


def understanding(data):
    """Summarize recorded states only. No private text, scoring or interview queue."""
    rows = data.get("x-pw-understanding")
    grouped = defaultdict(list)
    if rows is not None:
        for key in DIMENSIONS:
            grouped[rows[key]["state"] if key in rows else "未知"].append(key)
    return dict(recorded=rows is not None, by_state=dict(grouped))


def timeline_gaps(data, body, stamp):
    """Check each declared history, including retired pages. Dates are never guessed."""
    issues = []
    state = phase(data, stamp)
    topic = data["type"] in ("Topic", "Decision")
    facts = data.get("x-pw-facts", [])
    if not topic and not facts:
        return issues
    if topic and state in ("draft", "stale", "pending"):
        issues.append("需核实页面范围或复核日期")
    if topic and state == "active" and not explicit_scope(data, body):
        issues.append("未标明当前范围")
    current = re.search(r"(?m)^## 当前有效[ \t]*$", body)
    if current:
        section = re.split(r"(?m)^#{1,2}\s", body[current.end() :], maxsplit=1)[0]
        prose = re.sub(r"(?m)^\[\^[^\]]+\]:.*$", "", section)
        if not re.search(r"\[\^[^\]]+\](?!:)", prose) or not re.search(
            r"\w", re.sub(r"\[\^[^\]]+\]", "", prose)
        ):
            issues.append("当前结论缺少正文引证")
    history = re.search(r"(?m)^## 历史沿革[ \t]*$", body)
    note = data.get("x-pw-timeline", {})
    refs = set(re.findall(r"\[\^([^\]]+)\](?!:)", body))
    context = note.get("context", {}) if isinstance(note, dict) else {}
    covered = set()
    if isinstance(context, dict):
        covered.update(
            s for s, why in context.items() if isinstance(why, str) and why.strip()
        )
    if not facts:
        static = isinstance(note, dict) and note.get("kind") == "static"
        if (
            static
            and not history
            and state == "active"
            and not data.get("superseded_by")
        ):
            reason = note.get("reason")
            sid = note.get("source_id")
            if (
                isinstance(reason, str)
                and reason.strip()
                and isinstance(sid, str)
                and sid in refs
            ):
                for other in sorted(refs - covered - {sid}):
                    issues.append(f"来源 {other} 未说明是否适用于固定资料")
                return issues
        if data.get("x-pw-effective-from") and not history:
            if state not in ("historical", "expired") or data.get(
                "x-pw-effective-until"
            ):
                return issues
        return issues + ["逐项登记时效事实，固定资料注明依据和无需分期的原因"]

    # Do not let a single worked example stand in for the other cited versions.
    if topic:
        for change in data.get("x-pw-changes", []):
            covered.update(change["source_ids"])
        covered.update(f["source_id"] for f in facts)
        covered.update(f.get("end_source_id") for f in facts)
        for sid in sorted(refs - covered):
            issues.append(f"来源 {sid} 尚未对应事实或说明用途")

    grouped = defaultdict(list)
    prior = False
    active = False
    for i, fact in enumerate(facts, 1):
        key = fact["key"]
        label = f"{key} 第{i}条"
        start, end = fact.get("effective_from"), fact.get("effective_until")
        if fact.get("state") == "pending":
            issues.append(label + " 适用性待核实")
            continue
        retired = fact.get("state") == "historical" or state in (
            "historical",
            "expired",
        )
        active |= fact_phase(data, fact, stamp) == "active"
        prior |= retired or bool(end and date(end) <= stamp)
        if not start:
            issues.append(label + " 缺少生效依据")
        if retired and not end:
            issues.append(label + " 缺少失效依据")
        if start:
            grouped[key].append((date(start), i, fact))
    if history and not prior:
        issues.append("有历史沿革但未登记历史事实")
    if topic and state == "active" and not active:
        issues.append("当前页面没有现行事实，核对现行版本或标为历史页")
    for key, rows in grouped.items():
        rows.sort()
        for j, (_, i, fact) in enumerate(rows):
            end = fact.get("effective_until")
            nxt = rows[j + 1][0] if j + 1 < len(rows) else None
            label = f"{key} 第{i}条"
            if nxt and (not end or date(end) > nxt):
                issues.append(label + " 与下一版重叠，核对范围与替代时间")
            elif end and (not nxt or date(end) != nxt):
                if not fact.get("end_source_id") and not data.get("superseded_by"):
                    issues.append(label + " 缺少终止依据或衔接版本")
    return issues


def sections(body):
    """Ignore headings in examples. Legacy free text is background only."""
    result = {
        "当前有效": [],
        "待核实": [],
        "下一步": [],
        "适用范围": [],
        "沿革": [],
        "历史沿革": [],
    }
    key = "沿革"
    fence = None
    for line in body.splitlines():
        if fence:
            if re.fullmatch(r" {0,3}" + fence[0] + "{%d,}" % len(fence) + r"\s*", line):
                fence = None
            continue
        marker = re.match(r" {0,3}(`{3,}|~{3,})", line)
        if marker:
            fence = marker[1]
            continue
        if line.startswith("[^") and "]:" in line:
            continue
        if re.match(r"^#{1,2}\s", line):
            heading = line[3:].strip() if line.startswith("## ") else ""
            if heading in ("当前有效", "待核实", "下一步", "适用范围", "历史沿革"):
                key = heading
                continue
            key = "沿革"
        result[key].append(line)
        if key == "历史沿革":
            result["沿革"].append(line)
    return {k: "\n".join(lines).strip() for k, lines in result.items()}


def signals(data, body, stamp):
    """Select checks from the content, never from a domain label."""
    blocks = sections(body)
    facts = data.get("x-pw-facts", [])
    changes = data.get("x-pw-changes", [])
    state = phase(data, stamp)
    dimensions = ["accuracy", "traceability", "applicability"]
    review = []
    active = defaultdict(set)
    pending = bool(blocks["待核实"]) or state in ("draft", "pending")
    for fact, status in live_facts(data, stamp):
        if status == "active" and state == "active":
            active[fact["key"]].add(fact["value"])
            if UNKNOWN.search(fact["value"]):
                pending = True
                review.append("现行值含未核实表述，核对事实状态")
        elif status == "pending":
            pending = True
    if any(len(values) > 1 for values in active.values()):
        pending = True
        review.append("同一事实有多个现行值，核对条件或版本")
    if state == "active" and not active and not blocks["当前有效"]:
        review.append("从正文核实可复用结论")
    if blocks["当前有效"] and not re.search(r"\[\^[^\]]+\](?!:)", blocks["当前有效"]):
        review.append("当前结论缺少正文引证")
    scope = data.get("x-pw-scope", {})
    if not (
        blocks["适用范围"]
        or (
            isinstance(scope, dict)
            and any(v for k, v in scope.items() if k != "project")
        )
        or any(
            f.get("field") == "scope" and fact_phase(data, f, stamp) == "active"
            for f in facts
        )
    ):
        review.append("从正文或原件确认适用条件")
    if any(
        data.get(k)
        for k in ("x-pw-effective-from", "x-pw-effective-until", "stale_after")
    ) or any(f.get("effective_from") or f.get("effective_until") for f in facts):
        dimensions.append("freshness")
        if state != "active":
            review.append("页面非现行，核实适用时间")
    if (
        data.get("superseded_by")
        or state in ("historical", "expired")
        or any(c.get("previous") for c in changes)
        or any(
            f.get("state") == "historical" or f.get("effective_until") for f in facts
        )
        or re.search(r"(?m)^## 历史沿革\s*$", body)
    ):
        dimensions.append("evolution")
    if any(f.get("field") == "impact" for f in facts) or re.search(
        r"\]\([^)\n]+\.md(?:[#?][^)]*)?\)", body
    ):
        dimensions.append("relationships")
    if "freshness" in dimensions or "evolution" in dimensions:
        gaps = timeline_gaps(data, body, stamp)
        review.extend(gaps)
        pending |= any("重叠" in gap for gap in gaps)
    if pending:
        dimensions.append("uncertainty")
        review.append("确认未决项是否影响本次任务")
    return dict(dimensions=dimensions, review=list(dict.fromkeys(review)), state=state)
