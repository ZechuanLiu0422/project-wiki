"""Project-local operations and shared maintenance dispatcher."""

import argparse
import json
import preferences
import directory
import commitments
import upgrade
import local_git
import vault
import deliverables
import review
import source_index
import discovery
import project_skills
import skill_flow
from lifecycle import replacement
from search import search
from core import (
    Path,
    workspace_root,
    js,
    now,
    date,
    registry,
    registered,
    meta,
    save,
    binding,
    config,
    guard,
    require,
    init,
    database,
    register,
    pending,
    ask,
    answer,
    within,
    fp,
    atomic, digest, rollback,
    sys,
    timedelta, zone, wiki_slot, WIKI_HOUR,
)
from audit import (
    work_plan,
    audit,
    validate,
    INDEX,
    RESERVED,
    unified_diff,
    task_transition,
    target,
)


def brief(result):
    """Keep blockers and git state visible without sending every file to the agent."""
    issues = {row["id"] for row in result.get("coverage", []) if row.get("error")}
    for sid, scope in result.get("scopes", {}).items():
        if not scope.get("coverage") or scope["coverage"].get("error"):
            issues.add(sid)
    if issues:
        result["unverified_sources"] = sorted(issues)
    urgent = [
        t["page"]
        for t in result.get("tasks", [])
        if t["urgency"] in ("已到期", "今日到期", "48小时内")
    ]
    if urgent:
        result["urgent_pages"] = urgent
    if result.get("gaps"):
        result["gap_reasons"] = sorted({g["reason"] for g in result["gaps"]})
    work = result.get("work", {})
    for k in ("pending", "versions", "missing", "pages"):
        if k in work:
            work[k] = len(work[k])
    for key in ("scan", "archive"):
        for k, v in work.get(key, {}).items():
            if isinstance(v, (list, dict)) and k != "errors":
                work[key][k] = len(v)
    incomplete = result.get("incomplete")
    if isinstance(incomplete, dict) and isinstance(incomplete.get("files"), dict):
        incomplete["files"] = len(incomplete["files"])
    for k in (
        "coverage",
        "batches",
        "scopes",
        "candidates",
        "commitments",
        "followup_leads",
        "milestones",
        "priorities",
        "contact_gaps",
        "terminology",
        "tasks",
        "questions",
        "gaps",
    ):
        if k in result:
            result[k] = len(result[k])
    return result


def status(root, c, db, skills, *, tracked=None):
    reg = registered(root, c)
    try:
        if tracked is None:
            tracked = {}
        history = {}
        _, work = work_plan(root, c, db, tracked=tracked, history=history)
        work["archive"] = vault.inventory(root, tracked, history)
    except Exception as exc:
        work = {"error": str(exc)[:180]}
    return dict(
        project=c["project"],
        layout=c.get("layout", "flat"),
        discovery=discovery.summary(db),
        work=work,
        skills=project_skills.summary(root, skills),
        registered=reg,
        target=reg and registry()[c["project"]].get("target", False),
        sync=c.get("sync", {}),
        maintenance=c["maintenance"],
        review=c.get("review", {"enabled": False}),
        last_review=meta(db, "last_review"),
        daily=meta(db, "daily"),
        full=meta(db, "full"),
        incomplete=meta(db, "incomplete"),
        questions=project_skills.questions(db, skills),
        coverage=[
            dict(x) for x in db.execute("select id,fetched,applied,error from sources")
        ],
        backlog=db.execute(
            "select count(*) from batches where state='pending'"
        ).fetchone()[0],
    )


