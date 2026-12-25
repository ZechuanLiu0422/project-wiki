"""Bounded topic views and source-backed handoff questions. No stored answer copies."""

import re
from datetime import timedelta
from pathlib import Path
from copy import copy

import project_skills
import review
import commitments
import insights
import factcheck
import preferences
import source_index
import discovery
from core import urgency, zone, date, digest, js, now, require, within
from lifecycle import explicit_scope, phase
from changes import live_facts, UNKNOWN, active_changes, fact_phase, linked, questions
from audit import RESERVED, target, validate, work_plan
from takeover import pending_files
from quality import sections


def excerpt(value, limit=100):
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[:limit] + "…"


def project_context(body):
    """Only excerpt cited lines under the project goal/stage headings."""
    lines = []
    selected = False
    for line in body.splitlines():
        if re.match(r"^#{1,6}\s", line):
            selected = line.lstrip("# ").strip() in (
                "目标与阶段",
                "项目目标",
                "当前阶段",
                "目标",
                "阶段",
            )
        elif selected and re.search(r"\[\^[^\]]+\](?!:)", line):
            lines.append(line.strip())
    return excerpt(" ".join(lines), 240) or None


def opening(root, c, db, view, questions, tracked=None, work_status=None, pages=None):
    """One bounded private snapshot. No external reads or delivery receipts."""
    stamp = date(now())
    snapshot = insights.Snapshot(stamp)
    context = None
    overrides = set()
    promises = commitments.Review()
    recent, risk, active_tasks = [], [], set()

    def collect_page(name, data, body):
        nonlocal context
        if pages is not None:
            pages[name] = (data, body)
        if phase(data, stamp) != "active":
            return
        promises.collect(name, data, body)
        snapshot.observe(name, data, body)
        if data["type"] == "Preference":
            overrides.add(data.get("x-pw-pattern", data["title"]).strip().casefold())
        if name == "project.md":
            context = project_context(body)
        if data["type"] == "Task":
            active_tasks.add(name)
        if data["type"] not in ("Topic", "Decision"):
            return
        pending = sections(body)["待核实"]
        if pending:
            risk.append(dict(page=name, reason=excerpt(pending)))
        for fact in data.get("x-pw-facts", []):
            if fact.get("field", "current") != "current":
                continue
            start = fact.get("effective_from")
            if not start or fact_phase(data, fact, stamp) != "active":
                continue
            if stamp - timedelta(days=7) <= date(start) <= stamp:
                recent.append(
                    dict(
                        page=name,
                        effective_from=start,
                        key=excerpt(fact["key"]),
                        value=excerpt(fact["value"]),
                        source_id=fact["source_id"],
                    )
                )

    tasks, gaps, candidates, errors, _, knowledge = review.analyze(
        root, c, project_skills.known(view), stamp=stamp, on_page=collect_page
    )
    try:
        if tracked is None:
            tracked = {}
            _, work_status = work_plan(root, c, db, tracked=tracked)
        if "error" in work_status:
            raise ValueError(work_status["error"])
        files = pending_files(root, tracked)
        files["missing"] = len(work_status["missing"])
        errors.extend(files["errors"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        files = {"error": str(exc)[:180]}
        errors.append("资料扫描未完成")
    recent.sort(key=lambda row: date(row["effective_from"]), reverse=True)
    alerts, work, waiting, decisions = [], [], [], []
    for task in tasks:
        if task["page"] not in active_tasks:
            gaps.append(dict(page=task["page"], reason="待核实任务状态"))
            continue
        item = dict(
            page=task["page"],
            title=excerpt(task["title"]),
            state=task["state"],
            owner=excerpt(task["owner"]),
            due=task["due"],
            next=excerpt(task["next"]),
        )
        (waiting if task["state"] == "awaiting_other" else work).append(item)
        if task["urgency"] in ("已到期", "今日到期", "48小时内"):
            alerts.append(
                dict(
                    page=item["page"],
                    title=item["title"],
                    due=item["due"],
                    state=item["state"],
                    reason=task["urgency"],
                )
            )
    for alert in alerts:
        if alert["page"] in snapshot.responses and alert["reason"] == "已到期":
            alert.update(
                reason="已过原期限，有后续回复待核销",
                later_response=snapshot.responses[alert["page"]],
            )
    urgent_questions = []
    checked = {q["identity"] for q in questions if promises.current(q)}
    unqueued = [
        row for row in promises.proposals(db, gaps) if row["identity"] not in checked
    ]
    if unqueued:
        gaps.append(dict(reason=f"{len(unqueued)} 条承诺待复核入队"))
    # Keep all distinct diagnostics even when only three examples fit in gaps.
    reasons = {g["reason"] for g in gaps if "reason" in g}
    for q in questions:
        if q["state"] == "executing":
            continue
        if q["identity"].startswith("commitment/") and not promises.current(q):
            reasons.add("承诺已变更或缺依据，核对后再提醒")
            gaps.append(dict(reason=q["id"] + " 承诺已变更或缺依据，核对后再提醒"))
            continue
        item = dict(
            id=q["id"],
            summary=excerpt(q["summary"]),
            due=q["due"],
            priority=q["priority"],
        )
        decisions.append(item)
        soon = urgency(q["due"], stamp) in ("已到期", "今日到期", "48小时内")
        if not q["delivered"] and (soon or q["priority"] == "urgent"):
            urgent_questions.append(item)

    def top(rows):
        return dict(total=len(rows), items=rows[:3])

    gaps = risk + [
        {k: excerpt(g[k]) for k in ("page", "reason", "item", "key") if k in g}
        for g in gaps
    ]
    return dict(
        project=c["project"],
        as_of=stamp.astimezone(zone()).isoformat(),
        timezone=zone().key,
        local_only=True,
        files=files,
        overdue=top([x for x in alerts if x["reason"] == "已到期"]),
        goal_and_stage=context or excerpt(" ".join(snapshot.context[:2]), 240) or None,
        priorities=top(
            snapshot.priorities([t for t in tasks if t["page"] in active_tasks])
        ),
        review_needed=dict(
            candidates=len(candidates),
            unqueued_commitments=len(unqueued),
            commitment_questions=sum(
                q["identity"] in checked and q["state"] != "executing" for q in questions
            ),
            gap_reasons=sorted(reasons),
            unverified_milestones=sum(not m["verified"] for m in snapshot.nodes),
            followup_leads=len(snapshot.leads),
            contact_gaps=len(snapshot.contacts),
            contact_table_rows=snapshot.table_contacts,
            dimensions_with_evidence=sorted(snapshot.hints),
        ),
        work=top(work),
        waiting=top(waiting),
        decisions=top(decisions),
        alerts=top(urgent_questions + alerts),
        changes_7d=top(recent),
        gaps=top(gaps),
        understanding=knowledge,
        errors=errors[:3],
        error_count=len(errors),
        preferences=(
            preferences.resolve(root, db, overrides)
            if not errors
            else dict(error="请先核实项目偏好")
        ),
        discovery=discovery.summary(db),
        freshness=dict(
            source_index.progress_summary(root, db),
            last_cited_by_kind=snapshot.dates,
            identified_streams=len(snapshot.streams),
            ungrouped_citations=snapshot.ungrouped,
        ),
    )


def topic(root, project, name, allow_task=False):
    path = Path(name)
    require(
        path.suffix == ".md"
        and path.name not in RESERVED
        and not any(part.startswith(".") for part in path.parts),
        "请指定 knowledge 下的主题、决定或参考页",
    )
    p = within(within(root, "knowledge"), name)
    require(p.is_file(), "找不到知识页")
    raw = p.read_bytes()
    data, body = validate(name, raw.decode("utf-8"))
    require(
        data["type"] in ("Topic", "Decision", "Reference") or (allow_task and data["type"] == "Task"),
        "请指定业务知识页"
    )
    require(data.get("x-pw-scope", {}).get("project", project) == project, "项目不符")
    return data, body, digest(raw)


def read(root, project, args, *, linked=False):
    data, body, fingerprint = topic(root, project, args.page, allow_task=not linked)
    stamp = date(now())
    state = phase(data, stamp)
    start, size = args.offset, args.limit
    require(start >= 0 and 100 <= size <= 4000, "offset 须非负，limit 范围 100–4000")
    result = dict(
        page=args.page,
        title=data["title"],
        scope=data.get("x-pw-scope", {}),
        fingerprint=fingerprint,
        state=state,
        superseded_by=data.get("superseded_by"),
    )
    if args.source is not None:
        source = next((s for s in data["sources"] if s["id"] == args.source), None)
        require(source and f"[^{args.source}]:" in body, "未找到正文引证的来源")
        note = next(
            line for line in body.splitlines() if line.startswith(f"[^{args.source}]:")
        )
        parts = {"来源": js(source), "脚注": note}
        result["layer"] = "evidence"
    elif data["type"] == "Task":
        result.update(layer="task", task_state=data["x-pw-state"], topics={},
                      needs_review=state != "active")
        parts = {"任务记录": body} if args.history else {
            "任务摘要（待查证）": str(data["description"]),
            "责任人": str(data["x-pw-owner"]), "下一步": str(data.get("x-pw-next") or ""),
            "期限": str(data.get("x-pw-due") or ""), "完成条件": str(data["x-pw-done-when"])}
        if state != "active" and not args.history:
            parts = {}
        else:
            links = re.findall(r"^\[(业务主题|核对明细)\]\(([^)\n]+)\)[ \t]*$",
                               "\n".join(sections(body).values()), re.M)
            for label, url in links:
                name = target(args.page, url)
                if label == "核对明细" and not (name or "").startswith("topics/"):
                    continue
                require(name and name.startswith("topics/"), "业务主题须指向项目内主题")
                if name not in result["topics"]:
                    child = copy(args)
                    child.page = name
                    view = read(root, project, child, linked=True)
                    result["topics"][name] = view
                    result["needs_review"] |= view.get("needs_review", False)
        if len(result["topics"]) != 1:
            result["needs_review"] = True
            result["scope_note"] = ("关联多个主题，请按事项分别核对" if result["topics"]
                                    else "缺少可用主题，查任务原文及原件")
    else:
        blocks = sections(body)
        facts = data.get("x-pw-facts", [])
        if args.history:
            result["layer"] = "history"
            parts = {
                "版本": "\n".join(js(f) for f in facts),
                "沿革与背景": blocks["沿革"],
            }
            if data.get("x-pw-changes"):
                parts["变化记录"] = "\n".join(js(c) for c in data["x-pw-changes"])
        else:
            result["layer"] = "current"
            if state != "active" or not explicit_scope(data, body):
                return dict(result, needs_review=True, parts={}, next_offset=None)
            active, pending, seen = [], [], set()
            for f, status in live_facts(data, stamp):
                dest = active if status == "active" else pending
                if f["key"] in seen or UNKNOWN.search(f["value"]):
                    result["needs_review"] = True
                seen.add(f["key"])
                prefix = f"[{f['change_id']} / {f['field']}] " if "change_id" in f else ""
                dest.append(prefix + f"{f['key']}：{f['value']} [^{f['source_id']}]")
            parts = {
                "当前有效": blocks["当前有效"],
                "适用范围": blocks["适用范围"],
                "现行事实": "\n".join(active),
                "待核实": "\n".join([blocks["待核实"], *pending]).strip(),
                "下一步": blocks["下一步"],
            }
            changes = active_changes(data, stamp)
            if changes:
                parts["变化来源"] = "\n".join(js(c) for c in changes)
            result["needs_review"] = result.get("needs_review", False) or bool(parts["待核实"]) or not (
                active or blocks["当前有效"]
            )
    result["parts"] = {
        k: v[start : start + size] for k, v in parts.items() if len(v) > start
    }
    result["next_offset"] = (
        start + size if any(len(v) > start + size for v in parts.values()) else None
    )
    if any(t.get("next_offset") for t in result.get("topics", {}).values()):
        result["next_offset"] = start + size
    return result


def expectations(data, body, stamp, change=None):
    """Bind each question to a unique effective fact in the page's own scope."""
    mapping = data.get("x-pw-acceptance", {})
    if change:
        mapping = {q: q for q in linked(data, change)}
    grouped = {}
    for fact, _ in live_facts(data, stamp):
        if not change or fact.get("change_id") == change["id"]:
            grouped.setdefault(fact["field"] if change else fact["key"], []).append(fact)
    sources = {s["id"]: s for s in data["sources"]}
    answers, gaps = {}, {}
    for question in questions(data, change):
        if question == "source":
            answers[question] = {"source_ids": sorted(change["source_ids"])}
            continue
        key = mapping.get(question)
        if question not in mapping:
            gaps[question] = "缺少问题对应的事实键"
            continue
        if isinstance(key, dict):
            reason = key["not_applicable"].strip()
            citation = f"[^{key['source_id']}]"
            if re.search(r"待核实|待确认|未知", reason) or not any(
                reason in line
                and citation in line
                and not line.lstrip().startswith("[^")
                for line in body.splitlines()
            ):
                gaps[question] = "不适用的理由与引证须在正文同一行"
            else:
                answers[question] = key
            continue
        rows = grouped.get(key, [])
        if (
            len(rows) != 1
            or not rows[0].get("effective_from")
            or rows[0].get("state") == "pending"
        ):
            gaps[question] = "没有唯一、已生效且有日期依据的事实"
            continue
        fact = rows[0]
        if UNKNOWN.search(fact["value"]):
            gaps[question] = "答案尚未核实"
            continue
        if (
            question == "approver"
            and change
            and change.get("stage") == "approved"
            and fact.get("basis") != "approval"
        ):
            gaps[question] = "有审批权限不代表已经批准"
            continue
        if (
            question == "sent"
            and sources[fact["source_id"]].get("x-pw-event") != "sent"
        ):
            gaps[question] = "缺少实际发送凭证"
            continue
        answers[question] = {k: fact[k] for k in ("value", "source_id")}
    return answers, gaps


def handoff(root, project, submission):
    """Check citations and unsupported assertions, without persisting results."""

    def text(value):
        return isinstance(value, str) and bool(value.strip())

    require(
        isinstance(submission, dict)
        and text(submission.get("task"))
        and text(submission.get("result")),
        "请提供真实任务及实际产出",
    )
    unknown = submission.get("uncertainties")
    require(
        isinstance(unknown, list) and all(map(text, unknown)),
        "请列出影响任务的未决项，无则传空列表",
    )
    evidence = submission.get("evidence")
    require(isinstance(evidence, list) and evidence, "至少提供一条可追溯的任务依据")
    pages = {}
    stamp = date(now())
    checked_claims = {"history": [], "current": []}
    for i, row in enumerate(evidence, 1):
        require(
            isinstance(row, dict)
            and all(
                text(row.get(k)) for k in ("claim", "page", "source_id", "fingerprint")
            ),
            f"第 {i} 条缺少结论、页面、来源或指纹",
        )
        name, sid, use = row["page"], row["source_id"], row.get("use")
        require(
            use in ("current", "history", "uncertain"), "请区分现行、历史或待核实依据"
        )
        if name not in pages:
            pages[name] = topic(root, project, name)
        data, body, fp = pages[name]
        require(fp == row["fingerprint"], "页面版本已变化，请重新读取 " + name)
        require(
            any(s["id"] == sid for s in data["sources"]) and f"[^{sid}]:" in body,
            "未找到正文引用的来源 " + sid,
        )
        state = phase(data, stamp)
        facts = data.get("x-pw-facts", [])
        key = row.get("key")
        if use == "uncertain":
            require(unknown, "请说明未决项对任务的影响")
            require(
                key is None
                or any(f["key"] == key and f["source_id"] == sid for f in facts),
                "未决项与引用的事实不符",
            )
            continue
        if key is not None:
            require(text(key), "事实键不能为空")
            candidates = [f for f in facts if f["key"] == key]
            if use == "current":
                candidates = [f for f, _ in live_facts(data, stamp) if f["key"] == key]
                require(
                    len(candidates) == 1
                    and candidates[0]["source_id"] == sid
                    and fact_phase(data, candidates[0], stamp) == "active"
                    and not UNKNOWN.search(candidates[0]["value"]),
                    "现行事实冲突、未核实或来源不符",
                )
            else:
                require(
                    any(
                        f["source_id"] == sid
                        and (
                            state in ("historical", "expired")
                            or fact_phase(data, f, stamp) in ("historical", "expired")
                        )
                        for f in candidates
                    ),
                    "未找到对应历史事实",
                )
        else:
            require(
                not any(f["source_id"] == sid for f in facts),
                "引用结构化事实须指定 key",
            )
            blocks = sections(body)
            section = blocks["当前有效"]
            if use == "history":
                if state in ("historical", "expired"):
                    section = blocks["沿革"] + "\n" + blocks["当前有效"]
                else:
                    section = blocks["历史沿革"]
            require(f"[^{sid}]" in section, "引证不在对应的正文范围内")
        if key is not None:
            basis = "\n".join(
                f["value"]
                for f in candidates
                if f["source_id"] == sid
                and (
                    use == "current"
                    or state in ("historical", "expired")
                    or fact_phase(data, f, stamp) in ("historical", "expired")
                )
            )
        else:
            basis = "\n".join(
                line
                for line in section.splitlines()
                if f"[^{sid}]" in line and not line.startswith("[^")
            )
        errors = factcheck.unsupported(row["claim"], basis)
        require(not errors, f"第 {i} 条 " + "、".join(errors))
        checked_claims[use].append((key, row["claim"], basis))
        if use == "current":
            require(
                state == "active" and explicit_scope(data, body),
                "页面缺少有效的现行范围",
            )
    factcheck.check_result(submission["result"], checked_claims)
    return dict(
        evidence_checked=len(evidence),
        fact_checks=sum(map(len, checked_claims.values())),
        pages_checked=len(pages),
        uncertainties=len(unknown),
        requires_semantic_review=True,
    )
