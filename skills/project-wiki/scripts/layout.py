"""Inspect the project layout and build a separate migration candidate."""

import argparse
import json
import shutil
import sys
from pathlib import Path

import deliverables as files
import vault
from core import config, database, digest, fp, js, meta, now, require, save, within
from core import workspace_root
from upgrade import FLAT_VERSION, DIRS, DOCS, STATE, snapshot, templates

ROOTS = {d.split("/")[0] for d in DIRS}
MARKER = "<!-- ai-native-workspace -->"


def findings(root):
    gaps = {}
    for path in root.iterdir():
        name = path.name
        if name in DOCS or name in {".git", ".gitignore", ".DS_Store"}:
            continue
        if name not in ROOTS or path.is_symlink() or not path.is_dir():
            gaps.setdefault("outside", []).append(name)
    for name in DOCS:
        doc = within(root, name)
        if doc.is_file() and MARKER in doc.read_text():
            gaps.setdefault("merged", []).append(name)
        pending = ".workspace/pending-" + name + ".txt"
        if within(root, pending).exists():
            gaps.setdefault("pending", []).append(pending)
    work = within(root, "work")
    if work.is_dir():
        for p in work.iterdir():
            if p.name != ".DS_Store" and (p.is_symlink() or not p.is_dir()):
                gaps.setdefault("unfiled", []).append(p.name)
    knowledge = within(root, "knowledge")
    allowed = {d.split("/")[1] for d in DIRS if d.startswith("knowledge/")}
    if knowledge.is_dir():
        for p in knowledge.iterdir():
            if p.name in {".DS_Store", "index.md", "project.md", "glossary.md"}:
                continue
            if (
                p.is_symlink()
                or not p.is_dir()
                or p.name not in allowed | {"deliverables", "decisions"}
            ):
                gaps.setdefault("knowledge", []).append(p.name)
    for folder in ("work", "knowledge"):
        for p in within(root, folder).rglob("AGENTS.md"):
            gaps.setdefault("nested_rules", []).append(str(p.relative_to(root)))
    return {k: sorted(v) for k, v in gaps.items()}


