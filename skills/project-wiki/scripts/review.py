"""Evidence for a project-local Agent review. No external calls or automatic approvals."""

from collections import defaultdict
from changes import fact_phase
import project_skills
import commitments
import insights
import directory
import discovery
from core import (
    HOME,
    ask,
    binding,
    config,
    date,
    due_order,
    urgency,
    digest,
    guard,
    js,
    json,
    meta,
    now,
    Path,
    require,
    save,
    timedelta,
    within,
)
from audit import collect, evidence_key, RESERVED, validate, work_plan
from deliverables import signature
from lifecycle import phase
from quality import understanding


def source_key(src):
    return digest(js(src).encode())


def sources(c, automatic):
    if not c["sync"]["enabled"]:
        return {}
    active = c["seed_sources"]
    allowed = c.get("review", {}).get("sources", []) if automatic else active
    return {source_key(s): s for s in allowed if s in active}


def scope_info(root, c, src):
    local = src["kind"] == "files"
    alias = src["root_ref" if local else "account_ref"]
    file = HOME / ("folders.json" if local else "channels.json")
    auth = json.loads(file.read_text())[c["project"]][alias]
    if local:
        p = Path(auth["path"])
        require(
            p.resolve() == p
            and p.is_dir()
            and binding(p) == auth
            and root != p
            and root not in p.parents
            and p not in root.parents,
            "目录有变化",
        )
        return {"directory": str(p)}
    require(auth["kind"] == src["kind"], "来源有变化")
    return {k: auth[k] for k in ("account", "scope", "profile", "cloud") if k in auth}


def authorize(root, c, a):
    require(a.review_project == c["project"], "定时复核目标不符")
    guard(root, c, "review")
    write = a.cmd != "review" or a.queue or a.receipt is not None
    require(
        a.cmd in ("review", "ask", "put", "apply-batch", "dismiss-batch"),
        "项目复核不允许此操作",
    )
    require(not write or c["review"]["mode"] == "safe", "项目复核仅报告")
    if a.cmd == "put":
        require(not a.authorization, "后台不能代替本人确认")


def check_batch(root, c, db, batch, automatic, *, current=True):
    row = db.execute(
        "select * from batches where id=? and state='pending'", (batch,)
    ).fetchone()
    require(row, "无此待处理项")
    if row["source"].startswith("patrol:"):
        guard(root, c, "review")
        require(c["review"]["mode"] == "safe", "巡检来源未获写回权限")
        discovery.grant(db, discovery.guard(root, c, db, c["project"]), row)
        return row
    guard(root, c, "sync")
    src = sources(c, automatic).get(row["source"])
    require(src, "来源不在授权范围")
    info = scope_info(root, c, src)
    if current:
        origin = db.execute(
            "select inventory,error from sources where id=?", (row["source"],)
        ).fetchone()
        loc = json.loads(row["locator"])
        name = loc.get("file", loc.get("file_token", loc.get("message_id")))
        require(
            origin
            and not origin["error"]
            and json.loads(origin["inventory"]).get(name) == row["hash"],
            "来源已更新或读取失败，请核实最新版本",
        )
        if "file" in loc:
            require(
                signature(within(Path(info["directory"]), name)) == row["hash"],
                "文件已变化，请重新同步",
            )
    return row


