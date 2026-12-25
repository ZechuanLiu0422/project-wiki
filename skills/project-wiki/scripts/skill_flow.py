"""Foreground-only project skill drafts, verification and version-bound approval."""

import json
import sys
import uuid

from audit import audit
from core import (
    answer,
    ask,
    atomic,
    config,
    date,
    digest,
    fp,
    js,
    meta,
    now,
    require,
    save,
)
import project_skills as skills


def arguments(sp):
    p = sp.add_parser("skill", help="管理本项目的技能草稿、验收与反馈")
    actions = p.add_subparsers(dest="action", required=True)
    for action in (
        "show",
        "draft",
        "verify",
        "activate",
        "discard",
        "used",
        "feedback",
    ):
        sub = actions.add_parser(action)
        sub.add_argument("name")
        if action == "show":
            continue
        if action == "draft":
            sub.add_argument("--expected", required=True, help="原文件完整指纹或 new")
            sub.add_argument(
                "--ref", required=True, action="append", help="知识页.md#来源ID"
            )
            sub.add_argument("--revision", help="替换已有草稿时指定其当前版本")
        else:
            sub.add_argument("--revision", required=True)
        if action == "verify":
            sub.add_argument("--normal", required=True, help="正常案例实测记录")
            sub.add_argument("--exception", required=True, help="异常案例实测记录")
        if action == "activate":
            sub.add_argument(
                "--authorization", required=True, help="本人确认本版的知识页.md#来源ID"
            )
        if action in ("discard", "used", "feedback"):
            sub.add_argument("--receipt", required=True)


def journal(db, action, note):
    db.execute(
        "insert into events(at,action,note) values(?,?,?)",
        (now(), "skill-" + action, js(note)),
    )


def revision(project, draft):
    return digest(
        js([project, {k: v for k, v in draft.items() if k != "revision"}]).encode()
    )


def check_base(root, project, view, draft):
    name = draft["name"]
    path = skills.path_for(root, name)
    require(fp(path) == draft["expected"], "技能原文件已变化，重新核对差异")
    require(
        skills.dependencies(root, draft) == draft["depends_at_test"],
        "依赖已变化，需重新草拟和试跑",
    )
    require(
        not draft["review_after"] or date(draft["review_after"]) > date(now()),
        "已到复核日期，先核对时效",
    )
    for ref, expected in draft["refs"].items():
        require(skills.citation(root, project, ref) == expected, "草拟依据已变化")
    if draft["expected"] == "new":
        require(not skills.keys(draft) & view["confirmed_keys"],
                "已有同类确认记录，请先核对缺失文件和历史")
    for other in view["files"].values():
        if name != other["name"]:
            problem = skills.conflicts(draft, other)
            require(not problem, str(problem) + " " + other["name"])
    for other in view["drafts"].values():
        if name != other["name"]:
            require(
                not skills.keys(draft) & skills.keys(other),
                "已有同类草稿 " + other["name"],
            )


def close_related(db, draft, state, receipt):
    for q in db.execute(
        "select id,identity,revision from questions where state in ('open','later','executing')"
    ).fetchall():
        identity = q["identity"]
        learning = identity.startswith("learn/skill/") and skills.key(
            identity.split("/", 2)[2]
        ) in skills.keys(draft)
        feedback = state == "closed" and identity == "revise/skill/" + draft["name"]
        approval = identity == "approve/skill/" + draft["name"]
        if learning or feedback or approval:
            answer(db, str(q["id"]), q["revision"], state, receipt)


def record_use(db, view, records, a):
    name = a.name
    record = records.get(name)
    require(
        record and record["revision"] == a.revision and a.receipt.strip(),
        "请核实已启用版本及使用或纠正记录",
    )
    row = view["files"].get(name)
    require(row and row["sha256"] == record["sha256"], "当前文件与确认版本不符")
    note = dict(name=name, revision=a.revision, receipt=a.receipt.strip())
    if a.action == "used":
        require(row["state"] == "已启用", "复核异常后再使用")
        record["uses"] = record.get("uses", 0) + 1
        record["last_used"] = now()
    else:
        record["feedback"] = note["receipt"]
        note["question"] = ask(
            db,
            "revise/skill/" + name,
            "复核已有项目技能 " + name + " 的纠正记录",
            [row["path"]],
            a.revision,
        )
    journal(db, a.action, note)
    save(db, "skill_records", records)
    return dict(note, uses=record.get("uses", 0))