def check(
    root, c, *, auto=False, due=False, report=False, scope=None, force_full=False
):
    if auto:
        guard(root, c)
    writable = not report and c["maintenance"]["repair_mode"] == "safe"
    with database(root, c, writable) as db:
        if auto:
            guard(root, c)
        stamp = now()
        n = date(stamp)
        full = meta(db, "full")
        if due and c["maintenance"].get("cadence") == "weekly":
            needs_full = force_full or not full or date(full) < wiki_slot(stamp, weekly=True)
            needs_full = needs_full or bool(meta(db, "incomplete"))
            covered = not needs_full
        else:
            needs_full = (force_full or not full or
                          (n - date(full)).days >= c["maintenance"]["full_interval_days"])
            daily = meta(db, "daily")
            slot = n.replace(hour=10, minute=0, second=0, microsecond=0)
            if n < slot:
                slot -= timedelta(days=1)
            covered = (due and daily and date(daily) >= slot
                       and not meta(db, "incomplete") and not needs_full)
        if covered:
            return dict(mode="covered", errors=[], questions=project_skills.question_count(root, db))
        result = audit(
            root,
            c,
            db,
            "partial" if scope else "full" if needs_full else "daily",
            writable,
            auto,
            scope,
        )
        result["questions"] = len(pending(db)) if scope else project_skills.question_count(root, db)
        return result


def dispatch(sync=False, due=False):
    out = []
    for key, entry in registry().items():
        if not sync and entry.get("target") is not True:
            continue
        try:
            root = Path(entry["path"])
            require(
                entry["path"] == str(root.resolve())
                and binding(root)["inode"] == entry["inode"]
                and binding(root)["device"] == entry["device"],
                "项目位置不符",
            )
            c = config(root)
            require(c["project"] == key, "编号不符")
            # A paused project-specific schedule must not be bypassed by a legacy dispatcher.
            if not sync and c["maintenance"].get("cadence") == "weekly":
                continue
            op = "sync" if sync else "maintenance"
            if c[op].get("enabled") is not True:
                continue
            guard(root, c, op)
            if sync:
                from intake import ingest

                result = ingest(root, c, due)
            else:
                result = check(root, c, auto=True, due=due)
            out.append(
                dict(
                    project=key,
                    mode=result["mode"],
                    status="failed" if result["errors"] else "ok",
                    errors=len(result["errors"]),
                    questions=result["questions"],
                    understanding_pending=(
                        len(result["understanding"]["by_state"].get("待核实", []))
                        if result.get("understanding", {}).get("recorded") else None
                    ),
                    findings=len(result.get("issues", {})) + len(result.get("skill_findings", {})),
                    quality_review=sum(
                        bool(q["review"]) for q in result.get("quality", {}).values()
                    ),
                )
            )
        except Exception as e:
            out.append(dict(project=key, status="failed", reason=type(e).__name__))
    return out


def prepare_put(root, c, db, a, data):
    k = within(root, "knowledge")
    dest = within(k, a.path)
    require(dest.relative_to(k).as_posix() == a.path, "请使用规范相对路径")
    require(
        not dest.relative_to(k).as_posix().startswith("deliverables/work-"),
        "托管成果页请通过 work --record 更新",
    )
    require(
        dest.suffix == ".md"
        and dest.name not in RESERVED
        and not any(x.startswith(".") for x in Path(a.path).parts),
        "只接受知识详情页",
    )
    require(dest.parent.is_dir() and fp(dest) == a.expected, "文件版本变化或目录不存在")
    d, body = validate(a.path, data)
    require(
        d.get("x-pw-scope", {}).get("project", c["project"]) == c["project"], "项目不符"
    )
    if d.get("superseded_by"):
        require(not a.batch, "含跨页替代关系时请逐页处理")

        def lookup(name):
            if name == a.path:
                return d
            path = within(k, name)
            require(
                path.is_file() and path.suffix == ".md" and path.name not in RESERVED,
                "替代目标不存在或无效 " + name,
            )
            other, _ = validate(name, path.read_text())
            require(
                other.get("x-pw-scope", {}).get("project", c["project"])
                == c["project"],
                "替代目标项目不符",
            )
            return other

        replacement(a.path, lookup, target)
    prev = None
    if dest.exists():
        from audit import parse

        prev, _ = parse(dest.read_text())
        require(
            prev.get("type") == d["type"] and set(prev) <= set(d),
            "请保留类型与扩展字段",
        )
        if "x-pw-understanding" in prev:
            from quality import DIMENSIONS

            old_rows = prev["x-pw-understanding"]
            for key in DIMENSIONS:
                row = old_rows.get(key) if isinstance(old_rows, dict) else None
                if isinstance(row, dict) and row.get("refs"):
                    require(key in d["x-pw-understanding"], "请保留已记录的项目认知维度 " + key)
        for old in prev.get("sources", []):
            require(old in d.get("sources", []), "原有来源须保留，修订请新增证据")
        require(date(d["generated"]["at"]) >= date(prev["generated"]["at"]), "时间倒退")
    if a.review_project is not None:
        review.authorize(root, c, a)
        review.check_write(root, c, db, d, prev)
    if d["type"] == "Task":
        task_transition(d, prev, a.authorization, a.review_project)
    if d["type"] in ("Task", "Preference") and not dest.exists():
        require(
            a.authorization
            and any(
                src.get("author") == "human:owner"
                and src.get("x-pw-kind") != "agent-output"
                and src["id"] == a.authorization
                and "[^" + src["id"] + "]" in body
                for src in d.get("sources", [])
            ),
            "须有本人的项目内明确依据",
        )
        for p in dest.parent.glob("*.md"):
            if p.name in RESERVED or p.is_symlink():
                continue
            prev, _ = validate(p.relative_to(k).as_posix(), p.read_text())
            require(
                not (
                    prev["title"] == d["title"]
                    and prev.get("x-pw-scope") == d.get("x-pw-scope")
                ),
                "已有同范围同名事项，请更新原页",
            )
    if a.question or a.revision:
        commitments.confirm(root, c, db, a, d)
    require(config(root) == c, "配置变化")
    return dest


