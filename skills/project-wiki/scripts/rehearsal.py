"""Verify what a fresh project session can resume. No new tasks or outbound actions."""

import re
from collections import defaultdict

import commitments
import directory
import project_skills
from audit import work_plan
from briefing import opening
from core import date, js, meta, now, require, save
from insights import first_due
from factcheck import unsupported
from intake_review import cited_lines, contains, fields, load_state, text, token
from lifecycle import phase

KEY = "rehearsal_v1"
CUES = {
    "actions": r"待跟进|待回复|待提交|等待.{1,16}(?:回复|确认)|下一步|需(?:要)?跟进|awaiting|follow[ -]?up",
    "roles": r"负责|对接人|牵头|审批人|决策人|联络人|接口人|分工|responsible for|point of contact|approver",
    "outputs": r"工作版|草稿|定稿|修订稿|已对外|已发布|已发送|draft|released|published",
}


def inventory(pages, db, state, versions, questions, stamp):
    rows = {k: [] for k in CUES}
    gaps = []
    linked = defaultdict(list)
    leads = {}
    promises = commitments.Review()
    lines = cited_lines(pages)
    refs = {}
    for (page, sid, resource), excerpts in lines.items():
        d = pages[page][0]
        if phase(d, stamp) == "active":
            refs[page + "#" + sid] = excerpts
        if d["type"] not in ("Project", "Topic", "Decision", "Reference") or (
            phase(d, stamp) != "active" or d.get("x-pw-work")
        ):
            continue
        for line in excerpts:
            for kind, pattern in CUES.items():
                if re.search(pattern, line, re.I) or (
                    kind == "actions"
                    and {"承诺", "请求或交办"} & set(commitments.signals(line))
                ):
                    leads[kind, resource, page, sid, token(line)[:10]] = line

    for page, (d, _) in pages.items():
        if phase(d, stamp) != "active":
            continue
        promises.collect(page, d, "")
        sources = {s["id"]: s["resource"] for s in d["sources"]}
        if d["type"] == "Task" and d["x-pw-state"] not in ("done", "cancelled"):
            if not text(d.get("x-pw-next")):
                gaps.append(page + " 缺下一步")
            rows["actions"].append(
                dict(
                    page=page,
                    scope=d.get("x-pw-scope", {}),
                    title=d["title"],
                    owner=d["x-pw-owner"],
                    due=first_due(d),
                    state=d["x-pw-state"],
                    next=d.get("x-pw-next"),
                    condition=d["x-pw-done-when"],
                )
            )
            for sid, resource in sources.items():
                if page + "#" + sid in refs:
                    linked["actions", resource].append(rows["actions"][-1])
        if d["type"] == "Person":
            for role in directory.roles(d, stamp):
                sid = role["source_id"]
                rows["roles"].append(
                    dict(
                        ref=page + "#" + sid,
                        name=d["title"],
                        scope=role["scope"],
                        role=role["role"],
                    )
                )
                linked["roles", sources[sid]].append(rows["roles"][-1])

    conflicts = []
    current = {q["identity"]: q for q in questions if promises.current(q)}
    for proposal in promises.proposals(db, conflicts):
        q = current.get(proposal["identity"])
        if not q:
            gaps.append(
                proposal["title"]
                + " 核对后用 review --queue --commitments-only 登记候选"
            )
            continue
        rows["actions"].append(
            dict(
                question=q["id"],
                state="candidate",
                kind=proposal["kind"],
                title=proposal["title"],
                owner=proposal["owner"],
                item=proposal["item"],
                round=proposal["round"],
                due=proposal.get("due") or proposal.get("when"),
                refs=sorted(proposal["refs"]),
            )
        )
        for ref in proposal["refs"]:
            page, sid = ref.rsplit("#", 1)
            for s in pages[page][0]["sources"]:
                if s["id"] == sid:
                    linked["actions", s["resource"]].append(rows["actions"][-1])
    gaps.extend(conflicts)
    for q in questions:
        if q["identity"].startswith("commitment/") and (
            q["identity"] not in current or q["state"] == "executing"
        ):
            gaps.append(q["id"] + " 核对旧候选或未完成的转正")
    for v in versions:
        if not v["available"]:
            gaps.append(v["path"] + " 当前文件与登记版本不符")
        rows["outputs"].append({k: v[k] for k in ("item", "stage", "path", "sha256")})
        linked["outputs", "urn:sha256:" + v["sha256"]].append(rows["outputs"][-1])
    for d, _ in pages.values():
        for s in d["sources"]:
            if s.get("x-pw-sha256"):
                key = "urn:sha256:" + s["x-pw-sha256"].lower()
                if key != s["resource"]:
                    linked["outputs", s["resource"]].extend(
                        linked.get(("outputs", key), [])
                    )

    required = []
    for item, review in state["reviews"].items():
        for i, p in enumerate(review.get("points", [])):
            resource = p.get("resource", item)
            page, sid = p["page"], p["source"]
            if "reuse" in p:
                evidence = lines.get((page, sid, resource), [])
                if (
                    page not in pages
                    or phase(pages[page][0], stamp) != "active"
                    or not any(
                        all(contains(line, t) for t in p["terms"])
                        and not unsupported(p["reuse"]["stage"], line)
                        for line in evidence
                    )
                ):
                    gaps.append([item, i, "核对非文件成果版本与依据"])
                else:
                    rows["outputs"].append(dict(p["reuse"], ref=page + "#" + sid))
                    linked["outputs", resource].append(rows["outputs"][-1])
            for kind, terms in p.get("needs", {}).items():
                required.append((kind, resource, item, i, terms))

    # Sharing a thread, spreadsheet or meeting does not make two actions identical.
    for kind, resource, item, i, terms in required:
        if not any(
            all(
                any(
                    contains(str(v), t)
                    for field, v in row.items()
                    if field not in {"ref", "refs", "page", "question"}
                    and v is not None
                )
                for t in terms
            )
            for row in linked[kind, resource]
        ):
            gaps.append([item, i, kind, terms, "原件要点缺对应记录"])
    identity = {"actions": "title", "roles": "name", "outputs": "item"}
    unmatched = {
        kind + ":" + page + "#" + sid + ":" + key: line[:180]
        for (kind, resource, page, sid, key), line in leads.items()
        if not any(
            contains(line, row[identity[kind]]) for row in linked[kind, resource]
        )
    }
    return rows, unmatched, gaps, refs


