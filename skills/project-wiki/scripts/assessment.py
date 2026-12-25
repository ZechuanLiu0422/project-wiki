"""Check a private project readback against the current local evidence snapshot."""

from core import date, digest, js, now, require, within
from quality import DIMENSIONS
from lifecycle import phase
from review import analyze
from commitments import Review
import directory
import insights
import factcheck

PROMPTS = (
    "本轮要达成什么结果？",
    "如何判断成功？",
    "过去试过什么，为什么改变？",
    "现在在哪一步，下一里程碑是什么？",
    "谁执行、谁决定，有何依据？",
    "哪些限制会改变本轮行动？",
    "为什么采用当前方案？",
    "哪些例外需要先核实？",
    "同一术语在本轮指什么？",
    "哪些个人取舍不能当作对外承诺？",
)


def assess(root, c, db, submission=None):
    stamp = date(now())
    records = {}
    snapshot = insights.Snapshot(stamp)
    roles = []
    active_tasks = set()
    promises = Review()

    def collect(name, d, body):
        promises.collect(name, d, body)
        snapshot.observe(name, d, body)
        if phase(d, stamp) != "active":
            return
        if name == "project.md":
            records.update(d.get("x-pw-understanding", {}))
        if d["type"] == "Task":
            active_tasks.add(name)
        if d["type"] == "Person":
            roles.extend(
                dict(
                    page=name,
                    scope=r["scope"],
                    role=r["role"],
                    source_id=r["source_id"],
                )
                for r in directory.roles(d, stamp)
            )

    tasks, gaps, _, errors, _, _ = analyze(root, c, set(), stamp=stamp, on_page=collect)
    candidates = promises.proposals(db, gaps)
    checklist = {
        k: dict(prompt=p, state=records.get(k, {}).get("state", "未知"))
        for k, p in zip(DIMENSIONS, PROMPTS)
    }
    for k, items in snapshot.hints.items():
        if checklist[k]["state"] == "未知":
            checklist[k].update(state="待核实", extracted=True, evidence=items)
    actions = sorted(t["page"] for t in tasks if t["page"] in active_tasks)
    leads = sorted(row["identity"] + "@" + row["revision"] for row in candidates)
    fingerprint = digest(within(root, "knowledge/project.md").read_bytes())
    revision = digest(
        js(
            [fingerprint, checklist, tasks, roles, leads, gaps, dict(snapshot.evidence)]
        ).encode()
    )
    if submission is None:
        return dict(
            revision=revision,
            dimensions=checklist,
            roles=roles,
            open_tasks=actions,
            candidate_reviews=leads,
            gaps=gaps,
            errors=errors,
            requires_semantic_review=True,
        )
    require(
        not errors
        and isinstance(submission, dict)
        and submission.get("revision") == revision,
        "资料不完整或已变化，请重新核对",
    )
    answers = submission.get("answers")
    require(
        isinstance(answers, dict) and set(answers) == set(DIMENSIONS),
        "请逐项作答，未知或不适用也说明",
    )
    issues = {}
    for key, expected in checklist.items():
        row = answers[key]
        state = expected["state"]
        required = records.get(key, {}).get("refs", [])
        if expected.get("extracted"):
            required = sorted(
                set(
                    item["page"] + "#" + sid
                    for item in expected["evidence"]
                    for sid in (item["refs"] or [item["field"]])
                )
            )
        if not isinstance(row, dict) or row.get("state") != state:
            issues[key] = "认知状态与记录不符"
        elif not isinstance(row.get("answer"), str) or not row["answer"].strip():
            issues[key] = "缺少结论或缺口说明"
        elif not isinstance(row.get("refs", []), list) or sorted(
            row.get("refs", [])
        ) != sorted(required):
            issues[key] = "遗漏或错引项目背景依据"
        elif state in ("未知", "待核实", "部分已知") and not (
            isinstance(row.get("impact"), str) and row["impact"].strip()
        ):
            issues[key] = "说明未知项影响或查证动作"
        if key not in issues:
            if expected.get("extracted"):
                basis = "\n".join(item["excerpt"] for item in expected["evidence"])
            else:
                basis = "\n".join(
                    line
                    for sid in required
                    for line in snapshot.evidence["project.md#" + sid]
                )
            conflicts = factcheck.unsupported(row["answer"], basis)
            if conflicts:
                issues[key] = "、".join(conflicts)
    for key, expected in (
        ("open_tasks", actions),
        ("candidate_reviews", leads),
        ("roles", roles),
    ):
        actual = submission.get(key)
        if not isinstance(actual, list) or sorted(map(js, actual)) != sorted(
            map(js, expected)
        ):
            issues[key] = "漏列或错列，请核实当前分工、未结任务和候选"
    return dict(
        matched=not issues,
        knowledge_complete=all(
            v["state"] in ("已知", "不适用") for v in checklist.values()
        )
        and not issues
        and not gaps,
        issues=issues,
        requires_semantic_review=True,
        unresolved=[
            k
            for k, r in checklist.items()
            if r["state"] in ("未知", "待核实", "部分已知")
        ],
    )