def analyze(root, c, skills, *, stamp=None, on_page=None, delta=False):
    files, errors = collect(within(root, "knowledge"))
    stamp = stamp or date(now())
    tasks, gaps, observations, facts = [], [], defaultdict(dict), defaultdict(dict)
    roles, active = set(), set()
    skill_cases, signals, deliveries = (
        defaultdict(dict),
        defaultdict(dict),
        defaultdict(dict),
    )
    pages, links = {}, defaultdict(set)
    for n, p in sorted(files.items()):
        if p.suffix != ".md" or p.name in RESERVED:
            continue
        try:
            d, body = validate(n, p.read_text())
            require(
                d.get("x-pw-scope", {}).get("project", c["project"]) == c["project"],
                "项目不符",
            )
            if phase(d, stamp) not in ("historical", "expired", "future"):
                if on_page:
                    on_page(n, d, body)
                pages[n] = d
        except (KeyError, ValueError, TypeError, AttributeError, OSError) as e:
            errors.append(n + " " + type(e).__name__)
    if not pages.get("project.md", {}).get("sources"):
        gaps.append({"page": "project.md", "reason": "缺少已引证的项目背景"})
    for n, d in pages.items():
        scope = d.get("x-pw-scope", {})
        by_id = {s["id"]: s for s in d["sources"]}
        for s in by_id.values():
            if s.get("x-pw-batch"):
                links[s["x-pw-batch"]].add(n)
        if delta and d["type"] != "Task":
            continue
        state_now = phase(d, stamp)
        if state_now == "pending":
            gaps.append({"page": n, "reason": "业务适用范围待核实"})
            continue
        if state_now == "stale":
            gaps.append({"page": n, "reason": "已到复核时间"})
        if d["type"] == "Person":
            current = directory.roles(d,stamp)
            if not current:
                gaps.append({"page": n, "reason": "尚无有效分工，请确认是否已有接替人"})
            for role in current:
                roles.add(role["scope"])
                if (
                    role.get("observed_at")
                    and not role.get("valid_from")
                    and stamp - date(role["observed_at"]) >= timedelta(days=60)
                ):
                    gaps.append(
                        {
                            "page": n,
                            "reason": "单次分工记录已满 60 天，使用前核实",
                            "scope": role["scope"],
                        }
                    )
        if d["type"] == "Task":
            state = d["x-pw-state"]
            due = insights.first_due(d)
            if state in ("done", "cancelled"):
                src = by_id[d["x-pw-result-source"]]
                if (
                    not src.get("x-pw-event")
                    or len({evidence_key(s) for s in by_id.values()}) < 2
                ):
                    gaps.append(
                        {"page": n, "reason": "历史结项缺少独立结果或事件类型，请复核"}
                    )
            else:
                tasks.append(
                    dict(
                        page=n,
                        title=d["title"],
                        state=state,
                        owner=d["x-pw-owner"],
                        due=due,
                        urgency=urgency(due, stamp),
                        next=d.get("x-pw-next"),
                        condition=d["x-pw-done-when"],
                        scope=scope,
                    )
                )
                if not d.get("x-pw-next"):
                    gaps.append({"page": n, "reason": "缺少下一步"})
        if delta or (state_now != "active" and not d.get("x-pw-work")):
            continue
        for i, fact in enumerate(d.get("x-pw-facts", [])):
            if fact_phase(d, fact, stamp) != "active":
                continue
            key = (scope.get("item"), scope.get("round"), fact["key"])
            facts[key][n + "#" + fact["source_id"] + ":" + str(i)] = fact["value"]
        for obs in d.get("x-pw-observations", []):
            sid = obs["source_id"]
            token = obs["key"].strip().casefold()
            evidence = evidence_key(by_id[sid])
            if obs["kind"] == "skill":
                token = project_skills.key(token)
                signal = obs.get("signal", "ordinary")
                if signal == "exception":
                    continue
                # Copies of an observation are not independent tasks.
                matter = obs.get("case", scope.get("item"))
                if matter:
                    skill_cases[token].setdefault(
                        evidence, project_skills.key(str(matter))
                    )
                if signal in ("requested", "complex"):
                    signals[token][signal] = obs.get("reason", obs["value"])
            observations[obs["kind"], token][evidence] = (n + "#" + sid, obs["value"])
        if d["type"] == "Preference":
            active.add(
                ("preference", d.get("x-pw-pattern", d["title"]).strip().casefold())
            )
        # Independent deliveries count once per matter, irrespective of versions.
        work = d.get("x-pw-work", {})
        for event in work.get("events", []):
            if event["stage"] == "working" and "待核实" not in js(event):
                name = project_skills.key(event["item"])
                deliveries[name][n] = (n, event["item"])
    # An observation and its output may document the very same operation.
    # Use the stronger evidence set, never sum the two.
    for name, work_rows in deliveries.items():
        if (
            not signals[name]
            and len(set(skill_cases[name].values())) < 2
            and len(work_rows) > len(observations["skill", name])
        ):
            observations["skill", name] = work_rows
    tasks.sort(key=lambda t: due_order(t["due"]).timestamp() if t["due"] else float("inf"))
    if delta:
        return tasks, gaps, [], errors, links, {}
    for t in tasks:
        item = t["scope"].get("item")
        if item and item not in roles:
            gaps.append(
                {"page": t["page"], "reason": "事项未匹配到当前分工", "item": item}
            )
    for (item, epoch, key), values in facts.items():
        if len(set(values.values())) > 1:
            gaps.append(
                dict(
                    reason="同一范围存在不同记录，核实版本与适用条件",
                    item=item,
                    round=epoch,
                    key=key,
                    evidence=values,
                )
            )
    candidates = []
    for (kind, key), rows in sorted(observations.items()):
        reason = "三次独立记录"
        if kind == "skill":
            if key in skills:
                continue
            if "requested" in signals[key]:
                reason = "本人明确要求"
            elif "complex" in signals[key]:
                reason = "复杂流程 · " + signals[key]["complex"]
            elif len(set(skill_cases[key].values())) >= 2:
                reason = "两个独立事项"
            elif len(rows) < 3:
                continue
        elif len(rows) < 3 or (kind, key) in active:
            continue
        refs, values = zip(*rows.values())
        candidates.append(
            dict(
                kind=kind,
                key=key,
                count=len(rows),
                reason=reason,
                refs=sorted(refs),
                examples=sorted(set(values)),
            )
        )
    return tasks, gaps, candidates, errors, links, understanding(pages.get("project.md", {}))


