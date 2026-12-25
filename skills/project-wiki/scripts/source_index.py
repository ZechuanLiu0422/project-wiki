"""Local citation directory and foreground verification checkpoints, never permissions."""

import os
import re
import json
import sys
import discovery
from datetime import timedelta
from urllib.parse import urlsplit
from core import date, digest, fp, js, meta, now, require, save, within

INDEX = "sources/index.md"
EMPTY = "# 项目来源目录\n\n从知识页的引证自动汇总。仅供定位，查阅范围以本人最新授权为准。\n"
LIMIT = 5
KINDS = {"chat": "会话", "mail": "邮件串", "doc": "文档", "meeting": "会议"}


def key(parts):
    return digest(js(parts).encode())


def identity(src):
    """Never group messages by sender, title or subject. Keep account boundaries."""
    stream = src.get("x-pw-stream")
    if "x-pw-stream" in src:
        require(isinstance(stream, dict) and isinstance(stream.get("kind"), str)
                and stream["kind"] in KINDS,
                "来源分组需要 chat、mail、doc 或 meeting")
        require(all(isinstance(stream.get(k), str) and stream[k].strip()
                    and len(stream[k]) <= 512 for k in ("account", "scope")),
                "来源分组需要平台账号和稳定范围 ID")
        return stream["kind"], stream["account"], stream["scope"]
    loc = src["x-pw-locator"]
    origin = src.get("x-pw-origin", {})
    for data in (loc, origin):
        if not isinstance(data, dict):
            continue
        for kind, field, owner in (
            ("chat", "chat_id", "tenant"), ("mail", "conversation_id", "mailbox"),
            ("doc", "doc_token", "tenant"), ("meeting", "meeting_id", "tenant"),
        ):
            if all(isinstance(data.get(k), str) and data[k].strip() for k in (owner, field)):
                return kind, data[owner], data[field]
    try:
        url = urlsplit(src["resource"])
        if (url.scheme == "https" and url.hostname and
                url.hostname.endswith((".feishu.cn", ".larksuite.com"))):
            path = re.fullmatch(r"/(docx|wiki|sheets|base|docs)/([a-zA-Z0-9]+)/?", url.path)
            if path:
                return "doc", url.hostname, "/".join(path.groups())
    except (ValueError, TypeError, AttributeError):
        pass
    return None


def entries(project, name, data, body):
    """A compact pointer, never the message, URL, credentials or original file."""
    require(data.get("x-pw-scope", {}).get("project", project) == project, "来源项目不符")
    notes = set(re.findall(r"^\[\^([^\]]+)\]:", body, re.M))
    rows = []
    for src in data.get("sources", []):
        if src["id"] not in notes:
            continue
        stream = identity(src)
        if not stream:
            continue
        title = src.get("x-pw-stream", {}).get("label") or data["title"]
        rows.append(dict(
            id=key([project, *stream])[:24], kind=stream[0],
            label=" ".join(str(title).split())[:64], page=name, ref=src["id"],
            at=date(src["x-pw-at"]).timestamp(),
            topic=" ".join(str(data["title"]).split())[:96],
        ))
    return rows


def build(project, pages):
    return {n: entries(project, n, d, b) for n, (d, b) in pages.items()
            if not n.startswith("deliverables/")}


def group(rows):
    groups = {}
    for row in sorted(rows, key=lambda r: (-r["at"], r["page"], r["ref"])):
        groups.setdefault(row["id"], []).append(row)
    return groups


def render(by_page):
    from audit import link

    groups = group(row for rows in by_page.values() for row in rows)
    text = EMPTY
    for kind, label in KINDS.items():
        lines = []
        for sid, rows in groups.items():
            r = rows[0]
            if r["kind"] != kind:
                continue
            pages = {x["page"]: x["topic"] for x in rows}
            links = "、".join(link("../" + n, title) for n, title in pages.items())
            lines.append(f"* {link('../' + r['page'], r['label'])} · `{sid}` · {len(rows)} 条引证" +
                         (" · " + links if len(pages) > 1 or r["label"] != r["topic"] else ""))
        if lines:
            text += "\n## " + label + "\n\n" + "\n".join(lines) + "\n"
    return text


def stamp(path):
    s = path.stat()
    return [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns]


