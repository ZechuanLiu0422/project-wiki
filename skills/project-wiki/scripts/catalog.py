"""Project-local lineage. Derive IDs from the original logical group, not the current location."""

from collections import defaultdict

from core import digest, js, meta, require, save, within
import deliverables as files
import vault
from audit import audit, work_plan
from takeover import citations


def ids(project, group, item, sha):
    def key(kind, *parts):
        return kind + "_" + digest(js([project, *parts]).encode())[:24]

    mid = key("m", group)
    aid = key("a", mid, item)
    return dict(matter_id=mid, artifact_id=aid, version_id=key("v", aid, sha))


def versions(project, states, db):
    rows = {}
    for page, state in states.items():
        for e in state["events"]:
            if e["stage"] == "ignore":
                continue
            key = ids(project, state["group"], e["item"], e["sha256"])
            row = rows.setdefault(
                key["version_id"],
                dict(
                    key,
                    matter=state["group"],
                    item=e["item"],
                    sha256=e["sha256"],
                    page=page,
                    events=[],
                    inputs=[],
                ),
            )
            row["events"].append(e)
            for k in e.get("inputs", []):
                if k not in row["inputs"]:
                    row["inputs"].append(k)
    for r in meta(db, "receipts", {}).values():
        group = "work/" + r["matter"]
        identity = ids(project, group, r["item"], r["sha256"])
        # A receipt is an occurrence, not the identity of the document.
        v = rows.setdefault(
            identity["version_id"],
            dict(
                identity,
                matter=group,
                item=r["item"],
                sha256=r["sha256"],
                events=[],
                inputs=[],
            ),
        )
        v.setdefault("receipts", []).append(r)
    return rows


def lookup(root, c, db, args):
    states, tracked = {}, {}
    work_plan(root, c, db, states=states, tracked=tracked)
    rows = versions(c["project"], states, db)
    receipts = meta(db, "receipts", {})
    if args.restore or args.to:
        require(
            args.restore and args.to and not args.query,
            "恢复只能指定单一版本或来源 ID 及目标路径",
        )
        target = rows.get(args.restore) or receipts.get(args.restore)
        require(target, "找不到该项目的版本或来源")
        if args.to.startswith(".workspace/cache/"):
            dest = within(root, args.to)
            require(
                dest.parent.is_dir() and dest.relative_to(root).as_posix() == args.to,
                "缓存目标目录无效",
            )
            vault.publish(
                vault.object_path(root, target["sha256"]), dest, target["sha256"]
            )
            return dict(restored=args.to, sha256=target["sha256"])
        return vault.restore(root, target["sha256"], args.to)
    pages = {}
    _, errors, _ = citations(root, pages)
    links = defaultdict(list)
    for page, (data, body) in pages.items():
        for src in data.get("sources", []):
            sha = src.get("x-pw-sha256")
            if sha and "[^" + src["id"] + "]" in body:
                links[sha.lower()].append(
                    dict(page=page, title=data["title"], source=src["id"])
                )
    reverse = defaultdict(set)
    matches = []
    for vid, row in rows.items():
        for k in row["inputs"]:
            reverse[k].add(vid)
    terms = (args.query or "").casefold().split()
    for vid, row in rows.items():
        sha = row["sha256"]
        row["knowledge"] = links[sha]
        row["live"] = sorted(
            {
                e["path"]
                for e in row["events"]
                if tracked.get(e["path"], (None,))[0] == sha
            }
        )
        row["archived"] = vault.object_path(root, sha).is_file()
        related = set(reverse[vid])
        for src in row.get("receipts", []):
            related.update(reverse[src["source_id"]])
        row["used_by"] = sorted(related)
        text = js(row).casefold()
        if len(terms) == 1 and terms[0] in rows:
            if terms[0] == vid:
                matches.append(row)
        elif all(term in text for term in terms):
            matches.append(row)
    require(0 <= args.offset and 1 <= args.limit <= 100, "分页范围无效")
    return dict(
        total=len(matches),
        matches=matches[args.offset : args.offset + args.limit],
        errors=errors,
    )


