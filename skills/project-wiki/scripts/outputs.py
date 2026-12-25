"""Local intake and guarded writes. All inputs are staged inside the project."""

import re
import unicodedata
from pathlib import Path

import deliverables as files
import vault
from audit import audit, work_plan
from core import digest, js, meta, now, require, save, within


def staged(root, args):
    rel = args.source
    src = within(root, rel)
    require(
        rel.startswith(".workspace/cache/")
        and rel == Path(rel).as_posix()
        and src.is_file()
        and files.signature(src) == args.sha256,
        "请使用本项目 .workspace/cache/ 中已核对指纹的普通文件",
    )
    return src


def name_key(s):
    return re.sub(r"[\s._-]", "", unicodedata.normalize("NFKC", s).casefold())


def permitted(root, rel, sha):
    wanted, _ = vault.candidates(root, {rel: (sha, "reviewed")})
    require(sha in wanted, "归档策略不允许留存，请保留原件并核对范围")


def receive(root, c, db, args, data):
    src = staged(root, args)
    keys = {"item", "matter", "origin", "evidence", "summary"}
    require(
        isinstance(data, dict)
        and set(data) == keys
        and all(
            isinstance(data[k], str) and data[k].strip() for k in keys - {"origin"}
        ),
        "需要事项、名称、来源、依据和摘要",
    )
    origin = data["origin"]
    files.validate_origin(origin)
    name = origin["original_filename"]
    require(Path(name).name == name and not name.startswith((".", "~$")), "附件名无效")
    require(
        "/" not in data["matter"] and not data["matter"].startswith("."), "事项名无效"
    )
    for rel in (name, "work/" + data["matter"] + "/" + name, args.source):
        permitted(root, rel, args.sha256)
    seed = [
        c["project"],
        args.sha256,
        data["matter"],
        data["item"],
        origin,
        data["evidence"],
    ]
    key = "s_" + digest(js(seed).encode())[:24]
    receipts = meta(db, "receipts", {})
    result = vault.capture(root, {args.source: (args.sha256, "reference")}, db)
    require(not result["excluded"], "未允许归档")
    if key not in receipts:
        receipts[key] = dict(data, source_id=key, sha256=args.sha256, captured_at=now())
        save(db, "receipts", receipts)
    else:
        require(
            receipts[key]["summary"] == data["summary"],
            "相同来源有不同摘要，请保留原记录并在主题页更正",
        )
    return dict(receipt=receipts[key], archive=result)


def produce(root, c, db, args, data):
    src = staged(root, args)
    rel, sha = args.path, args.sha256
    dest = within(root, rel)
    path = Path(rel)
    require(
        path.as_posix() == rel
        and path.parts[0] == "work"
        and len(path.parts) >= 3
        and all(not p.startswith(".") for p in path.parts)
        and not path.name.startswith("~$")
        and not path.name.lower().endswith(
            ("~", ".tmp", ".swp", ".part", ".crdownload")
        )
        and all(files.allowed_dir(root / d) for d in path.parents if d.parts),
        "成果须放在 work/<事项>/ 中，临时文件留在缓存",
    )
    # Only the filesystem action is known automatically, never the reason
    # or whether this is the first business version.
    if args.expected == "new" and isinstance(data, dict) and "change" not in data:
        data = dict(data, change="新建工作文件")
    require(
        isinstance(data, dict)
        and set(data) - {"inputs"} == {"item", "summary", "change", "why", "evidence"},
        "需提供 item、summary、change、why、evidence",
    )
    event = dict(data, path=rel, sha256=sha, stage="working")
    files.record(dict(live={rel: sha}, events=[]), event.copy(), now())
    permitted(root, rel, sha)
    current = files.signature(dest) if dest.is_file() else "new"
    require(
        current == args.expected and (not dest.exists() or dest.is_file()),
        "目标变化，请重读原件",
    )
    tracked = {}
    import catalog

    states = {}
    _, work = work_plan(root, c, db, tracked=tracked, states=states)
    rows = catalog.versions(c["project"], states, db)
    routes = meta(db, "work_routes", {})
    group = routes.get(rel, files.matter(rel))
    identity = catalog.ids(c["project"], group, data["item"], sha)
    inputs = set(data.get("inputs", []))
    require(
        inputs <= rows.keys() | meta(db, "receipts", {}).keys()
        and identity["version_id"] not in inputs,
        "输入来源不存在或自引用",
    )
    same = [
        v
        for v in work["versions"]
        if v["stage"] == "working"
        and routes.get(v["path"], files.matter(v["path"])) == group
        and name_key(v["item"]) == name_key(data["item"])
    ]
    conflicts = [v["path"] for v in same if v["path"] != rel]
    if current != "new":
        require(
            any(
                v["path"] == rel
                and v["item"] == data["item"]
                and v["sha256"] == current
                for v in same
            ),
            "只能续写同一已登记工作版，请核实既有文件",
        )
        permitted(root, rel, current)
    duplicates = [
        p
        for p, (h, _) in tracked.items()
        if p != rel and (h == sha or name_key(Path(p).name) == name_key(path.name))
    ]
    folders = (
        [
            d.name
            for d in within(root, "work").iterdir()
            if d.is_dir()
            and not d.is_symlink()
            and name_key(d.name) == name_key(path.parts[1])
            and d.name != path.parts[1]
        ]
        if within(root, "work").exists()
        else []
    )
    plan = dict(
        identity,
        path=rel,
        expected=current,
        sha256=sha,
        existing=conflicts,
        similar=duplicates,
        similar_folders=folders,
        applied=False,
    )
    if not args.apply:
        return plan
    require(not conflicts, "同事项已有同名成果，请沿用原路径或区分用途")
    if (duplicates or folders) and current == "new":
        require(
            args.distinct and args.distinct.strip(),
            "发现同内容、同名文件或相似事项，先复用或明确 --distinct 依据",
        )
        event["evidence"] += "。独立保存依据 " + args.distinct
    if current != "new":
        old = vault.capture(root, {rel: (current, "reviewed")})
        require(
            not old["excluded"]
            and files.signature(vault.object_path(root, current)) == current,
            "旧版未安全归档",
        )
    dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # The new bytes are preserved before publication too. The work audit then
    # verifies the actual destination and records its provenance.
    obj = vault.object_path(root, sha)
    if obj.exists():
        require(obj.is_file() and files.signature(obj) == sha, "新版归档损坏")
    else:
        obj.parent.parent.mkdir(mode=0o700, exist_ok=True)
        obj.parent.mkdir(mode=0o700, exist_ok=True)
        vault.publish(src, obj, sha)
    if current != sha:
        vault.publish(obj, dest, sha, None if current == "new" else current)
    try:
        result = audit(root, c, db, "work", True, entries=[event])
        require(not result["errors"], "成果登记失败 " + str(result["errors"]))
    except Exception:
        # If somebody edited the just-written file, leave their changes intact.
        if (
            current != sha
            and not dest.is_symlink()
            and dest.is_file()
            and files.signature(dest) == sha
        ):
            if current == "new":
                dest.unlink()
            else:
                vault.publish(vault.object_path(root, current), dest, current, sha)
        raise
    plan.update(
        applied=True, errors=[], pages=result["applied"], archive=result["archive"]
    )
    return plan
