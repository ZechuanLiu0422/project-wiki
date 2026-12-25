"""Local capacity and user-confirmed retirement of archived work copies."""

from collections import defaultdict
from urllib.parse import quote
import re

import deliverables as files
import vault
from audit import work_plan, audit, collect
from core import answer, ask, digest, js, require, within


def stats(root, c, db, args):
    history, tracked = {}, {}
    work_plan(root, c, db, history=history, tracked=tracked)
    objects = within(root, ".workspace/objects")
    sizes = {}
    unknown = []
    if objects.exists():
        for folder in objects.iterdir():
            if (
                folder.is_symlink()
                or not folder.is_dir()
                or not re.fullmatch("[0-9a-f]{2}", folder.name)
            ):
                unknown.append(folder.name)
                continue
            for obj in folder.iterdir():
                if (
                    obj.is_symlink()
                    or not obj.is_file()
                    or not re.fullmatch(folder.name + "[0-9a-f]{62}", obj.name)
                ):
                    unknown.append(obj.relative_to(objects).as_posix())
                    continue
                sizes[obj.name] = obj.stat().st_size
    total = sum(sizes.values())
    live = {sha for sha, _ in tracked.values()}
    require(args.budget_mib is None or args.budget_mib > 0, "容量阈值需为正数")
    return dict(
        objects=len(sizes),
        bytes=total,
        archive_only_bytes=sum(size for sha, size in sizes.items() if sha not in live),
        shared_objects=sum(len(history.get(sha, {})) > 1 for sha in sizes),
        unindexed=sorted(sizes.keys() - history.keys()),
        unrecognized=unknown,
        over_budget=args.budget_mib is not None
        and total > args.budget_mib * 1024 * 1024,
        retention="keep_all",
        automatic_deletion=False,
    )


def suggestions(root, c, db):
    states, tracked = {}, {}
    work_plan(root, c, db, tracked=tracked, states=states)
    events = defaultdict(list)
    for state in states.values():
        for e in state["events"]:
            events[e["path"]].append(e)
    pages, errors = collect(within(root, "knowledge"))
    require(not errors, "知识目录有缺口，先检查")
    texts = [
        p.read_text()
        for n, p in pages.items()
        if n.endswith(".md") and not n.startswith("deliverables/")
    ]
    wanted, _ = vault.candidates(root, tracked)
    for path, history in sorted(events.items()):
        sha, state = tracked.get(path, (None, None))
        if (
            not path.startswith("work/")
            or state != "reviewed"
            or path not in wanted.get(sha, [])
        ):
            continue
        if any(e["stage"] not in ("reference", "history") for e in history):
            continue
        obj = vault.object_path(root, sha)
        if not obj.is_file():
            continue
        # Never break a known direct path reference. Hash-only citations survive.
        if any(path in body or quote(path) in body for body in texts):
            continue
        src = within(root, path)
        require(src.is_file(), "工作文件已变化")
        key = [c["project"], path, sha, history, files.file_key(src)]
        yield dict(
            path=path,
            sha256=sha,
            revision=digest(js(key).encode()),
            bytes=src.stat().st_size,
            action="从 work 移除本地副本，保留完整归档和历史记录",
        )


def tidy(root, c, db, args):
    plans = list(suggestions(root, c, db))
    if not (args.queue or args.apply):
        return dict(suggestions=plans, applied=False)
    if args.queue:
        plan = next((p for p in plans if p["revision"] == args.queue), None)
        require(plan, "建议已变化，请重新预览")
        key = "tidy:" + plan["revision"]
        q = ask(
            db,
            key,
            plan["action"] + " " + plan["path"],
            [plan["sha256"]],
            plan["revision"],
            "normal",
        )
        return dict(question=q, plan=plan, applied=False)
    require(re.fullmatch("Q-[0-9]+", args.apply), "请指定整理问题编号")
    q = db.execute(
        "select * from questions where id=?", (int(args.apply[2:]),)
    ).fetchone()
    require(
        q and q["state"] == "executing" and q["identity"] == "tidy:" + q["revision"],
        "须有该版本明确确认记录",
    )
    plan = next((p for p in plans if p["revision"] == q["revision"]), None)
    require(plan, "内容、路径或依据变化，需重新确认")
    path, h = plan["path"], plan["sha256"]
    src, obj = within(root, path), vault.object_path(root, h)
    require(
        files.signature(obj) == h and files.signature(src) == h,
        "归档或工作文件校验失败",
    )
    # Only the explicitly confirmed copy may be removed. Restore if the
    # derived views cannot be updated. Never remove or overwrite the object.
    src.unlink()
    try:
        report = audit(root, c, db, "work", True, entries=[], archive_scope=[])
        require(not report["errors"], "整理写回失败")
        answer(
            db,
            args.apply,
            q["revision"],
            "closed",
            "保留归档 " + h + "，已移除工作副本 " + path,
        )
    except Exception:
        if not src.exists():
            vault.publish(obj, src, h)
        raise
    return dict(applied=True, path=path, restore_sha256=h)