def review(root, c, db, a):
    auto = a.review_project is not None
    delta = getattr(a, "delta", False)
    require(not delta or (auto and not a.queue), "增量仅限定时复核，不批量排队")
    view = None if delta else project_skills.inspect(root, db)
    skills = set() if delta else project_skills.known(view)
    promises = commitments.Review()
    snapshot = insights.Snapshot(date(now()))

    def observe(name, d, body):
        promises.collect(name, d, body)
        if not auto:
            snapshot.observe(name, d, body)

    tasks, gaps, candidates, errors, links, context = analyze(
        root, c, skills, on_page=observe, delta=delta
    )
    if not delta:
        _, work = work_plan(root, c, db)
    scopes, batches = {}, []
    blocked = 0
    related = defaultdict(set)
    for key, pages in links.items():
        previous = db.execute(
            "select source,locator from batches where id=?", (key,)
        ).fetchone()
        if previous:
            related[previous["source"], previous["locator"]].update(pages)
    if sources(c, auto):
        guard(root, c, "sync")
    for key, src in sources(c, auto).items():
        try:
            info = scope_info(root, c, src)
        except (OSError, KeyError, ValueError, TypeError) as exc:
            errors.append("绑定失效 " + key[:12] + " " + type(exc).__name__)
            continue
        row = db.execute(
            "select fetched,applied,error from sources where id=?", (key,)
        ).fetchone()
        scopes[key] = {**src, **info, "coverage": dict(row) if row else None}
        if not row or row["error"]:
            count = db.execute(
                "select count(*) from batches where source=? and state='pending'",
                (key,),
            ).fetchone()[0]
            scopes[key]["blocked"] = count
            blocked += count
            continue
        for row in db.execute(
            "select id,at,locator,hash from batches where source=? and state='pending' order by at,id",
            (key,),
        ):
            batches.append(
                dict(row)
                | {
                    "source": key,
                    "locator": json.loads(row["locator"]),
                    "related_pages": sorted(related[key, row["locator"]]),
                }
            )
    if c.get("review", {}).get("enabled") and meta(db, discovery.POLICY, {}):
        guard(root, c, "review")
        policy = discovery.guard(root, c, db, c["project"])
        for row in db.execute("select * from batches where source glob 'patrol:*' and state='pending'"):
            key = row["source"]
            try:
                scopes[key] = discovery.grant(db, policy, row)
            except ValueError as exc:
                errors.append(str(exc))
                blocked += 1
                continue
            batches.append(dict(id=row["id"], at=row["at"], hash=row["hash"], source=key,
                                locator=json.loads(row["locator"]),
                                related_pages=sorted(related[key, row["locator"]])))
    batches.sort(key=lambda b: (not b["related_pages"], b["at"], b["id"]))
    require(a.offset >= 0, "偏移不能为负")
    end = a.offset + 50
    visible = {b["source"] for b in batches[a.offset:end]}
    scopes = {k: v for k, v in scopes.items() if not k.startswith("patrol:") or k in visible}
    if a.queue or a.receipt is not None:
        require(config(root) == c and not errors, "请先核对复核范围与异常")
        if auto:
            authorize(root, c, a)
    actions = promises.proposals(db, gaps, a.queue, allow_close=not auto)
    if a.receipt is not None:
        require(a.receipt.strip(), "需要复核依据及未查范围")
        save(
            db,
            "last_review",
            {
                "at": now(),
                "receipt": a.receipt,
                "pending": len(batches) + blocked,
                "blocked": blocked,
                "automatic": auto,
            },
        )
    if delta:
        urgent = {"今日到期", "已到期", "48小时内"}
        page = batches[a.offset:end]
        affected = {n for batch in page for n in batch["related_pages"]}
        due = [t for t in tasks if t["urgency"] in urgent or t["page"] in affected]
        reminders = [r for r in actions if r["urgency"] in urgent]
        return dict(
            project=c["project"], mode=c["review"]["mode"], scopes=scopes,
            sync_enabled=c["sync"]["enabled"], errors=errors,
            pending_batches=len(batches) + blocked, blocked_batches=blocked,
            next_offset=end if end < len(batches) else None, batches=page,
            tasks=due, commitments=reminders,
            has_work=bool(page or due or reminders or errors or blocked),
        )
    proposals = []
    # Retain decisions made before separators in pattern keys were normalized.
    previous_skills = {
        project_skills.key(row["identity"].split("/", 2)[2]): row["identity"]
        for row in db.execute(
            "select identity from questions where identity like 'learn/skill/%' order by id"
        )
    }
    for item in candidates:
        identity = "learn/" + item["kind"] + "/" + item["key"]
        revision = digest(js(item["examples"]).encode())[:16]
        if item["kind"] == "skill":
            identity = previous_skills.get(item["key"], identity)
            revision = digest(identity.encode())[:16]
        old = db.execute(
            "select state,revision from questions where identity=?", (identity,)
        ).fetchone()
        if (
            old
            and (item["kind"] == "skill" or old["revision"] == revision)
            and old["state"] in ("closed", "ignored", "later")
        ):
            continue
        proposals.append(item)
        if a.queue and not a.commitments_only:
            prompt = (
                "是否将重复做法作为项目偏好？"
                if item["kind"] == "preference"
                else "是否草拟项目技能（" + item["reason"][:80] + "）？"
            )
            item["question"] = ask(
                db,
                identity,
                prompt + " / ".join(item["examples"])[:180],
                item["refs"],
                revision,
            )
    return dict(
        project=c["project"],
        mode=(
            c["review"]["mode"]
            if auto
            else "preview" if not a.queue and not a.receipt else "manual"
        ),
        scopes=scopes,
        sync_enabled=c["sync"]["enabled"],
        pending_batches=len(batches) + blocked,
        blocked_batches=blocked,
        next_offset=end if end < len(batches) else None,
        batches=batches[a.offset : end],
        tasks=tasks,
        gaps=gaps,
        understanding=context,
        candidates=proposals,
        commitments=actions,
        followup_leads=snapshot.leads,
        milestones=snapshot.nodes,
        priorities=snapshot.priorities(tasks),
        contact_gaps=snapshot.contacts,
        contact_table_rows=snapshot.table_contacts,
        terminology=snapshot.aliases,
        questions=project_skills.questions(db, view),
        work=work,
        last_review=meta(db, "last_review"),
        errors=errors,
    )


