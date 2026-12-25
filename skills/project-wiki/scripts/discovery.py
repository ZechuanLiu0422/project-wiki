"""Private source pointers and bounded search jobs. The Agent operates the connectors."""
import json
import re
import sys
from collections import Counter
from datetime import timedelta
from uuid import uuid4

from core import (binding, config, date, digest, js, meta, now, register, registered,
                  registry, require, save, zone, wiki_slot, WIKI_HOUR)

POLICY = "discovery_policy"
ROW = "discovery_source:"
RUN = "discovery_check:"
KINDS = ("chat", "private", "meeting", "minutes", "doc", "mail", "file", "other")
STATES = ("confirmed", "candidate", "blocked", "excluded")
METHODS = ("terms", "context", "links")


def key(data):
    return digest(js(data).encode())


def text(value, size=160):
    require(isinstance(value, str) and value.strip() == value and value
            and len(value) <= size and value.isprintable() and "://" not in value
            and not re.search(r"(?i)bearer |(password|access_token|secret|signature)=", value),
            "只填简短标识或说明，不保存正文、网址或凭据")
    return value


def words(items):
    require(isinstance(items, list) and len(items) <= 32, "请提供最多 32 个新检索词")
    return list(dict.fromkeys(text(i, 80) for i in items))


def rows(db, prefix=ROW):
    for raw, in db.execute("select v from meta where k glob ?", (prefix + "*",)):
        yield json.loads(raw)


def summary(db):
    policy = meta(db, POLICY, {})
    counts = Counter(r["state"] for r in rows(db))
    checks = list(rows(db, RUN))
    return dict(enabled=bool(policy), counts=dict(counts), total=sum(counts.values()),
                pending=sum(bool(r.get("pending")) for r in checks),
                blocked=sum(bool(r.get("error")) for r in checks),
                last_completed=max((r["finished"] for r in checks if r.get("finished")), default=None))


def lookup(db, query="", state=None, offset=0, limit=20):
    require(0 <= offset and 1 <= limit <= 100, "来源分页范围无效")
    terms = query.casefold().split()
    result = []
    for item in rows(db):
        if (state and item["state"] != state) or (not state and item["state"] == "excluded"):
            continue
        haystack = " ".join([item[k] for k in ("id", "label", "account", "scope", "reason")]
                             + item["topics"] + item["terms"]).casefold()
        if all(t in haystack for t in terms):
            result.append(item)
    result.sort(key=lambda r: (STATES.index(r["state"]), r["id"]))
    end = offset + limit
    return dict(total=len(result), items=result[offset:end],
                next_offset=end if end < len(result) else None, external_queries=0)