def put(root, c, db, a):
    if not a.batch:
        require(a.path and a.expected, "请指定页面和 --expected")
        data = sys.stdin.read()
        dest = prepare_put(root, c, db, a, data)
        if data != (dest.read_text() if dest.exists() else None):
            atomic(dest, data, a.expected)
        return audit(root, c, db, "write", True)

    require(not any((a.path, a.expected, a.authorization, a.question, a.revision,
                     a.review_project)), "批量仅用于前台更新已有页面，不混用确认或单页参数")
    rows = json.load(sys.stdin)
    require(isinstance(rows, list) and rows, "请提供页面数组")
    before, written, updates = {}, {}, {}
    for row in rows:
        require(isinstance(row, dict) and set(row) == {"path", "expected", "data"}
                and all(isinstance(v, str) for v in row.values())
                and row["expected"] != "new", "批量仅更新已有页面，需 path、expected、data")
        args = argparse.Namespace(**{**vars(a), **row})
        dest = prepare_put(root, c, db, args, row["data"])
        name = dest.relative_to(root).as_posix()
        require(name not in updates, "重复页面")
        raw = dest.read_bytes()
        require(digest(raw) == args.expected, "页面有变化，请重新读取")
        before[name] = raw.decode()
        updates[name] = row["data"]
    for idx in INDEX:
        name = "knowledge/" + idx
        p = within(root, name)
        before[name] = p.read_bytes().decode() if p.exists() else None
    try:
        for name, data in updates.items():
            if data != before[name]:
                atomic(within(root, name), data, digest(before[name].encode()))
                written[name] = digest(data.encode())
        require(config(root) == c, "配置有变化")
        out = audit(root, c, db, "write", True, written=written)
        require(not out["errors"] and not set(INDEX).intersection(out["issues"]),
                "批量校验失败，请先核实索引及异常页")
        require(all(fp(within(root, n)) == digest(s.encode()) for n, s in updates.items()),
                "批量写入期间页面变化")
        out["updated"] = sorted(n for n in updates if n in written)
        return out
    except Exception:
        rollback(root, before, written)
        raise


