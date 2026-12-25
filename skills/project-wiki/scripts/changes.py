"""Bind evidence and questions to one change at a time, never to the sender by default."""

import re

from core import date, require
from lifecycle import phase

ROLES = {
    "messenger": "谁传递了这条信息？",
    "requester": "谁提出了需求？",
    "decider": "谁明确作出了决定？",
    "approver": "谁有权批准这一版？",
    "executor": "谁负责执行？",
    "assigner": "谁明确交办了任务？",
}
# This checks the claimed evidence category. The agent must still inspect the original.
ROLE_BASIS = {
    "messenger": ("sender",),
    "requester": ("request",),
    "decider": ("decision",),
    "approver": ("mandate", "approval"),
    "executor": ("assignment",),
    "assigner": ("assignment",),
}
QUESTIONS = {
    "current": "现在按什么结论执行，适用于哪一轮？",
    "source": "哪些原件表明发生了这次变化？",
    **ROLES,
    "reason": "为什么这样决定？",
    "sent": "哪个版本已实际对外发送？",
    "impact": "变化影响了哪些事项？",
    "cost": "报价的成本依据是什么？",
    "scope": "结论适用于什么条件？",
    "verification": "依据什么验证，结果如何？",
    "due": "期限是什么？",
    "completion": "如何判断完成，有什么结果依据？",
}
UNKNOWN = re.compile(r"待核实|待确认|尚不明确|未知|^未核实$|^不详$")


def linked(data, change):
    return {
        f["field"]: f
        for f in data.get("x-pw-facts", [])
        if f.get("change_id") == change["id"]
    }


def validate_changes(data, refs):
    rows = data.get("x-pw-changes", [])
    require(isinstance(rows, list), "变化记录须为列表")
    by_id = {}
    for row in rows:
        require(
            isinstance(row, dict) and data["type"] in ("Topic", "Decision"),
            "变化记录仅用于主题和决定",
        )
        cid = row.get("id")
        require(
            isinstance(cid, str)
            and re.fullmatch(r"[A-Za-z0-9_-]+", cid)
            and cid not in by_id,
            "变化编号缺失、重复或格式错误",
        )
        if "kind" in row:
            require(
                isinstance(row["kind"], str) and row["kind"].strip(),
                "变化标签须为非空文字",
            )
        if "checks" in row:
            checks = row["checks"]
            require(
                isinstance(checks, list)
                and checks
                and all(isinstance(q, str) and q in QUESTIONS for q in checks)
                and len(checks) == len(set(checks)),
                "专项核对字段无效或重复",
            )
        if "stage" in row:
            require(
                row["stage"] in ("working", "approved", "external"),
                "阶段只能为 working、approved 或 external",
            )
        ids = row.get("source_ids")
        require(
            isinstance(ids, list)
            and ids
            and all(isinstance(i, str) and i in refs for i in ids)
            and len(set(ids)) == len(ids),
            "变化来源须唯一且正文已引证",
        )
        if "previous" in row:
            require(
                isinstance(row["previous"], str) and row["previous"] in by_id,
                "上一版须指向同页在前的变化编号",
            )
        by_id[cid] = row

    sources = {r["id"]: r for r in data.get("sources", [])}
    seen = set()
    for fact in data.get("x-pw-facts", []):
        if "change_id" not in fact:
            continue
        cid, field = fact["change_id"], fact.get("field")
        require(
            isinstance(cid, str)
            and cid in by_id
            and isinstance(field, str)
            and field in QUESTIONS
            and field != "source",
            "变化编号或事实字段无效",
        )
        require((cid, field) not in seen, "同一次变化的字段重复")
        seen.add((cid, field))
        if field in ROLES and fact.get("state") != "pending":
            basis = fact.get("basis")
            require(
                basis in ROLE_BASIS[field],
                f"{field} 角色依据须为 " + " 或 ".join(ROLE_BASIS[field]),
            )
            source = sources[fact["source_id"]]
            require(
                source.get("author") != "agent"
                and source["x-pw-kind"] != "agent-output",
                "Agent 推断不能证实人员角色",
            )
            require(
                basis != "approval" or source.get("x-pw-event") == "approved",
                "实际批准须引用批准记录",
            )
    for cid, row in by_id.items():
        current = linked(data, row).get("current")
        require(
            current and current["source_id"] in row["source_ids"],
            "每次变化须有对应的结论及原始来源",
        )
        if "previous" in row:
            prev = linked(data, by_id[row["previous"]])["current"]
            require(prev["key"] == current["key"], "前后版本须属于同一事实")
            if prev.get("effective_from") and current.get("effective_from"):
                require(
                    date(prev["effective_from"]) < date(current["effective_from"]),
                    "上一版须早于本次变化",
                )


def active_changes(data, stamp):
    return [
        row
        for row in data.get("x-pw-changes", [])
        if phase(linked(data, row)["current"], stamp, fact=True) == "active"
    ]


def questions(data, change):
    if change:
        fields = {"current", "source", *change.get("checks", [])}
        if change.get("stage") == "approved":
            fields.add("approver")
        if change.get("stage") == "external":
            fields.add("sent")
    else:
        # Legacy pages keep their explicit checks. Do not guess the type from prose.
        fields = {"current", *data.get("x-pw-acceptance", {})}
    return {k: v for k, v in QUESTIONS.items() if k in fields}


def fact_phase(data, fact, stamp, *, as_of=False):
    """A role or impact cannot outlive the change it describes."""
    if "change_id" in fact and fact["field"] != "current":
        current = linked(data, {"id": fact["change_id"]})["current"]
        parent = phase(current, stamp, fact=True, as_of=as_of)
        if parent != "active":
            return parent
    return phase(fact, stamp, fact=True, as_of=as_of)


def cases(data, stamp):
    if data.get("x-pw-changes"):
        return [
            c
            for c in active_changes(data, stamp)
            if c.get("checks") or c.get("stage") in ("approved", "external")
        ]
    if data.get("x-pw-acceptance"):
        return [None]
    return []


def live_facts(data, stamp):
    """One time window for reads, review and acceptance. Keep pending competitors."""
    for fact in data.get("x-pw-facts", []):
        state = fact_phase(data, fact, stamp)
        if state in ("active", "pending"):
            yield fact, state