def upsert(db, project, item, stamp, area=None, policy=None):
    fields = {"kind", "account", "scope", "label", "locator", "reason", "state", "topics"}
    require(isinstance(item, dict) and fields <= item.keys()
            and item.keys() <= fields | {"terms", "version", "reading", "signal", "expected"},
            "来源字段不完整或多余")
    kind, account, scope = item["kind"], text(item["account"]), text(item["scope"], 512)
    state = item["state"]
    require(kind in KINDS and state in STATES, "无效来源类型或状态")
    if area:
        require((kind, account) == (area["kind"], area["account"])
                and state != "excluded" and "reading" not in item and "expected" not in item,
                "巡检越界或试图改动阅读进度")
    signal = item.get("signal", "weak")
    require(signal in ("identifier", "link", "content", "weak"), "未知关联依据")
    require(state != "confirmed" or signal != "weak", "仅凭人名、标题或时间不能确认项目归属")
    topics = words(item["topics"])
    require(topics, "请标出关联事项")
    terms = words(item.get("terms", []))
    require(not terms or state == "confirmed", "只有已确认来源可提供回查词")
    sid = key([project, kind, account, scope])[:24]
    slot = ROW + sid
    old = meta(db, slot, {})
    if area and old.get("state") == "excluded":
        return sid, "skipped"
    if not area:
        require(item.get("expected") == old.get("revision"), "请先核对来源版本")
    if area and old.get("state") == "confirmed" and state != "confirmed":
        return sid, "kept"
    version = text(item["version"]) if "version" in item else old.get("version")
    changed = old and (version != old["version"] or item["locator"] != old["locator"])
    reading = item.get("reading", "unread" if changed else old.get("reading", "unread"))
    require(reading in ("unread", "partial", "read"), "无效阅读状态")
    row = dict(id=sid, kind=kind, account=account, scope=scope, state=state,
               label=text(item["label"]), locator=text(item["locator"], 512),
               reason=text(item["reason"], 240), signal=signal, version=version,
               reading=reading, first_seen=old.get("first_seen", stamp), last_seen=stamp,
               topics=topics, terms=terms)
    if policy and area.get("auto_update") and state == "confirmed" and version:
        event, _ = event_key(policy, area, row)
        if db.execute("select 1 from batches where id=?", (event,)).fetchone():
            return sid, "duplicate"
    if changed:
        save(db, "discovery_history:" + key([sid, old["revision"]]), old)
    if area:
        row["topics"] = list(dict.fromkeys(topics + old.get("topics", [])))
        row["terms"] = list(dict.fromkeys(terms + old.get("terms", [])))
    if not changed and state == "confirmed" and old.get("grant_generation"):
        row.update(grant_generation=old["grant_generation"], grant_area=old["grant_area"])
    if state == "confirmed":
        row["verified_at"] = stamp
    row["revision"] = key(row)[:24]
    save(db, slot, row)
    return sid, "updated" if old else "new"


def configure(root, c, db, args):
    policy = {}
    if args.configure:
        data = json.load(sys.stdin)
        require(isinstance(data, dict) and set(data) == {"basis", "areas"}
                and isinstance(data["areas"], list) and data["areas"], "需列明定时授权和范围")
        policy = dict(basis=text(data["basis"], 300), areas={}, binding=binding(root),
                      generation=uuid4().hex)
        for area in data["areas"]:
            require(isinstance(area, dict) and set(area) - {"learn_from", "auto_update"} ==
                    {"name", "kind", "account", "boundary", "since", "terms", "learn"},
                    "请完整指定各类来源的检索边界")
            name = text(area["name"], 80)
            require(name not in policy["areas"] and area["kind"] in KINDS
                    and type(area["learn"]) is bool, "范围重复或类型无效")
            require(area["kind"] != "private" or not area["learn"],
                    "私聊只用单独授权的检索词")
            require(type(area.get("auto_update", False)) is bool, "自动接入须明确授权")
            text(area["account"])
            text(area["boundary"], 300)
            require("T" in area["since"] and date(area["since"]) < date(now())
                    and words(area["terms"]), "需历史起点和有效检索词")
            policy["areas"][name] = area
        for area in policy["areas"].values():
            for source in words(area.get("learn_from", [])):
                origin = policy["areas"].get(source)
                require(origin and origin["kind"] != "private" and area["learn"]
                        and area["kind"] != "private", "回查词只能来自已授权的非私聊范围")
    prior = meta(db, POLICY, {})
    if policy and all(policy[k] == prior.get(k) for k in ("basis", "areas", "binding")):
        policy = prior
    if args.apply and (policy or prior):
        # The machine registry holds only the grant fingerprint, never account or terms.
        register(root, c, False, patrol=key(policy) if policy else "")
        save(db, POLICY, policy)
        if prior != policy:
            db.execute("delete from meta where k glob ?", (RUN + "*",))
            db.execute("update batches set state='revoked' where source glob 'patrol:*' and state='pending'")
    return dict(project=c["project"], enabled=bool(policy), applied=args.apply,
                areas=policy.get("areas", {}), schedule_created=False)


