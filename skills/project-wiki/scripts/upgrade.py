"""Local template migration. Only fixed project paths are writable."""

import json
import local_git
import re
import tempfile
from difflib import SequenceMatcher
from pathlib import Path

from core import (
    atomic,
    config,
    database,
    digest,
    fp,
    js,
    load,
    lock,
    registered,
    registry,
    require,
    within,
)

ASSETS = Path(__file__).resolve().parents[1] / "assets"
DOCS = ("AGENTS.md", "README.md")
STATE = ".workspace/version.json"
CFG = ".workspace/sources.yaml"
VERSION = "1.34"
DIRECTORY_VERSION = "1.33"
PREVIOUS = "1.32"
FLAT_VERSION = "1.31"
DIRS = (
    ".workspace/cache",
    ".agents/skills",
    "work",
    "knowledge/topics",
    "knowledge/people",
    "knowledge/tasks",
    "knowledge/preferences",
    "knowledge/references",
    "knowledge/sources",
    "knowledge/skills",
)


def target_version(c):
    if c.get("layout") != "agent":
        return FLAT_VERSION
    if c.get("discovery", {}).get("directory") is not True:
        return PREVIOUS
    return VERSION if c["maintenance"].get("cadence") == "weekly" else DIRECTORY_VERSION


def templates(version=VERSION):
    if version in (FLAT_VERSION, PREVIOUS, DIRECTORY_VERSION):
        folder = ASSETS / "legacy" / version
        docs = {n: (folder / (n[:-3].lower() + ".txt")).read_text() for n in DOCS}
    else:
        docs = {n: (ASSETS / "workspace" / n).read_text() for n in DOCS}
    require(
        docs["AGENTS.md"].startswith("# 个人项目工作约定 · " + version + "\n")
        and all(v.strip() for v in docs.values()),
        "模板不完整或版本不一致",
    )
    return docs


def snapshot(project, docs, version=VERSION):
    return js(dict(project=project, version=version, templates=docs)) + "\n"


def legacy(name, text):
    # Both 1.9 releases used the same heading. Match the older, shorter edition too.
    base = (ASSETS / "legacy/1.9" / (name[:-3].lower() + ".txt")).read_text()
    if base.splitlines()[0] not in text.splitlines():
        return None
    if name == "AGENTS.md":
        if "## 主动查找项目来源" not in text:
            base = (
                base[: base.index("## 主动查找项目来源")]
                + base[base.index("## 工作成果自动沉淀") :]
            )
    elif "| 帮我找这个项目还缺哪些资料" not in text:
        base = (
            base[: base.index("| 帮我找这个项目还缺哪些资料")]
            + base[base.index("| 上次发出去的是哪版") :]
        )
    return base


def merge(base, local, target):
    """Reapply disjoint line edits. Never insert conflict markers into instructions."""
    if local == target or base == target or (base is None and target in local):
        return local
    if base is None:
        raise ValueError("无法识别旧模板")
    if local == base:
        return target
    lines = base.splitlines(True)

    def changes(value):
        other = value.splitlines(True)
        return [
            (i, j, other[a:b])
            for op, i, j, a, b in SequenceMatcher(
                None, lines, other, autojunk=False
            ).get_opcodes()
            if op != "equal"
        ]

    edits = changes(local)
    for change in changes(target):
        if change in edits:
            continue
        i, j, _ = change
        for a, b, _ in edits:
            if max(a, i) < min(b, j) or a == b == i == j or a < i < b or i < a < j:
                raise ValueError(f"旧模板第 {i+1} 至 {max(i+1,j)} 行与项目改动重叠")
        edits.append(change)
    for i, j, replacement in sorted(edits, reverse=True):
        lines[i:j] = replacement
    return "".join(lines)


def read(root, name):
    p = within(root, name)
    if not p.exists():
        return None
    require(p.is_file(), "不是普通文件 " + name)
    return p.read_bytes().decode()


def fingerprint(text):
    return "new" if text is None else digest(text.encode())


def migrate(root, c, apply=False):
    if not apply:
        return plan(root, c, False)
    with lock(root):
        require(config(root) == c, "配置发生变化")
        require(
            c["project"] not in registry() or registered(root, c), "项目目录身份不匹配"
        )
        with database(root, c):
            return plan(root, c, True)