def relink(root, c, db, args):
    """Explicitly confirm a move. Never infer approval or external delivery."""
    old, new = args.old, args.new
    require(old != new and not files.original(root, old).exists(), "原路径仍在，不能按移动处理")
    in_project = (c.get("layout") == "agent" and old.startswith(files.PROJECT)
                  and new.startswith(files.PROJECT))
    dest = files.original(root, new)
    require(
        (in_project or new.startswith("work/"))
        and dest.is_file()
        and files.signature(dest) == args.expected,
        "新文件内容或范围不匹配",
    )
    states = {}
    tracked = {}
    _, work = work_plan(root, c, db, tracked=tracked, states=states)
    require(in_project or new in tracked, "目标不在可登记范围")
    choices = []
    occupied = set()
    for state in states.values():
        for e in state["events"]:
            if e["path"] == new:
                occupied.add((state["group"], e["item"]))
            if (
                e["path"] == old
                and e["item"] == args.item
                and e["sha256"] == args.expected
                and e["stage"] in {"working", "reference", "history"}
            ):
                choices.append((state, e))
    require(choices, "原路径、名称与版本不匹配")
    state, prior = choices[-1]
    group = state["group"]
    require(occupied <= {(group, args.item)}, "目标已有独立记录，不自动合并")
    if prior["stage"] == "working":
        require(
            any(
                v["path"] == old
                and v["item"] == args.item
                and v["stage"] == "working"
                and v["sha256"] == args.expected
                for v in work["versions"]
            ),
            "请单独登记历史版，不得以旧代新",
        )
    plan = dict(
        ids(c["project"], group, args.item, args.expected),
        old=old,
        new=new,
        applied=False,
    )
    if not args.apply:
        return plan
    routes = meta(db, "work_routes", {})
    require(routes.get(new, group) == group, "目标已关联其他事项")
    routes[new] = group
    save(db, "work_routes", routes)
    e = dict(
        prior,
        path=new,
        change="原路径迁移，内容指纹相同。",
        evidence="沿用 " + old + " 的同一原件。" + prior["evidence"],
    )
    require(
        not files.original(root, old).exists()
        and files.signature(files.original(root, new)) == args.expected,
        "关联期间路径或内容变化",
    )
    e.pop("at", None)
    e.pop("origin", None)  # A move is not a second receipt.
    result = audit(root, c, db, "work", True, entries=[e])
    require(not result["errors"], "路径关联失败 " + str(result["errors"]))
    plan["applied"] = True
    return plan


def hints(batch, states, db):
    """Use exact-content summaries as clues, never auto-approve a new occurrence."""
    if not batch:
        return
    known = defaultdict(list)
    for key, src in meta(db, "receipts", {}).items():
        known[src["sha256"]].append(dict(source_id=key, summary=src["summary"]))
    for page, state in states.items():
        for e in state["events"]:
            if e.get("summary") and e["stage"] in {"working", "reference", "history"}:
                known[e["sha256"]].append(
                    dict(page=page, path=e["path"], summary=e["summary"])
                )
    routes = meta(db, "work_routes", {})
    for row in batch:
        p = row["path"]
        if p in routes:
            row["page"] = files.page(routes[p])
        matches = [m for m in known[row["sha256"]] if m.get("path") != p]
        if matches:
            row["analysis_candidates"] = matches[:3]


def moves(root, c, db, apply):
    """Only carry forward a uniquely identified working head in the same directory."""
    from pathlib import PurePosixPath

    states, tracked = {}, {}
    _, work = work_plan(root, c, db, full=True, tracked=tracked, states=states)
    live, events = defaultdict(list), defaultdict(list)
    occupied = set()
    for path, (sha, _) in tracked.items():
        live[sha].append(path)
    for state in states.values():
        for event in state["events"]:
            events[event["sha256"]].append(event)
            occupied.add(event["path"])
    routes = meta(db, "work_routes", {})
    plans, skipped, entries = [], [], []
    for head in work["versions"]:
        if head["available"]:
            continue
        old, sha = head["path"], head["sha256"]
        options = live[sha]
        if not options:
            continue
        new = options[0]
        prior = events[sha][-1]
        source, dest = PurePosixPath(old), PurePosixPath(new)
        removed = work["scan"]["move_candidates"].get(new, [old])
        if not (
            len(options) == 1
            and removed == [old]
            and old not in tracked
            and not files.original(root, old).exists()
            and old.startswith("work/")
            and source.parent == dest.parent
            and source.suffix.casefold() == dest.suffix.casefold()
            and new not in occupied
            and new not in routes
            and old not in routes
            and head["stage"] == "working"
            and all(
                e["item"] == head["item"]
                and e["stage"] == "working"
                and e["path"] == old
                for e in events[sha]
            )
            and prior["at"] == head["at"]
            and not any(
                "待核实" in prior[k] for k in ("summary", "why", "change", "evidence")
            )
        ):
            skipped.append(
                dict(old=old, candidates=options, reason="身份、范围或状态须人工核对")
            )
            continue
        plan = ids(c["project"], files.matter(old), head["item"], sha)
        plans.append(dict(plan, old=old, new=new, sha256=sha))
        entry = dict(
            prior, path=new, change="同目录更名，原路径 " + old + "，内容指纹相同。"
        )
        entry.pop("origin", None)
        entry.pop("at", None)
        entries.append(entry)
    if apply and entries:
        for move in plans:
            require(
                not within(root, move["old"]).exists()
                and files.signature(within(root, move["new"])) == move["sha256"],
                "关联期间路径或内容变化",
            )
        result = audit(root, c, db, "work", True, entries=entries)
        require(not result["errors"], "关联失败 " + str(result["errors"]))
    return dict(moves=plans, skipped=skipped, applied=len(entries) if apply else 0)