def cache(db, folder, by_page, hashes):
    # Only an already verified write may populate the accelerator.
    keys = set()
    for n, rows in by_page.items():
        path = within(folder, n)
        slot = "source_page:" + key(n)
        keys.add(slot)
        item = [stamp(path), hashes[n], rows]
        if meta(db, slot) != item:
            require(fp(path) == hashes[n], "生成来源目录期间文件发生变化")
            save(db, slot, item)
    for (slot,) in db.execute("select k from meta where k glob 'source_page:*'").fetchall():
        if slot not in keys:
            db.execute("delete from meta where k=?", (slot,))


def lookup(root, project, db, page):
    from audit import RESERVED, collect, validate

    folder = within(root, "knowledge")
    if page:
        path = within(folder, page)
        require(path.is_file() and page == path.relative_to(folder).as_posix()
                and not any(p.startswith(".") for p in path.relative_to(folder).parts)
                and path.suffix == ".md" and path.name not in RESERVED
                and not page.startswith("deliverables/"), "请指定知识库内的业务详情页")
        files, errors = {page: path}, []
    else:
        files, errors = collect(folder)
    hashes, rows = {}, []
    for n, path in sorted(files.items()):
        if path.suffix != ".md" or path.name in RESERVED or n.startswith("deliverables/"):
            continue
        try:
            item = meta(db, "source_page:" + key(n))
            if item and item[0] == stamp(path):
                hashes[n] = item[1]
                rows.extend(item[2])
            else:
                raw = path.read_bytes()
                data, body = validate(n, raw.decode())
                hashes[n] = digest(raw)
                rows.extend(entries(project, n, data, body))
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            errors.append(n + " 来源索引不可用 " + type(exc).__name__)
    return rows, hashes, errors


def reusable_refs(root, page, fingerprint, stamp_now):
    """Only explicit, current evidence can support a follow-up on an earlier answer."""
    from audit import validate
    from changes import UNKNOWN, fact_phase
    from lifecycle import explicit_scope
    from quality import sections, signals

    raw = within(within(root, "knowledge"), page).read_bytes()
    require(digest(raw) == fingerprint, "知识页已变，请重新查询")
    data, body = validate(page, raw.decode())
    if data["type"] not in ("Topic", "Decision", "Reference") or not explicit_scope(data, body):
        return set(), None
    check = signals(data, body, stamp_now)
    if check["state"] != "active" or "uncertainty" in check["dimensions"]:
        return set(), None
    current = sections(body)["当前有效"]
    if UNKNOWN.search(current):
        return set(), None
    refs = set(re.findall(r"\[\^([^\]]+)\](?!:)", current))
    boundaries = []
    for row in [data, *data.get("x-pw-facts", [])]:
        if row is data:
            fields = ("x-pw-effective-from", "x-pw-effective-until")
        else:
            fields = ("effective_from", "effective_until")
            if fact_phase(data, row, stamp_now) == "active":
                refs.add(row["source_id"])
        for field in fields:
            if row.get(field) and date(row[field]) <= stamp_now:
                boundaries.append(date(row[field]))
    return refs, max(boundaries, default=None)


def arguments(sp):
    p = sp.add_parser("sources", help="按事项定位已引证的来源，只读本地，--record 仅保存核实位置")
    p.add_argument("query", nargs="?", default="")
    p.add_argument("--page", help="只在指定业务页中定位")
    p.add_argument("--focus", default="", help="区分同页的事项、批次和核验问题，只用于隔离进度")
    p.add_argument("--session", help="本轮不含隐私的随机会话标识，默认沿用 CODEX_THREAD_ID")
    p.add_argument("--intent", choices=("context", "latest", "action"), default="latest",
                   help="默认核对变化，仅复述已核实内容才用 context，行动前用 action")
    p.add_argument("--limit", type=int, default=LIMIT)
    p.add_argument("--offset", type=int, default=0)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--plan", action="store_true", help="按同账号同来源合并多页查新计划，核实进度独立")
    mode.add_argument("--refs", metavar="ID", help="分页列出一个来源的所有匹配引证")
    mode.add_argument("--refresh", action="store_true", help="全项目重建托管索引和来源缓存")
    mode.add_argument("--record", action="store_true", help="从标准输入读单条或同页多条核验回执")


def progress_scope(root):
    return key([fp(within(root, "knowledge/project.md")), fp(within(root, ".workspace/sources.yaml"))])