def guard(root, c, db, project):
    policy = meta(db, POLICY, {})
    require(project == c["project"] and config(root) == c and policy
            and policy["binding"] == binding(root) and registered(root, c)
            and registry()[project].get("patrol") == key(policy),
            "项目、位置或来源巡检授权不匹配，停止外查")
    # Use the workspace schedule without changing existing signed grants.
    return dict(policy, weekly_calendar=c["maintenance"].get("cadence") == "weekly")


def schedule(root, c, policy):
    project = c["project"]
    hour = WIKI_HOUR if c["maintenance"].get("cadence") == "weekly" else 9
    return dict(project=project, cwd=str(root), timezone=zone().key,
                rrule=f"FREQ=DAILY;BYHOUR={hour};BYMINUTE=0;BYSECOND=0",
                prompt=(f"使用 $project-wiki 执行单项目来源巡检，固定项目编号 {project}。"
                        "先读 references/patrol.md 的定时执行章节，只在指定目录运行 "
                        'python3 -B "${CODEX_HOME:-$HOME/.codex}/skills/project-wiki/scripts/pw.py" '
                        f"--discovery-project {project} discover --due 。按返回计划使用获准工具查新和补漏，"
                        "按页回存和复查。无任务不外查，身份或范围异常停止。只登记来源，不写业务知识、不发送。"),
                generation=policy["generation"], schedule_created=False)


def jobs(db, policy, stamp):
    """Same cursor and frozen bounds survive partial pages and missed schedules."""
    # Fix each day's upper bound, including when a connector crosses an hour boundary.
    calendar = policy.get("weekly_calendar")
    if calendar:
        end = wiki_slot(stamp)
    else:
        local = date(stamp).astimezone(zone())
        end = local.replace(hour=9 if local.hour >= 9 else 0, minute=0, second=0, microsecond=0)
    learned = {}
    if any(a["learn"] for a in policy["areas"].values()):
        for row in rows(db):
            if row["state"] == "confirmed" and row["kind"] != "private":
                learned.setdefault((row["account"], row["kind"]), set()).update(row["terms"])
    result = []
    tracked = {}
    if any(a.get("auto_update") for a in policy["areas"].values()):
        for row in rows(db):
            if row.get("grant_generation") == policy["generation"] and row["state"] == "confirmed":
                tracked.setdefault(row["grant_area"], set()).add(row["scope"].split("/", 1)[0])
    for name, area in policy["areas"].items():
        start = date(area["since"])
        for mode in ("daily", "weekly"):
            slot = RUN + key([name, mode])
            prev = meta(db, slot, {})
            if "pending" in prev:
                job = prev["pending"]
            else:
                if prev.get("finished"):
                    finished = date(prev["finished"]).astimezone(zone())
                    if calendar:
                        if finished >= wiki_slot(stamp, weekly=mode == "weekly"):
                            continue
                    elif (end.date() - finished.date()).days < (1 if mode == "daily" else 7):
                        continue
                if mode == "daily":
                    last = date(prev["through"]) if prev.get("through") else end - timedelta(days=1)
                    low = max(start, last - timedelta(hours=12))
                    high = min(end, low + timedelta(days=28))
                else:
                    high = date(prev["backfill"]) if prev.get("backfill") else end
                    low = max(start, high - timedelta(days=28))
                if high <= low:
                    continue
                terms = list(area["terms"])
                if area["learn"] and area["kind"] != "private":
                    allowed = { (area["account"], kind) for kind in KINDS if kind != "private" }
                    for source in area.get("learn_from", []):
                        other = policy["areas"][source]
                        allowed.add((other["account"], other["kind"]))
                    extra = {term for source in allowed for term in learned.get(source, ())}
                    terms = list(dict.fromkeys(terms + sorted(extra)))
                job = dict(area=name, mode=mode, start=low.isoformat(), end=high.isoformat(),
                           terms=terms, cursor=None, methods=list(METHODS))
            result.append(dict(job, account=area["account"], kind=area["kind"],
                               boundary=area["boundary"], auto_update=area.get("auto_update", False),
                               tracked=sorted(tracked.get(name, ())), error=prev.get("error"),
                               expected=key([policy["generation"], job, prev])))
    return result