def verify_revision(src, row):
    loc = json.loads(row["locator"])
    field = "x-pw-sha256" if "file" in loc else "x-pw-revision"
    require(
        src.get(field) == row["hash"] and row["hash"] != "removed",
        "来源版本不符或原件已删除",
    )


def check_write(root, c, db, d, prev):
    require(
        d["type"] in ("Project", "Topic", "Decision", "Person", "Reference", "Task")
        and d["x-pw-audience"] == "private"
        and (prev is not None or d["type"] != "Task")
        and (not prev or prev["x-pw-audience"] == "private"),
        "定时复核仅写私人知识，不能新增任务或改偏好",
    )
    if d["type"] == "Task":
        require(
            d["status"] == prev["status"]
            and d.get("x-pw-scope") == prev.get("x-pw-scope")
            and d["title"] == prev["title"],
            "定时复核不能替换或归档任务",
        )
    for src in d["sources"]:
        if src in (prev or {}).get("sources", []):
            continue
        require(
            "x-pw-profile" not in src and "x-pw-confirm" not in src,
            "后台不能确认偏好或承诺",
        )
        require("x-pw-skill-revision" not in src, "定时复核不能添加技能确认")
        if src.get("x-pw-batch"):
            batch = check_batch(root, c, db, src["x-pw-batch"], True)
            verify_revision(src, batch)
        else:
            require(
                src["resource"].startswith("/")
                and not src["resource"].startswith("//")
                and within(root, "knowledge/" + src["resource"][1:]).is_file(),
                "后台证据须引用包内原件或获准批次",
            )