def run(
    root, c, db, submission=None, *, state=None, tracked=None, work=None, compact=False
):
    if state is None:
        state = load_state(db)
    if work is None:
        tracked = {}
        _, work = work_plan(root, c, db, tracked=tracked, full=True)
    view = project_skills.inspect(root, db)
    questions = project_skills.questions(db, view)
    pages = {}
    brief = opening(root, c, db, view, questions, tracked, work, pages=pages)
    counts = {k: brief[k]["total"] for k in ("work", "waiting", "decisions", "alerts")}
    counts["commitment_questions"] = brief["review_needed"]["commitment_questions"]
    counts["first_alerts"] = [
        dict(
            target=a.get("page") or a.get("id"),
            reason=a.get("reason", "待确认"),
            due=a.get("due"),
        )
        for a in brief["alerts"]["items"]
    ]
    rows, leads, gaps, refs = inventory(
        pages, db, state, work.get("versions", []), questions, date(brief["as_of"])
    )
    gaps.extend(brief["errors"])
    if work.get("error") or work.get("pages") or work.get("pending"):
        gaps.append("先核对成果登记、变更及缺失文件")
    if "project.md" not in pages or not any(k.startswith("project.md#") for k in refs):
        gaps.append("先补充项目范围与依据")
    version = token([pages, counts, rows, leads, state["streams"], state["reviews"]])
    empty = [k for k, v in rows.items() if not v]
    receipt = meta(db, KEY, {})
    if submission is not None:
        fields(
            submission,
            ["version", "brief", "actions", "roles", "outputs", "exceptions", "resume"],
        )
        require(
            not gaps and submission["version"] == version,
            "先处理缺口并重读最新续办清单",
        )
        require(
            js(submission["brief"]) == js(counts),
            "请核对开工简报的待办、等待、决定和提醒",
        )
        for kind, expected in rows.items():
            actual = submission[kind]
            require(
                isinstance(actual, list)
                and sorted(map(js, actual)) == sorted(map(js, expected)),
                kind + " 漏列或与当前责任、状态、版本不符",
            )
        reasons = submission["exceptions"]
        require(
            isinstance(reasons, dict) and set(reasons) == set(leads) | set(empty),
            "逐项核实剩余线索，说明空项范围及依据",
        )
        for key, reason in reasons.items():
            fields(reason, ["reason", "ref", "quote"])
            require(
                all(map(text, reason.values()))
                and any(
                    reason["quote"] in line
                    and (
                        key in empty
                        or key.split(":", 1)[1]
                        == reason["ref"] + ":" + token(line)[:10]
                    )
                    for line in refs.get(reason["ref"], [])
                ),
                key + " 缺处理理由或可定位的引文",
            )
        resume = submission["resume"]
        fields(resume, ["ref", "quote", "next", "limit"])
        require(
            all(map(text, resume.values()))
            and any(
                resume["quote"] in line and not unsupported(resume["next"], line)
                for line in refs.get(resume["ref"], [])
            ),
            "用有依据的当前事项试做，注明下一步及限制",
        )
        receipt = dict(version=version, at=now(), exceptions=reasons, resume=resume)
        save(db, KEY, receipt)
    passed = not gaps and receipt.get("version") == version
    result = dict(
        version=version,
        passed=passed,
        gaps=gaps,
        empty=empty,
        counts={k: len(v) for k, v in rows.items()},
        unmatched=len(leads),
        requires_semantic_review=True,
    )
    if passed:
        result["checked_at"] = receipt["at"]
    elif not gaps:
        result["next"] = "用 pw rehearsal 查看续办清单，核对后提交 --check"
    if not compact:
        result.update(rows, brief=counts, leads=leads)
        if passed:
            result.update(exceptions=receipt["exceptions"], resume=receipt["resume"])
    return result