def activate(root, c, db, a, draft, records):
    name = draft["name"]
    project = c["project"]
    approval_key = "approve/skill/" + name
    require(draft.get("verified"), "须先完成两项验收")
    approval = db.execute(
        "select * from questions where identity=?", (approval_key,)
    ).fetchone()
    require(
        approval
        and approval["revision"] == a.revision
        and approval["state"] not in ("ignored", "closed"),
        "待确认版本已变化或已被拒绝、关闭",
    )
    auth = skills.citation(root, project, a.authorization, a.revision)
    require(config(root) == c, "配置已变化")
    record = {
        k: draft[k]
        for k in (
            "name",
            "sha256",
            "revision",
            "verified",
            "normal",
            "exception",
            "refs",
        )
    }
    record.update(
        authorization=a.authorization,
        approval_hash=auth,
        keys=sorted(skills.keys(draft)),
        depends=draft["depends_at_test"],
        activated=now(),
        previous=records.get(name, {}).get("revision"),
    )
    close_related(db, draft, "closed", a.authorization)
    records[name] = record
    save(db, "skill_records", records)
    path = skills.path_for(root, name)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    atomic(skills.path_for(root, name), draft["raw"], draft["expected"])
    return record


def run(root, c, db, a):
    name = a.name
    project = c["project"]
    skills.path_for(root, name)
    drafts = meta(db, "skill_drafts", {})
    records = meta(db, "skill_records", {})
    draft = drafts.get(name)
    view = skills.inspect(root, db)
    if a.action == "show":
        history = [
            dict(at=row["at"], action=row["action"], note=json.loads(row["note"]))
            for row in db.execute(
                "select at,action,note from events where action like 'skill-%' "
                "and json_extract(note,'$.name')=? order by id desc limit 10",
                (name,),
            )
        ]
        return dict(
            file=view["files"].get(name),
            draft=draft,
            confirmed=records.get(name),
            history=history,
            issues=view["issues"].get(name, []),
        )
    require(config(root) == c, "配置已变化")
    approval_key = "approve/skill/" + name
    if a.action in ("used", "feedback"):
        result = record_use(db, view, records, a)
        if a.action == "used":
            return result
    else:
        if a.action == "draft":
            require(
                (draft is None and a.revision is None)
                or (draft and draft["revision"] == a.revision),
                "请核对已有草稿版本",
            )
            if draft and draft.get("verified"):
                old = db.execute(
                    "select * from questions where identity=?", (approval_key,)
                ).fetchone()
                if old and old["state"] not in ("closed", "ignored"):
                    answer(
                        db,
                        str(old["id"]),
                        draft["revision"],
                        "closed",
                        "已被新草稿替代，未启用",
                    )
            raw = sys.stdin.read()
            draft = skills.parse(raw, name)
            draft.update(
                raw=raw,
                expected=a.expected,
                created=now(),
                id=uuid.uuid4().hex,
                refs={ref: skills.citation(root, project, ref) for ref in a.ref},
                depends_at_test=skills.dependencies(root, draft),
            )
        else:
            require(
                draft and revision(project, draft) == a.revision == draft["revision"],
                "请核实草稿和版本",
            )
        if a.action != "discard":
            check_base(root, project, view, draft)
        if a.action == "verify":
            normal, exception = a.normal.strip(), a.exception.strip()
            require(
                normal and exception and normal != exception,
                "须分别提供正常和异常案例的实测结果",
            )
            draft.update(verified=now(), normal=normal, exception=exception)
        if a.action in ("draft", "verify"):
            draft["revision"] = revision(project, draft)
            drafts[name] = draft
            result = dict(
                name=name, revision=draft["revision"], verified=draft.get("verified")
            )
            if a.action == "verify":
                result["question"] = ask(
                    db,
                    approval_key,
                    "是否在本项目启用已试跑的技能 "
                    + name
                    + "（版本 "
                    + draft["revision"][:12]
                    + "）？",
                    list(draft["refs"]),
                    draft["revision"],
                )
        elif a.action == "discard":
            require(a.receipt.strip(), "缺少放弃草稿的依据")
            # A direct request may bypass review --queue. Keep its refusal too.
            identity = "learn/skill/" + skills.key(draft["pattern"])
            if draft["expected"] == "new" and not db.execute(
                "select 1 from questions where identity=?", (identity,)
            ).fetchone():
                ask(db, identity, "放弃草稿 " + name, list(draft["refs"]),
                    digest(identity.encode())[:16])
            close_related(db, draft, "ignored", a.receipt)
            del drafts[name]
            result = dict(name=name, discarded=a.revision, receipt=a.receipt)
        elif a.action == "activate":
            result = activate(root, c, db, a, draft, records)
            del drafts[name]
        save(db, "skill_drafts", drafts)
        journal(db, a.action, result)
    # A derived view failure must not roll back the approval after installing the file.
    if a.action == "activate":
        db.commit()
        db.execute("begin immediate")
    check = audit(root, c, db, "write", True)
    return dict(
        result,
        **{k: check[k] for k in ("applied", "issues", "errors", "skill_findings")},
    )