def receipt(db, policy, stamp, payload):
    require(set(payload) == {"expected", "items", "count", "result", "next", "detail", "methods"},
            "请逐页提交巡检结果")
    job = next((j for j in jobs(db, policy, stamp) if j["expected"] == payload["expected"]), None)
    require(job, "来源范围、检索词或分页已变化，重新获取计划")
    area = policy["areas"][job["area"]]
    slot = RUN + key([job["area"], job["mode"]])
    old = meta(db, slot, {})
    status = payload["result"]
    count = payload["count"]
    require(status in ("more", "complete", "blocked") and type(count) is int
            and count >= len(payload["items"]), "请核对原始命中数量和分页状态")
    detail = text(payload["detail"], 240)
    methods = payload["methods"]
    require(isinstance(methods, list) and set(methods) <= set(METHODS), "未知查找方式")
    nxt = payload["next"]
    updated = dict(old, at=stamp, area=job["area"], mode=job["mode"], detail=detail,
                   hits=old.get("hits", 0) + count, revision=uuid4().hex)
    if status == "complete":
        require(nxt is None and set(methods) == set(METHODS),
                "需核完关键词、非标题线索、关联入口及全部分页")
        for k in ("pending", "error", "seen"):
            updated.pop(k, None)
        updated["through"] = job["end"]
        if job["mode"] == "weekly" and date(job["start"]) > date(area["since"]):
            updated["backfill"] = job["start"]
            updated.pop("finished", None)
        elif (job["mode"] == "daily" and
              (date(job["end"]) < wiki_slot(stamp) if policy.get("weekly_calendar") else
               date(job["end"]).astimezone(zone()).date() < date(stamp).astimezone(zone()).date())):
            updated.pop("finished", None)
        else:
            updated.pop("backfill", None)
            updated["finished"] = stamp
    else:
        cursor = job["cursor"]
        if status == "more":
            cursor = text(nxt, 512)
            seen = old.get("seen", [])
            require(cursor not in seen, "分页循环，请记录阻塞")
            updated["seen"] = seen + [cursor]
            updated.pop("error", None)
        else:
            require(nxt is None, "阻塞不能推进游标")
            updated["error"] = detail
        updated["pending"] = {k: job[k] for k in ("area", "mode", "start", "end", "terms", "methods")}
        updated["pending"]["cursor"] = cursor
    save(db, slot, updated)
    return area


def event_key(policy, area, row):
    loc = js({"area": area["name"], "generation": policy["generation"],
              "scope": row["scope"], "locator": row["locator"]})
    return key(["patrol:" + row["id"], loc, row["version"]]), loc


def stage(db, policy, area, sid, stamp, proof):
    """Attach a versioned pointer to this grant, never expand seed_sources."""
    row = meta(db, ROW + sid)
    source = "patrol:" + sid
    event, loc = event_key(policy, area, row)
    db.execute("update batches set state='superseded' where source=? and state='pending' and id<>?",
               (source, event))
    db.execute("insert or ignore into batches values(?,?,?,?,?,'pending',null)",
               (event, source, stamp, loc, row["version"]))
    save(db, "patrol_proof:" + event, text(proof, 240))
    row.update(grant_generation=policy["generation"], grant_area=area["name"])
    row.pop("revision")
    row["revision"] = key(row)[:24]
    save(db, ROW + sid, row)


