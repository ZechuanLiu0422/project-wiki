"""Read-only foreground acceptance. Never author claims or approve the project."""

import vault
from quality import timeline_gaps

from briefing import expectations, topic
from audit import INDEX, audit, target, work_plan
from core import date, now, require, within, meta
from lifecycle import explicit_scope, phase
from changes import cases, questions
from takeover import queue
from upgrade import DOCS, migrate


def inspect(root, c, db, full=False):
    """Recompute from live files. Interrupted onboarding needs no separate state flag."""
    tracked = {}
    from layout import findings
    remaining = {}
    layout = findings(root)
    if layout:
        remaining["layout"] = layout
    errors = []
    attention = {}
    if full:
        report = audit(root, c, db, "full", False, tracked=tracked)
        errors.extend(report["errors"])
        if "work" not in report:
            return dict(
                local_ready=False, takeover_ready=False, errors=errors,
                remaining={"work": "成果核对失败"}
            )
        work = report["work"]
        if report.get("skill_findings"):
            attention["skills"] = report["skill_findings"]
        if report["proposed"]:
            remaining["proposed"] = report["proposed"]
        for name, issues in report["issues"].items():
            for issue in issues:
                if issue.startswith(("期限已到", "已到复核时间")):
                    attention.setdefault(name, []).append(issue)
                else:
                    remaining.setdefault("issues", {}).setdefault(name, []).append(
                        issue
                    )
    else:
        _, work = work_plan(root, c, db, tracked=tracked)

    wanted, _ = vault.candidates(root, tracked)
    for sha in wanted:
        obj = vault.object_path(root, sha)
        if not obj.is_file():
            remaining.setdefault("archive", []).append(sha)
        elif full and vault.signature(obj) != sha:
            errors.append("归档指纹不匹配 " + sha)
    pages = {}
    attachments = set()
    scan = queue(
        root, work, tracked, 12, 0, False, False, pages=pages, attachments=attachments
    )
    errors.extend(scan["errors"])
    for key in ("unread", "blocked"):
        if scan["counts"].get(key):
            remaining[key] = scan["counts"][key]
    for key in ("uncited", "missing", "pages"):
        if scan[key]:
            remaining[key] = scan[key]
    for name in INDEX:
        if not within(root, "knowledge/" + name).is_file():
            remaining.setdefault("missing_index", []).append(name)
    project = pages.get("project.md")
    if (
        not project
        or project[0]["type"] != "Project"
        or not project[0].get("sources")
        or project[0]["status"] != "stable"
        or "尚未录入业务背景" in project[1]
    ):
        remaining["background"] = "按真实说明写入项目目标、范围及来源"
    business = {"to_test": [], "gaps": {}, "unclassified": [], "legacy": []}
    stamp = date(now())
    relocated = meta(db, "relocated", {})
    for name, (data, body) in pages.items():
        for src in data.get("sources", []):
            locator = src.get("x-pw-locator")
            if relocated and isinstance(locator, str) and src.get("x-pw-kind") == "file":
                old = locator.split("｜", 1)[0]
                if old in relocated:
                    remaining.setdefault("layout", {}).setdefault("locators", []).append(
                        dict(page=name, source=src["id"], to=relocated[old])
                    )
            if src.get("x-pw-sha256") and f"[^{src['id']}]" in body:
                try:
                    attachments.discard(target(name, src["resource"]))
                except ValueError:
                    errors.append(name + " 附件路径无效")
        if data.get("x-pw-scope", {}).get("project", c["project"]) != c["project"]:
            errors.append(name + " 项目不符")
        gaps = timeline_gaps(data, body, stamp)
        if gaps:
            remaining.setdefault("timeline", {})[name] = gaps
        if (
            full
            and data["type"] in ("Topic", "Decision")
            and phase(data, stamp) == "active"
            and data.get("x-pw-scope", {}).get("project", c["project"]) == c["project"]
        ):
            selected = cases(data, stamp)
            for change in selected:
                label = name + "#" + change["id"] if change else name
                if not change:
                    business["legacy"].append(name)
                _, missing = expectations(data, body, stamp, change)
                if gaps or missing:
                    business["gaps"][label] = list(missing) + (
                        ["timeline"] if gaps else []
                    )
                else:
                    business["to_test"].append(label)
    cited = {
        src["x-pw-sha256"].lower()
        for data, body in pages.values()
        for src in data.get("sources", [])
        if src.get("x-pw-sha256") and "[^" + src["id"] + "]" in body
    }
    for key, r in meta(db, "receipts", {}).items():
        h = r["sha256"]
        obj = vault.object_path(root, h)
        if not obj.is_file():
            remaining.setdefault("missing_receipts", []).append(key)
        elif full and h not in wanted and vault.signature(obj) != h:
            errors.append("原件指纹不符 " + key)
        if h not in cited:
            remaining.setdefault("uncited_receipts", []).append(key)
    if attachments:
        remaining["attachments"] = sorted(attachments)
    if not all(within(root, n).is_file() for n in DOCS):
        remaining["rules"] = "缺少项目规则或说明"
    else:
        upgrade = migrate(root, c)
        if upgrade["write"] or upgrade["conflicts"]:
            remaining["rules"] = upgrade
    # These are prompts for evidence review, independent of local file health.
    records = project[0].get("x-pw-understanding", {}) if project else {}
    review_first = [
        key for key in ("项目目标", "当前阶段", "成功标准", "人员与关系", "关键约束")
        if records.get(key, {}).get("state") not in ("已知", "不适用")
    ]
    local_ready = full and not remaining and not errors
    coverage = rehearsal = benchmark = None
    if full:
        from intake_review import evaluate, load_state, summary
        from rehearsal import run
        from benchmark import evaluate as grade

        state = load_state(db)
        coverage = summary(evaluate(state, pages))
        benchmark = grade(db, state, pages)
        rehearsal = run(root, c, db, state=state, tracked=tracked, work=work, compact=True)
    return dict(
        mode="full" if full else "changes",
        coverage=coverage,
        rehearsal=rehearsal,
        benchmark=benchmark,
        takeover_ready=(
            local_ready and coverage["passed"] and coverage["scope"]["passed"]
            and rehearsal["passed"] and benchmark["passed"] and not business["gaps"]
        ),
        interview={
            "review_first": review_first,
            "check_source_coverage": True,
            "next": "逐项对照原件与本人答复，追问仍影响搭建的缺口，核对所有获准来源。local_ready 只表示本地检查结果。",
        },
        quality=report["quality"] if full else None,
        understanding=report.get("understanding") if full else None,
        business=business if full else None,
        local_ready=local_ready,
        remaining=remaining,
        errors=errors,
        attention=attention,
        counts=scan["counts"],
        excluded=scan["excluded"],
        topics=sum(data["type"] in ("Topic", "Decision") for data, _ in pages.values()),
        next_batch=[row["path"] for row in scan["batch"]],
    )