def stage(root, dest, plan):
    """Never modify the input. Only stage registered, reviewed, explicitly mapped paths."""
    from audit import validate, work_plan
    from catalog import ids
    from upgrade import plan as upgrade_plan

    require(
        not dest.exists() and root not in dest.parents, "候选目录须在项目外且尚不存在"
    )
    c = config(root)
    require(c.get("layout") != "agent", "新工作区不执行旧版目录迁移")
    project = c["project"]
    gaps = findings(root)
    require(not gaps.get("nested_rules"), "先单独核实嵌套规则")
    require(not gaps.get("knowledge"), "先合并非标准知识页")
    require(not upgrade_plan(root, c, False)["conflicts"], "先核实模板冲突")
    docs = templates(FLAT_VERSION)
    retired = gaps.get("pending", []) + gaps.get("merged", [])
    require(
        plan["retire"] == {n: fp(within(root, n)) for n in retired},
        "须先核对旧说明、迁入有效约定并提供对应指纹",
    )
    state = json.loads(within(root, STATE).read_text())
    require(state["project"] == project, "模板项目不符")
    for n in DOCS:
        text = within(root, n).read_text()
        if n in retired:
            text = text.split(MARKER, 1)[1].lstrip("\r\n")
        require(text == state["templates"][n], "请先单独合并项目补充 " + n)
    tracked, states = {}, {}
    with database(root, c) as db:
        changes, work = work_plan(
            root, c, db, tracked=tracked, states=states, full=True
        )
        require(
            not changes and not work["missing"] and not work["pending"],
            "请先补齐原件、登记和版本核实",
        )
        require(not meta(db, "work_routes", {}), "已有跨事项关联，需单独核对")
    paths = plan["paths"]
    expected = {p for p in tracked if not p.startswith("work/") or p.count("/") == 1}
    require(set(paths) == expected, "迁移映射须精确覆盖待归位文件")
    for n in gaps.get("outside", []):
        p = within(root, n)
        require(not n.startswith("."), "需单独核对隐藏目录 " + n)
        for child in [p, *p.rglob("*")]:
            rel = child.relative_to(root).as_posix()
            require(
                not child.is_symlink()
                and (
                    child.is_dir()
                    or (child.is_file() and (child.name == ".DS_Store" or rel in paths))
                ),
                "存在未登记或特殊文件 " + rel,
            )
    targets = {}
    require(
        all("work/" + n in paths for n in gaps.get("unfiled", [])),
        "存在未登记的工作目录散件",
    )
    for old, spec in paths.items():
        sha, status = tracked[old]
        new = spec["to"]
        require(spec["sha256"] == sha, "计划已过期 " + old)
        if new == "@backup":
            require(status == "ignored", "仅已核实过程件可只存备份")
            continue
        p = within(root, new)
        require(
            new == str(Path(new))
            and not any(x.startswith(".") for x in Path(new).parts),
            "目标路径不规范",
        )
        if new.startswith("knowledge/"):
            require(
                p.is_file() and not new.startswith("knowledge/deliverables/"),
                "先整合知识 " + new,
            )
            d, body = validate(new[10:], p.read_text())
            require(
                any(
                    s.get("x-pw-sha256") == sha and "[^" + s["id"] + "]" in body
                    for s in d["sources"]
                ),
                "目标页缺少原件引证 " + old,
            )
        else:
            require(
                new.startswith("work/")
                and new.count("/") >= 2
                and p.name.lower() != "agents.md"
                and not p.exists()
                and new not in targets,
                "目标重复或无效 " + new,
            )
            targets[new] = old
    dest.mkdir(mode=0o700)
    for folder in ROOTS:
        src = within(root, folder)
        require(not any(p.is_symlink() for p in src.rglob("*")), "需单独核对软链接")
        shutil.copytree(src, dest / folder)
    for n in gaps.get("pending", []):
        within(dest, n).unlink()
    for n, raw in docs.items():
        (dest / n).write_text(raw)
    (dest / STATE).write_text(snapshot(project, docs, FLAT_VERSION))
    for new, old in targets.items():
        target = within(dest, new)
        target.parent.mkdir(parents=True, exist_ok=True)
        require(not target.exists(), "目标冲突 " + new)
        shutil.copy2(within(root, old), target)
        require(files.signature(target) == tracked[old][0], "复制回读失败 " + old)
    for old in paths:
        if old.startswith("work/"):
            within(dest, old).unlink()
    groups, versions = {}, {}
    with database(dest, c, True) as db:
        receipts = meta(db, "receipts", {})
        for name, record in states.items():
            within(dest, "knowledge/" + name).unlink()
            events = {}
            for event in record["events"]:
                events.setdefault((event["path"], event["sha256"]), []).append(event)
            for seen in record["seen"]:
                old, sha = seen["path"], seen["sha256"]
                new = paths[old]["to"] if old in paths else old
                history = events.get((old, sha), [])
                if new == "@backup":
                    require(
                        all(e["stage"] == "ignore" for e in history)
                        and sha == tracked[old][0],
                        "不可丢弃历史版本",
                    )
                    continue
                if new.startswith("knowledge/"):
                    require(
                        history
                        and all(
                            e["stage"] in ("history", "reference") for e in history
                        ),
                        "工作版和交付件必须归入 work",
                    )
                    require(
                        files.signature(vault.object_path(dest, sha)) == sha,
                        "缺少可恢复原件",
                    )
                    key = "s_" + digest(js([project, old, sha]).encode())[:24]
                    require(key not in receipts, "来源冲突")
                    e = history[-1]
                    receipts[key] = dict(
                        source_id=key,
                        sha256=sha,
                        item=e["item"],
                        matter=Path(new).stem,
                        evidence=e["evidence"],
                        summary=e["summary"],
                        origin=e.get(
                            "origin",
                            dict(channel="local", original_filename=Path(old).name),
                        ),
                        captured_at=seen["at"],
                        history=history,
                        page=new,
                    )
                    group = "work/" + Path(new).stem
                else:
                    group = files.matter(new)
                    g = groups.setdefault(
                        group,
                        dict(
                            group=group,
                            project=project,
                            seen=[],
                            events=[],
                            live={},
                            updated=now(),
                        ),
                    )
                    g["seen"].append(dict(seen, path=new))
                    if record["live"].get(old) == sha:
                        g["live"][new] = sha
                for e in history:
                    previous = ids(project, record["group"], e["item"], sha)[
                        "version_id"
                    ]
                    current = ids(project, group, e["item"], sha)["version_id"]
                    require(
                        versions.setdefault(previous, current) == current,
                        "版本归属不唯一",
                    )
            for e in record["events"]:
                old = e["path"]
                new = paths[old]["to"] if old in paths else old
                if new.startswith("work/"):
                    groups[files.matter(new)]["events"].append(dict(e, path=new))
        for group, g in groups.items():
            for event in g["events"]:
                if "inputs" in event:
                    event["inputs"] = [versions.get(i, i) for i in event["inputs"]]
            page = within(dest, "knowledge/" + files.page(group))
            require(not page.exists(), "成果页冲突")
            page.write_text(files.render(g))
        relocated = meta(db, "relocated", {})
        relocated.update({old: spec["to"] for old, spec in paths.items()})
        save(db, "relocated", relocated)
        save(db, "receipts", receipts)
        save(db, "work_pages", sorted(files.page(g) for g in groups))
        save(db, "work_cache", {})
        save(
            db,
            "files",
            {n: h for n, h in meta(db, "files", {}).items() if n not in states},
        )
    return dict(
        candidate=str(dest),
        files=len(targets),
        groups=sorted(groups),
        receipts=len(receipts),
        layout=findings(dest),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--stage", type=Path, help="在项目外创建候选副本，标准输入读取 JSON 计划"
    )
    args = parser.parse_args()
    root = workspace_root(Path.cwd().resolve())
    print(
        js(
            stage(root, args.stage.resolve(), json.load(sys.stdin))
            if args.stage
            else findings(root)
        )
    )