def plan(root, c, apply):
    latest = target_version(c)
    target = templates(latest)
    old = read(root, STATE)
    state = json.loads(old) if old is not None else None
    if old is not None:
        require(
            isinstance(state, dict)
            and state.get("project") == c["project"]
            and isinstance(state.get("templates"), dict)
            and all(
                isinstance(state["templates"].get(n), str)
                and state["templates"][n].strip()
                for n in DOCS
            ),
            "项目模板记录异常",
        )
        version = state["version"]
        require(
            re.fullmatch(r"\d+\.\d+", version)
            and tuple(map(int, version.split(".")))
            <= tuple(map(int, latest.split("."))),
            "不支持降级，请更新共享技能",
        )
    else:
        version = "legacy"
    result = dict(
        current=version, target=latest, write=[], conflicts={}, applied=False
    )
    before, after = {}, {}
    for name in DOCS:
        text = read(root, name)
        before[name] = text
        if text is None:
            result["conflicts"][name] = "文件缺失，先核实是否主动删除"
            continue
        base = state["templates"][name] if state else legacy(name, text)
        try:
            updated = merge(base, text, target[name])
            if updated != text:
                after[name] = updated
        except ValueError as exc:
            result["conflicts"][name] = str(exc)
    dirs = []
    for name in DIRS:
        path = within(root, name)
        if not path.exists():
            dirs.append(name)
        elif not path.is_dir():
            result["conflicts"][name] = "目录被文件占用"
    # Only add explicitly supported, disabled defaults. Preserve YAML comments
    # and refuse formats where appending would change any existing setting.
    expected_config = c
    if "review" not in c:
        raw = read(root, CFG)
        expected_config = dict(
            c, review=dict(enabled=False, mode="report_only", sources=[])
        )
        updated = (
            raw.rstrip("\n")
            + "\nreview:\n  enabled: false\n  mode: report_only\n  sources: []\n"
        )
        try:
            require(load(updated) == expected_config, "配置含义变化")
        except Exception:
            result["conflicts"][CFG] = "无法无损补充 review，请核对配置格式"
        else:
            before[CFG] = raw
            after[CFG] = updated
    before[STATE] = old
    new = snapshot(c["project"], target, latest)
    if new != old:
        after[STATE] = new
    result["write"] = dirs + list(after)
    if not apply or result["conflicts"]:
        return result
    if not result["write"]:
        if not within(root, local_git.STATE).exists():
            result["git"] = local_git.optional(local_git.snapshot, root, c, "建立项目知识基线")
        return result

    parent = within(root, ".workspace/backups")
    parent.mkdir(exist_ok=True, mode=0o700)
    folder = Path(tempfile.mkdtemp(prefix="upgrade-", dir=parent))
    result["backup"] = str(folder.relative_to(root))
    atomic(folder / "before.json", js(dict(files=before, directories=dirs)), "new")
    result["git_before"] = local_git.optional(
        local_git.snapshot, root, c, "升级前保存项目知识 " + version
    )
    created, attempted = [], []
    try:
        for name in dirs:
            p = within(root, name)
            if not p.parent.exists():
                p.parent.mkdir(mode=0o700)
                created.append(p.parent)
            p.mkdir(mode=0o700)
            created.append(p)
        for name, text in after.items():
            attempted.append(name)
            atomic(within(root, name), text, fingerprint(before[name]))
        require(config(root) == expected_config, "配置发生变化")
        for name, expected in {**before, **after}.items():
            require(read(root, name) == expected, "升级回读失败 " + name)
        require(all(within(root, d).is_dir() for d in DIRS), "升级目录缺失")
    except Exception as exc:
        failed = []
        for name in reversed(attempted):
            try:
                p = within(root, name)
                if fp(p) == fingerprint(before[name]):
                    continue
                require(fp(p) == fingerprint(after[name]), "升级后文件已被修改")
                if before[name] is None:
                    p.unlink()
                else:
                    atomic(p, before[name], fingerprint(after[name]))
            except Exception:
                failed.append(name)
        for path in reversed(created):
            try:
                path.rmdir()
            except OSError:
                failed.append(str(path.relative_to(root)))
        raise ValueError(
            f"升级失败，未恢复 {failed}，备份 {result['backup']}，{exc}"
        ) from exc
    result["applied"] = True
    if "error" not in result["git_before"]:
        result["git"] = local_git.optional(
            local_git.snapshot, root, expected_config, "升级工作区模板至 " + latest,
            result["git_before"].get("head"),
        )
    return result