def quiz(root, project, name, submission, change_id=None):
    data, body, fingerprint = topic(root, project, name)
    stamp = date(now())
    require(
        phase(data, stamp) == "active" and explicit_scope(data, body),
        "先核实现行主题范围",
    )
    selected = cases(data, stamp)
    if change_id is not None:
        selected = [c for c in selected if c and c["id"] == change_id]
        require(selected, "没有配置该现行变化的专项检查")
    if not selected:
        require(submission is None, "本页没有可核对的专项题目")
        return dict(
            page=name,
            fingerprint=fingerprint,
            questions={},
            skipped="未启用现行专项检查",
        )
    require(
        len(selected) == 1,
        "请用 --change 指定现行变化：" + ", ".join(c["id"] for c in selected if c),
    )
    change = selected[0]
    prompts = questions(data, change)
    result = dict(page=name, fingerprint=fingerprint, questions=prompts)
    if change:
        result.update(change_id=change["id"], kind=change.get("kind"))
    if submission is None:
        return result
    require(
        isinstance(submission, dict) and submission.get("fingerprint") == fingerprint,
        "题目版本不符，请重新读取",
    )
    require(
        submission.get("change_id") == result.get("change_id"), "作答与变化编号不符"
    )
    answers = submission.get("answers")
    require(
        isinstance(answers, dict) and set(answers) <= set(prompts),
        "答案格式或题号无效",
    )
    if "source" in answers:
        source = answers["source"]
        require(
            isinstance(source, dict)
            and set(source) == {"source_ids"}
            and isinstance(source["source_ids"], list)
            and all(isinstance(i, str) for i in source["source_ids"]),
            "来源答案须提供 source_ids 列表",
        )
        answers = dict(answers, source={"source_ids": sorted(source["source_ids"])})
    expected, gaps = expectations(data, body, stamp, change)
    checks = {}
    for key in prompts:
        if key in gaps:
            checks[key] = gaps[key]
        elif key not in answers:
            checks[key] = "未作答"
        elif answers[key] != expected[key]:
            checks[key] = "答案或来源不符"
        else:
            checks[key] = (
                "不适用依据匹配" if "not_applicable" in expected[key] else "匹配"
            )
    issues = timeline_gaps(data, body, stamp)
    return dict(
        result,
        checks=checks,
        timeline=issues,
        matched=not issues and not gaps and answers == expected,
    )