def progress_summary(root, db):
    """Historical checkpoints, never proof that the entire project is up to date."""
    auth = progress_scope(root)
    latest = None
    complete = incomplete = changed = 0
    hashes = {}
    for (raw,) in db.execute("select v from meta where k glob 'source_progress:*'"):
        row = json.loads(raw)
        if row.get("auth") != auth:
            continue
        if not row.get("complete"):
            incomplete += 1
            continue
        for name in row.get("pages", {}):
            if name not in hashes:
                path = within(root, "knowledge/" + name)
                hashes[name] = fp(path) if path.is_file() else None
        if any(hashes[n] != h for n, h in row.get("pages", {}).items()):
            changed += 1
            continue
        complete += 1
        through = row["through"]
        if not latest or date(through) > date(latest):
            latest = through
    return dict(complete_checks=complete, changed_checks=changed, incomplete_checks=incomplete,
                latest_individual_check=latest, external_queries=0)


def run(root, c, db, a, snapshot=None):
    require(1 <= a.limit <= 20 and a.offset >= 0, "分页范围无效")
    if a.plan:
        return plan(root, c, db, a)
    query = " ".join(a.query.casefold().split())
    require(query or a.page or a.refs, "请按事项关键词或业务页查询，不默认遍历所有渠道")
    if a.record:
        payload = json.load(sys.stdin)
        batch = isinstance(payload, list)
        receipts = payload if batch else [payload]
        require(0 < len(receipts) <= a.limit and all(isinstance(r, dict)
                and isinstance(r.get("id"), str) and r["id"] for r in receipts), "缺少来源 ID 或超出当前页")
        pending = {r["id"]: r for r in receipts}
        require(len(pending) == len(receipts), "重复来源回执")
        results = []
    session = a.session or os.getenv("CODEX_THREAD_ID")
    session = key(session) if session and session.strip() else None
    rows, hashes, errors = snapshot or lookup(root, c["project"], db, a.page)
    streams = group(r for r in rows if all(
        term in (r["label"] + " " + r["page"] + " " + r["topic"] + " " + r["id"]).casefold()
        for term in query.split()
    ))
    if a.refs:
        refs = streams.get(a.refs, [])
        end = a.offset + a.limit
        return dict(matches=[dict(page=r["page"], source_id=r["ref"])
                             for r in refs[a.offset:end]], total=len(refs),
                    next_offset=end if end < len(refs) else None, errors=errors,
                    external_queries=0)
    auth = progress_scope(root)
    stamp_now = date(now())
    matches = []
    eligible = None
    for sid, refs in list(streams.items())[a.offset:a.offset + a.limit]:
        # A query for one batch cannot advance another batch in the same group.
        slot = "source_progress:" + key([c["project"], sid, a.page, query, a.focus.strip()])
        prior = meta(db, slot, {})
        pages = {r["page"]: hashes[r["page"]] for r in refs}
        signature = key([auth, pages])
        checkpoint = prior if prior.get("auth") == auth else {}
        expected = key([slot, signature, session, prior])
        if a.record:
            receipt = pending.pop(sid, None)
            if not receipt:
                continue
            require(not errors and expected == receipt.get("expected"), "来源、引证或进度已变，请重新查询")
            outcome = record(db, slot, receipt, session, auth, signature, checkpoint, stamp_now, pages)
            results.append(dict(outcome, id=sid) if batch else outcome)
            continue
        ref = refs[0]
        match = dict(id=sid, kind=ref["kind"], label=ref["label"], page=ref["page"],
                     source_id=ref["ref"], citations=len(refs), expected=expected)
        if checkpoint.get("through"):
            match.update(through=checkpoint["through"], position=checkpoint["position"])
        if a.intent == "action":
            action = "verify"
        elif (a.intent == "context" and a.page and a.focus.strip()
              and session and not errors and checkpoint.get("complete")
              and checkpoint.get("session") == session and checkpoint.get("signature") == signature
              and timedelta(0) <= stamp_now - date(checkpoint["through"]) < timedelta(minutes=15)):
            if eligible is None:
                eligible = reusable_refs(root, a.page, hashes[a.page], stamp_now)
            active, boundary = eligible
            valid = (len(refs) == 1 and ref["ref"] in active
                     and (not boundary or date(checkpoint["through"]) >= boundary))
            action = "reuse" if valid else "verify"
        elif "through" in match:
            action = "delta"
        else:
            action = "inspect"
        match["next"] = action
        if action == "delta" and ref["kind"] in ("chat", "mail"):
            match["since"] = (date(match["through"]) - timedelta(minutes=10)).isoformat()
        matches.append(match)
    if a.record:
        require(not pending, "请在同一查询页中选择来源")
        return dict(results=results) if batch else results[0]
    end = a.offset + len(matches)
    result = dict(matches=matches, total=len(streams), next_offset=end if end < len(streams) else None,
                  errors=errors, external_queries=0)
    if c.get("discovery", {}).get("directory") and (query or a.focus.strip()) and not snapshot:
        result["discovered"] = discovery.lookup(db, query or a.focus.strip(),
                                                offset=a.offset, limit=a.limit)
    if a.offset or result["next_offset"] is not None:
        result["partial"] = True
    return result