def cli():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--review-project")
    parser.add_argument("--discovery-project", help="只允许指定项目的来源巡检")
    sp = parser.add_subparsers(dest="cmd", required=True)
    for n in [
        "init",
        "batches",
        "archive",
        "questions",
        "history",
        "sync",
        "sync-all",
    ]:
        sp.add_parser(n)
    preferences.arguments(sp)
    sp.add_parser("assess",help="检验认知清单、人员分工及待办").add_argument("--check", action="store_true")
    local_git.arguments(sp)
    source_index.arguments(sp)
    discovery.arguments(sp)
    project_skills.arguments(sp)
    skill_flow.arguments(sp)
    sp.add_parser("rehearsal", help="完整接手时核对开工、行动、分工与成果").add_argument(
        "--check", action="store_true", help="从标准输入核对续办答案并保存验收摘要"
    )
    sp.add_parser("brief", help="只读获取本项目开工简报，不查外部、不发送提醒")
    p = sp.add_parser("status")
    p.add_argument(
        "--brief", action="store_true", help="成果、来源和待确认项只返回数量"
    )
    p.add_argument(
        "--upgrade", action="store_true", help="普通可写对话开工时升级项目模板"
    )
    sp.add_parser("readiness", help="只读核对接手范围与知识时效").add_argument(
        "--full", action="store_true", help="完整验收，重算文件指纹并核对索引"
    )
    sp.add_parser("benchmark", help="只出对话题，核对内容与跨来源引证").add_argument(
        "--check", action="store_true", help="从标准输入核对一题或多题"
    )
    p = sp.add_parser("coverage", help="接手进度、原件遗漏与专题验收")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--plan", nargs="+", help="按本人允许的平台生成范围草案，不查账号")
    group.add_argument("--expand", help="将新别名或线索加入各已授权范围的回查草案")
    group.add_argument("--next", action="store_true", help="列出续查位置和下一批原件")
    group.add_argument("--show", action="store_true", help="回读登记的范围、命中和要点")
    group.add_argument("--record", action="store_true", help="从标准输入增量登记检索与原件")
    group.add_argument("--test", action="store_true", help="从标准输入核验一个专题的作答")
    p.add_argument("--offset", type=int, default=0)
    p.add_argument("--limit", type=int, default=30)
    sp.add_parser("register").add_argument("--target", action="store_true")
    sp.add_parser("scan", help="从标准输入定位可能的承诺、期限与撤销，不写入")
    p = sp.add_parser("review")
    p.add_argument("--delta", action="store_true", help="定时增量复核")
    p.add_argument("--commitments-only", action="store_true",help="配合 --queue，仅将承诺候选放入待确认")
    p.add_argument("--brief", action="store_true", help="只看数量和错误，完整内容用 review")
    p.add_argument("--offset", type=int, default=0)
    p.add_argument("--queue", action="store_true")
    p.add_argument("--receipt")
    p = sp.add_parser("check")
    p.add_argument("--schedule", action="store_true", help="生成单项目每周本地自检参数")
    p.add_argument("--project", help="核对定时自检的固定项目编号")
    for flag in ["report", "full", "automatic", "due"]:
        p.add_argument("--" + flag, action="store_true")
    p.add_argument("--page")
    sp.add_parser("dispatch").add_argument("--due", action="store_true")
    p = sp.add_parser("takeover", help="只读盘点项目原件和历史成果，按未处理版本分批")
    p.add_argument("--limit", type=int, default=12)
    p.add_argument("--offset", type=int, default=0)
    view = p.add_mutually_exclusive_group()
    view.add_argument(
        "--blocked", action="store_true", help="查看缺依据或无法读取的版本"
    )
    view.add_argument(
        "--uncited", action="store_true", help="查看已梳理但仍无知识页正文引证的文件"
    )
    p = sp.add_parser("storage", help="只读统计本地归档容量")
    p.add_argument("--budget-mib", type=int)
    p = sp.add_parser("tidy", help="仅列可归档的历史副本，逐项确认后才移除")
    modes = p.add_mutually_exclusive_group()
    modes.add_argument("--queue", metavar="REVISION")
    modes.add_argument("--apply", metavar="Q-ID")
    p = sp.add_parser("catalog", help="按事项、关键词、ID 查历史、引用及原件")
    p.add_argument("query", nargs="?")
    p.add_argument("--offset", type=int, default=0)
    p.add_argument("--limit", type=int, default=12)
    p.add_argument("--restore", metavar="VERSION_OR_SOURCE")
    p.add_argument("--to")
    p = sp.add_parser("moves", help="核对同目录工作版更名")
    p.add_argument("--apply", action="store_true")
    p = sp.add_parser("relink", help="核对已移动文件并关联原事项")
    p.add_argument("old")
    p.add_argument("new")
    p.add_argument("--item", required=True)
    p.add_argument("--expected", required=True)
    p.add_argument("--apply", action="store_true")
    p = sp.add_parser("receive", help="从项目缓存归档外部原件，标准输入给出来源")
    p.add_argument("--from", dest="source", required=True)
    p.add_argument("--sha256", required=True)
    p = sp.add_parser("produce", help="预览或写入本地工作成果，不对外发送")
    p.add_argument("path")
    p.add_argument("--from", dest="source", required=True)
    p.add_argument("--sha256", required=True)
    p.add_argument("--expected", required=True, help="new 或原文件完整指纹")
    p.add_argument("--distinct", help="相似成果需要分开保存的依据")
    p.add_argument("--apply", action="store_true")
    p = sp.add_parser("vault", help="列出本地版本、校验归档或恢复副本")
    modes = p.add_mutually_exclusive_group()
    modes.add_argument("--verify", action="store_true")
    modes.add_argument("--restore", metavar="SHA256")
    p.add_argument("--to", metavar="work/PATH")
    p = sp.add_parser("work")
    actions = p.add_mutually_exclusive_group()
    actions.add_argument("--apply", action="store_true", help="补登文件变化")
    actions.add_argument(
        "--record", action="store_true", help="从标准输入读取成果记录 JSON 列表并写回"
    )
    actions.add_argument("--verify", metavar="PATH", help="核对当前指定状态的版本")
    p.add_argument("--item")
    p.add_argument("--stage", choices=deliverables.STAGES)
    p.add_argument("--expected")
    p = sp.add_parser("put")
    p.add_argument("path", nargs="?")
    p.add_argument("--expected")
    p.add_argument("--batch", action="store_true", help="从标准输入一次更新多个已有页")
    p.add_argument("--authorization")
    p.add_argument("--question")
    p.add_argument("--revision")
    p = sp.add_parser("ask")
    p.add_argument("key")
    p.add_argument("summary")
    p.add_argument("--ref", required=True, action="append")
    p.add_argument("--revision", required=True)
    p.add_argument("--priority", default="normal")
    p.add_argument("--due")
    p = sp.add_parser("answer")
    p.add_argument("id")
    p.add_argument(
        "action", choices=["ignored", "later", "executing", "closed", "notified"]
    )
    p.add_argument("--revision", required=True)
    p.add_argument("--receipt", required=True)
    p.add_argument("--wake")
    p = sp.add_parser("review-index")
    p.add_argument("path", choices=INDEX)
    p.add_argument("--merged")
    p = sp.add_parser("read", help="按层读取主题、决定或参考页，默认只看现状")
    p.add_argument("page")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--history", action="store_true", help="版本、沿革与背景")
    mode.add_argument("--source", metavar="ID", help="只看指定引证及原件定位")
    p.add_argument("--offset", type=int, default=0)
    p.add_argument("--limit", type=int, default=600, help="每栏最多字符数 100–4000")
    sp.add_parser("handoff", help="从标准输入核对真实任务的证据与版本，不保存作答")
    p = sp.add_parser("quiz", help="核对项目显式启用的专项字段，默认只出题")
    p.add_argument("page")
    p.add_argument("--change", help="指定同页现行变化编号")
    p.add_argument(
        "--check", action="store_true", help="从标准输入核对 JSON 作答与引证"
    )
    p = sp.add_parser("people", help="按姓名、事项、角色、组织查项目分工")
    p.add_argument("query",nargs="?")
    for field in ("role","item","org"):
        p.add_argument("--"+field)
    p.add_argument("--contacts",action="store_true",help="显示已核实的私人联系方式")
    p = sp.add_parser("search")
    p.add_argument("--locate", action="store_true", help="只列匹配页及复核提示")
    p.add_argument("query")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--history", action="store_true", help="查全部历史原文")
    mode.add_argument("--as-of", metavar="TIME", help="只查指定时点有明确有效期的记录")
    p = sp.add_parser("dismiss-batch")
    p.add_argument("batch")
    p.add_argument("--receipt", required=True)
    p = sp.add_parser("apply-batch")
    p.add_argument("batch")
    p.add_argument("page")
    p.add_argument("source_id")
    a = parser.parse_args()
    if a.discovery_project is not None:
        require(a.review_project is None and a.cmd == "discover" and (a.due or a.record)
                and not a.apply, "巡检只能生成计划和登记发现结果")
    elif a.cmd == "discover":
        require(not a.due, "巡检必须指定固定项目编号")
    if a.review_project is not None:
        root = workspace_root(Path.cwd().resolve())
        review.authorize(root, config(root), a)
    if a.cmd in ["dispatch", "sync-all"]:
        return dispatch(a.cmd == "sync-all", getattr(a, "due", True))
    root = workspace_root(Path.cwd().resolve())
    c = config(root)
    if a.cmd == "scan":
        return commitments.scan(sys.stdin.read())
    if a.cmd == "versions":
        require(a.review_project is None, "定时复核不管理 Git 历史")
        return local_git.run(root, c, a)
    if a.cmd == "init":
        init(root, c)
        return "已初始化"
    if a.cmd == "check":
        if a.schedule:
            require(not any((a.automatic, a.due, a.page, a.report, a.full, a.project))
                    and c["maintenance"].get("cadence") == "weekly", "仅新项目可单独生成周计划")
            guard(root, c)
            project = c["project"]
            return dict(project=project, cwd=str(root), timezone=zone().key, schedule_created=False,
                        rrule=f"FREQ=WEEKLY;BYDAY=MO;BYHOUR={WIKI_HOUR};BYMINUTE=0;BYSECOND=0",
                        prompt=("使用 $project-wiki 仅做单项目本地自检。只在指定目录执行 "
                                'python3 -B "${CODEX_HOME:-$HOME/.codex}/skills/project-wiki/scripts/pw.py" '
                                f"check --automatic --due --project {project} 。"
                                "只报告检查范围、状态、待确认数量和故障类型。禁止升级、外查、发消息或业务写回。"))
        if a.project is not None:
            require(a.project == c["project"] and a.automatic and a.due and not (a.page or a.full or a.report)
                    and c["maintenance"].get("cadence") == "weekly", "自检项目或范围不符")
        return check(
            root,
            c,
            auto=a.automatic,
            due=a.due,
            report=a.report,
            scope=a.page,
            force_full=a.full,
        )
    if a.cmd == "sync":
        from intake import ingest

        return ingest(root, c, False)
    with database(
        root,
        c,
        a.cmd in ["put", "ask", "answer", "apply-batch", "dismiss-batch"]
        or (a.cmd in ("rehearsal", "benchmark") and a.check)
        or (a.cmd == "coverage" and (a.record or a.test))
        or (a.cmd == "profile" and a.action != "show")
        or (a.cmd == "discover" and (a.record or a.apply))
        or (a.cmd == "sources" and (a.record or a.refresh))
        or (a.cmd == "skills" and a.refresh)
        or (a.cmd == "skill" and a.action != "show")
        or (a.cmd == "review" and (a.queue or a.receipt is not None))
        or a.cmd == "receive"
        or (a.cmd == "tidy" and bool(a.queue or a.apply))
        or (a.cmd == "catalog" and bool(a.restore))
        or (a.cmd in ("moves", "relink") and a.apply)
        or (a.cmd == "produce" and a.apply)
        or (a.cmd == "vault" and bool(a.restore))
        or (a.cmd == "work" and (a.apply or a.record))
        or bool(getattr(a, "merged", None)),
    ) as db:
        if a.review_project is not None:
            review.authorize(root, c, a)
        if a.cmd == "review":
            require(not a.commitments_only or a.queue, "请配合 --queue 使用")
            require(
                not a.brief
                or not (a.review_project or a.queue or a.receipt is not None),
                "简报仅供普通对话只读查询",
            )
            result = review.review(root, c, db, a)
            return brief(result) if a.brief else result
        if a.cmd == "profile":
            return preferences.run(root,c,db,a)
        if a.cmd == "assess":
            from assessment import assess
            submission=json.load(sys.stdin) if a.check else None
            require(not a.check or isinstance(submission,dict),"请提供认知作答对象")
            return assess(root,c,db,submission)
        if a.cmd == "skill":
            return skill_flow.run(root, c, db, a)
        if a.cmd == "skills":
            if a.refresh:
                require(not a.query, "重建索引不能限定查询范围")
                result = audit(root, c, db, "write", True)
                return {k: result[k] for k in ("applied", "issues", "errors")}
            return project_skills.lookup(project_skills.inspect(root, db), a.query)
        if a.cmd == "discover":
            return discovery.run(root, c, db, a)
        if a.cmd == "sources":
            if a.refresh:
                require(not (a.query or a.page), "重建索引不能限定查询范围")
                result = audit(root, c, db, "write", True)
                return {k: result[k] for k in ("applied", "issues", "errors")}
            return source_index.run(root, c, db, a)
        if a.cmd in ["register", "archive"]:
            return register(root, c, getattr(a, "target", False), a.cmd == "archive")
        if a.cmd in ("status", "brief"):
            skills = project_skills.inspect(root, db)
            if a.cmd == "brief":
                from briefing import opening

                return opening(root, c, db, skills, project_skills.questions(db, skills))
            tracked = {}
            result = status(root, c, db, skills, tracked=tracked)
            try:
                result["upgrade"] = upgrade.migrate(root, c, a.upgrade)
            except Exception as exc:
                if a.upgrade:
                    raise
                result["upgrade"] = {"error": str(exc)[:240]}
            result["git"] = local_git.optional(local_git.inspect, root, c)
            if a.brief and a.upgrade:
                from briefing import opening

                try:
                    result["opening"] = opening(
                        root, c, db, skills, result["questions"], tracked, result["work"]
                    )
                except Exception as exc:
                    # A broken knowledge page must not hide upgrade or Git diagnostics.
                    result["opening"] = {"error": type(exc).__name__}
            return brief(result) if a.brief else result
        if a.cmd == "batches":
            return [
                dict(r)
                for r in db.execute("select * from batches where state='pending'")
            ]
        if a.cmd == "questions":
            return project_skills.questions(db, project_skills.inspect(root, db))
        if a.cmd == "history":
            return [
                dict(r)
                for r in db.execute("select * from runs order by id desc limit 10")
            ]
        if a.cmd == "rehearsal":
            import rehearsal

            if not a.check:
                return rehearsal.run(root, c, db)
            payload = json.load(sys.stdin)
            require(isinstance(payload, dict), "请提供续办答案")
            return rehearsal.run(root, c, db, payload)
        if a.cmd == "benchmark":
            import benchmark

            payload = json.load(sys.stdin) if a.check else None
            require(not a.check or isinstance(payload, dict), "请提供对话答案")
            return benchmark.run(root, db, payload)
        if a.cmd == "coverage":
            import intake_review
            import scope_plan

            if a.plan:
                return scope_plan.draft(intake_review.load_state(db), a.plan)
            if a.expand is not None:
                return scope_plan.expand(intake_review.load_state(db), a.expand)
            if a.next:
                require(1 <= a.limit <= 500, "每批 1 到 500 项")
                return scope_plan.progress(intake_review.load_state(db), a.limit, a.offset)

            payload = json.load(sys.stdin) if a.record or a.test else {}
            require(isinstance(payload, dict), "请提供接手记录对象")
            return intake_review.run(root, db, payload if a.record else None,
                                     payload if a.test else None, a.show, a.offset, a.limit)
        if a.cmd == "readiness":
            from readiness import inspect

            return inspect(root, c, db, a.full)
        if a.cmd == "takeover":
            from takeover import queue

            tracked, states = {}, {}
            _, work = work_plan(root, c, db, tracked=tracked, states=states)
            result = queue(root, work, tracked, a.limit, a.offset, a.blocked, a.uncited)
            import catalog

            catalog.hints(result["batch"], states, db)
            return result
        if a.cmd in ("storage", "tidy"):
            import storage

            if a.cmd == "tidy":
                return storage.tidy(root, c, db, a)
            return storage.stats(root, c, db, a)
        if a.cmd in ("catalog", "relink", "moves"):
            import catalog

            if a.cmd == "moves":
                return catalog.moves(root, c, db, a.apply)
            if a.cmd == "relink":
                return catalog.relink(root, c, db, a)
            return catalog.lookup(root, c, db, a)
        if a.cmd in ("receive", "produce"):
            import outputs

            return getattr(outputs, a.cmd)(root, c, db, a, json.load(sys.stdin))
        if a.cmd == "vault":
            require(bool(a.restore) == bool(a.to), "恢复需同时提供 --restore 和 --to")
            if a.restore:
                return vault.restore(root, a.restore, a.to)
            tracked, history = {}, {}
            work_plan(root, c, db, tracked=tracked, history=history)
            return vault.inventory(root, tracked, history, verify=a.verify, detail=True)
        if a.cmd == "work":
            if a.apply or a.record:
                entries = json.load(sys.stdin) if a.record else []
                require(
                    isinstance(entries, list) and (entries or not a.record),
                    "需要非空成果记录列表",
                )
                return audit(root, c, db, "work", True, entries=entries)
            _, result = work_plan(root, c, db)
            if a.verify:
                require(
                    a.expected and a.item and a.stage,
                    "核对需要 --expected、--item 和 --stage",
                )
                version = next(
                    (
                        v
                        for v in result["versions"]
                        if v["path"] == a.verify
                        and v["stage"] == a.stage
                        and v["item"] == a.item
                        and v["sha256"] == a.expected
                        and v["available"]
                    ),
                    None,
                )
                require(
                    version
                    and deliverables.signature(within(root, a.verify)) == a.expected,
                    "文件与登记的指定状态版本不一致或缺少依据",
                )
                return {"verified": version, "pending": result["pending"]}
            return result
        if a.cmd == "put":
            return put(root, c, db, a)
        if a.cmd == "ask":
            return ask(db, a.key, a.summary, a.ref, a.revision, a.priority, a.due)
        if a.cmd == "answer":
            answer(db, a.id, a.revision, a.action, a.receipt, a.wake)
            return project_skills.questions(db, project_skills.inspect(root, db))
        if a.cmd == "dismiss-batch":
            from intake import advance

            row = review.check_batch(
                root, c, db, a.batch, a.review_project is not None, current=False
            )
            require(row and a.receipt.strip(), "需待处理批次及核对依据")
            db.execute(
                "update batches set state='dismissed',receipt=? where id=?",
                (js([now(), a.receipt]), a.batch),
            )
            advance(db, row["source"])
            return "已记录排除依据"
        if a.cmd == "apply-batch":
            from intake import receipt

            return receipt(
                root, c, db, a.batch, a.page, a.source_id, a.review_project is not None
            )
        if a.cmd == "review-index":
            p = within(root, "knowledge/" + a.path)
            current = p.read_text()
            sig = fp(p)
            prev = meta(db, "index:" + a.path, "")
            if a.merged:
                require(sig == a.merged, "索引已变化")
                save(db, "index:" + a.path, current)
                db.execute(
                    "insert into events(at,action,note) values(?,?,?)",
                    (now(), "index-merged", js([a.path, prev, current])),
                )
            return {
                "hash": sig,
                "diff": list(unified_diff(prev.splitlines(), current.splitlines())),
            }
        if a.cmd == "read":
            from briefing import read

            return read(root, c["project"], a)
        if a.cmd == "handoff":
            from briefing import handoff

            require(a.review_project is None, "定时复核不执行任务验收")
            return handoff(root, c["project"], json.load(sys.stdin))
        if a.cmd == "quiz":
            from readiness import quiz

            submission = json.load(sys.stdin) if a.check else None
            require(
                not a.check or isinstance(submission, dict), "核对答案须输入 JSON 对象"
            )
            return quiz(root, c["project"], a.page, submission, a.change)
        if a.cmd == "people":
            return directory.lookup(root,c,a)
        if a.cmd == "search":
            return search(root, c["project"], a.query, a.history, a.as_of, locate=a.locate)


if __name__ == "__main__":
    try:
        result = cli()
        print(js(result))
        if (
            isinstance(result, dict)
            and (result.get("errors") or result.get("matched") is False)
            or isinstance(result, list)
            and any(isinstance(r, dict) and r.get("status") == "failed" for r in result)
        ):
            sys.exit(1)
    except Exception as exc:
        print(
            js({"error": type(exc).__name__, "detail": str(exc)[:240]}), file=sys.stderr
        )
        sys.exit(2)