def grant(db, policy, batch):
    loc = json.loads(batch["locator"])
    area = policy["areas"].get(loc["area"], {})
    row = meta(db, ROW + batch["source"].split(":", 1)[1], {})
    proof = meta(db, "patrol_proof:" + batch["id"])
    require(area.get("auto_update") and policy["generation"] == loc["generation"]
            and row.get("state") == "confirmed" and proof
            and row.get("grant_generation") == policy["generation"]
            and row.get("grant_area") == area["name"]
            and (area["account"], area["kind"]) == (row["account"], row["kind"])
            and (row["scope"], row["locator"], row["version"]) ==
                (loc["scope"], loc["locator"], batch["hash"]), "巡检授权或原件版本已变化")
    return dict(area, scope=row["scope"], proof=proof, discovered=True)


def arguments(sp):
    p = sp.add_parser("discover", help="项目来源目录、定时检索范围与分页进度")
    action = p.add_mutually_exclusive_group()
    for name in ("configure", "pause", "schedule", "due", "record", "status"):
        action.add_argument("--" + name, action="store_true")
    action.add_argument("--history", help="按来源 ID 查旧的定位和版本")
    p.add_argument("--apply", action="store_true")
    p.add_argument("--query", default="")
    p.add_argument("--state", choices=STATES)
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--offset", type=int, default=0)


def run(root, c, db, args):
    project = c["project"]
    fixed = args.discovery_project
    require(not args.apply or args.configure or args.pause, "仅配置或暂停可加 --apply")
    require(c.get("discovery", {}).get("directory") is True, "未启用独立来源目录，保留原工作区")
    require(project not in registry() or registered(root, c), "项目登记位置不符")
    stamp = now()
    if args.configure or args.pause:
        return configure(root, c, db, args)
    if args.history is not None:
        require(re.fullmatch("[a-f0-9]{24}", args.history), "来源 ID 无效")
        prior = [r for r in rows(db, "discovery_history:") if r["id"] == args.history]
        return dict(current=meta(db, ROW + args.history), previous=sorted(
            prior, key=lambda r: r["last_seen"], reverse=True))
    if args.status:
        policy = meta(db, POLICY, {})
        return dict(summary=summary(db), areas=policy.get("areas", {}),
                    checks=list(rows(db, RUN)))
    if args.schedule or args.due:
        policy = guard(root, c, db, fixed if args.due else project)
        if args.schedule:
            return schedule(root, c, policy)
        return dict(project=project, basis=policy["basis"], jobs=jobs(db, policy, stamp),
                    external_queries=0)
    if not args.record:
        return lookup(db, args.query, args.state, args.offset, args.limit)
    data = json.load(sys.stdin)
    require(isinstance(data, dict) and isinstance(data.get("items"), list)
            and len(data["items"]) <= 500, "每批最多 500 个来源")
    if fixed is not None:
        policy = guard(root, c, db, fixed)
        area = receipt(db, policy, stamp, data)
    else:
        require(set(data) == {"items"} and data["items"], "手动登记只接收来源条目")
        area = None
    results, questions = [], []
    for item in data["items"]:
        proof = item.pop("in_scope", None) if area and isinstance(item, dict) else None
        sid, action = upsert(db, project, item, stamp, area, policy if area else None)
        results.append((sid, action))
        if action in ("skipped", "duplicate"):
            continue
        if not area:
            if item["state"] == "excluded":
                db.execute("update batches set state='revoked' where source=? and state='pending'",
                           ("patrol:" + sid,))
            continue
        if not area.get("auto_update") and item["state"] == "confirmed":
            continue
        if item["state"] != "confirmed" or not proof:
            questions.append(dict(id=sid, label=item["label"], reason=item["reason"],
                                  issue="归属待确认" if item["state"] != "confirmed" else "范围待确认"))
        elif item.get("version") and item["version"] != "removed":
            stage(db, policy, area, sid, stamp, proof)
        else:
            questions.append(dict(id=sid, issue="缺少有效版本，先补查原件"))
    if fixed is not None:
        guard(root, c, db, fixed)
    require(config(root) == c, "配置已变化")
    return dict(results=results, summary=summary(db), questions=questions)