def record(db, slot, receipt, session, auth, signature, old, stamp_now, pages):
    require(type(receipt.get("complete")) is bool, "请标明是否核实完整")
    if not receipt["complete"]:
        save(db, slot, dict(old, auth=auth, signature=signature, complete=False))
        return dict(advanced=False, through=old.get("through"))
    require(set(receipt) == {"id", "expected", "complete", "through", "position"},
            "只记录完整核验的截止时间和原件位置")
    through, pos = receipt["through"], receipt["position"]
    require(isinstance(pos, str) and 0 < len(pos) <= 256 and pos.isprintable()
            and not any(ch.isspace() for ch in pos) and "://" not in pos,
            "需要原件版本号或消息 ID，请勿填正文、链接或凭据")
    require(isinstance(through, str) and "T" in through and date(through) <= stamp_now
            and (not old.get("through") or date(through) >= date(old["through"])),
            "截止时间缺少时区、倒退或晚于当前时间")
    save(db, slot, dict(auth=auth, signature=signature, session=session, complete=True,
                        through=through, position=pos, pages=pages))
    return dict(advanced=True, through=through)


def plan(root, c, db, args):
    """One foreground fetch per stream, separate coverage and receipts per question."""
    from argparse import Namespace
    from audit import validate
    require(not (args.page or args.query or args.offset) and args.intent == "latest",
            "合并计划仅用于指定页面的最新查询")
    auth = progress_scope(root)
    requests = json.load(sys.stdin)
    require(isinstance(requests, list) and requests, "请提供 page、focus 数组")
    streams, seen, pages, citations = {}, set(), {}, {}
    for request in requests:
        require(isinstance(request, dict) and set(request) == {"page", "focus"}
                and all(isinstance(v, str) and v.strip() for v in request.values()),
                "每项需指定页面和核实问题")
        page, focus = request["page"], request["focus"].strip()
        if (page, focus) in seen:
            continue
        seen.add((page, focus))
        if page not in pages:
            entries_, hashes, errors = lookup(root, c["project"], db, page)
            require(not errors, str(errors))
            raw = within(root, "knowledge/" + page).read_bytes()
            require(digest(raw) == hashes[page], "计划期间页面变化")
            data, body = validate(page, raw.decode())
            pages[page] = (entries_, hashes, errors)
            for src in data["sources"]:
                # Same thread or URL is insufficient. Preserve each original pointer.
                marker = key(src)
                citations[page, src["id"]] = marker
        groups = group(pages[page][0])
        query = Namespace(**{**vars(args), "page": page, "focus": focus, "plan": False})
        while True:
            result = run(root, c, db, query, pages[page])
            for row in result["matches"]:
                sid = row["id"]
                shared = streams.setdefault(sid, dict(id=sid, kind=row["kind"],
                    next="delta", checks=[], citations={}))
                if row["next"] != "delta":
                    shared["next"] = "inspect"
                    shared.pop("since", None)
                elif shared["next"] == "delta" and "since" in row:
                    shared["since"] = min(shared.get("since", row["since"]), row["since"], key=date)
                shared["checks"].append(dict(page=page, focus=focus, offset=query.offset,
                    **{k: row[k] for k in ("expected", "position", "through") if k in row}))
                for ref in groups[sid]:
                    pointer = [page, ref["ref"]]
                    links = shared["citations"].setdefault(citations[page, ref["ref"]], [])
                    if pointer not in links:
                        links.append(pointer)
            query.offset = result["next_offset"]
            if query.offset is None:
                break
    require(auth == progress_scope(root), "计划期间范围变化")
    for name, (_, hashes, _) in pages.items():
        require(fp(within(root, "knowledge/" + name)) == hashes[name], "计划期间页面变化")
    for item in streams.values():
        item["citations"] = list(item["citations"].values())
    suggestions = {}
    if c.get("discovery", {}).get("directory"):
        for focus in sorted({f for _, f in seen}):
            suggestions[focus] = discovery.lookup(db, focus)
    return dict(streams=list(streams.values()), external_queries=0, discovered=suggestions,
                ungrouped_pages=[n for n, (rows, _, _) in pages.items() if not rows])
