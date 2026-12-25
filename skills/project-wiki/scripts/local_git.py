"""Private, local-only Markdown history. Never operate on a user's Git index."""

import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from core import (
    atomic, rollback,
    config,
    database,
    digest,
    fp,
    js,
    lock,
    registered,
    registry,
    require,
    within,
)

STATE = ".workspace/local-git.json"
ISOLATED = ".workspace/history/.git"
BRANCH = "refs/heads/workspace"


def settings(root, c):
    p = within(root, STATE)
    state = json.loads(p.read_text()) if p.exists() else {"project": c["project"]}
    require(isinstance(state, dict) and type(state.get("enabled", True)) is bool, "Git 设置无效")
    require(state["project"] == c["project"], "Git 项目编号不符")
    require(state.get("directory") in (None, ".git", ISOLATED), "Git 位置异常")
    return state


def allowed(name):
    p = Path(name)
    return name in ("README.md", "AGENTS.md") or (
        p.suffix == ".md"
        and p.parts[:1] in (("knowledge",), (".agents",))
        and not any(x.startswith(".") for x in p.parts[1:])
        and not any(x in ("node_modules", "__pycache__") for x in p.parts)
    )


def files(root):
    paths = ["AGENTS.md", "README.md"]
    for base in ("knowledge", ".agents"):
        start = within(root, base)
        if base == ".agents" and not start.exists():
            continue
        require(start.is_dir(), "快照目录不可用 " + base)
        for folder, dirs, names in os.walk(start, onerror=raise_io):
            path = Path(folder)
            if ".git" in dirs or ".git" in names:
                dirs.clear()
                continue
            dirs[:] = [
                n for n in dirs if not n.startswith(".") and not (path / n).is_symlink()
            ]
            paths.extend(
                str((path / n).relative_to(root))
                for n in names
                if not (path / n).is_symlink()
            )
    result = {}
    for name in sorted(paths):
        if not allowed(name):
            continue
        p = within(root, name)
        if p.is_file():
            raw = p.read_bytes()
            require(b"\x00" not in raw, "Markdown 含二进制内容 " + name)
            result[name] = hashlib.sha1(b"blob %d\0" % len(raw) + raw).hexdigest()
    return result


def raise_io(exc):
    raise exc


def git(root, directory, *args, data=None, index=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_OPTIONAL_LOCKS="0",
        GIT_TERMINAL_PROMPT="0",
        GIT_LITERAL_PATHSPECS="1",
        GIT_AUTHOR_NAME="Workspace",
        GIT_COMMITTER_NAME="Workspace",
        GIT_AUTHOR_EMAIL="workspace@localhost",
        GIT_COMMITTER_EMAIL="workspace@localhost",
    )
    if index:
        env["GIT_INDEX_FILE"] = str(index)
    cmd = [
        "git",
        "-c",
        "core.hooksPath=/dev/null",
        "-c",
        "core.fsmonitor=false",
        "-c",
        "core.autocrlf=false",
        "-c",
        "gc.auto=0",
        "-c",
        "maintenance.auto=false",
    ]
    if directory:
        cmd += ["--git-dir=" + str(directory), "--work-tree=" + str(root)]
    p = subprocess.run(
        cmd + list(args),
        cwd=root,
        env=env,
        input=data or b"",
        capture_output=True,
        timeout=60,
    )
    require(
        p.returncode == 0, p.stderr.decode(errors="replace")[:240] or "Git 操作失败"
    )
    return p.stdout


def initialize(root, state):
    require(shutil.which("git"), "未找到 Git，工作区仍可使用")
    isolated = any(os.path.lexists(p / ".git") for p in (root, *root.parents))
    name = ISOLATED if isolated else ".git"
    directory = within(root, name)
    require(not directory.exists(), "已存在其他 Git 历史")
    git(
        root,
        None,
        "init",
        "--quiet",
        "--template=",
        "--object-format=sha1",
        "--initial-branch=workspace",
        str(directory.parent),
    )
    (directory / "info").mkdir(exist_ok=True)
    atomic(
        directory / "info/exclude",
        "*\n!*/\n!/AGENTS.md\n!/README.md\n!/knowledge/**/*.md\n!/.agents/**/*.md\n/.workspace/\n/work/\n",
        "new",
    )
    atomic(directory / "workspace-id", state["project"], "new")
    state["directory"] = name
    dest = within(root, STATE)
    atomic(dest, js(state), fp(dest))


def tree(root, directory, revision):
    result = {}
    if revision:
        for row in git(root, directory, "ls-tree", "-rz", revision).split(b"\0"):
            if row:
                info, path = row.split(b"\t", 1)
                mode, kind, h = info.decode().split()
                name = path.decode()
                require(
                    kind == "blob" and mode == "100644" and allowed(name),
                    "历史含非托管内容",
                )
                result[name] = h
    return result


def repository(root, state):
    require(state.get("directory"), "尚未建立本地历史")
    d = within(root, state["directory"])
    require(
        within(d, "workspace-id").read_text() == state["project"],
        "本地历史不属于该项目",
    )
    require(
        git(root, d, "symbolic-ref", "HEAD").decode().strip() == BRANCH,
        "当前不在工作区分支",
    )
    require(not git(root, d, "remote").strip(), "检测到远程配置，已暂停工作区快照")
    require(
        not any(
            (d / x).exists()
            for x in (
                "MERGE_HEAD",
                "rebase-merge",
                "rebase-apply",
                "CHERRY_PICK_HEAD",
                "REVERT_HEAD",
            )
        ),
        "Git 操作尚未结束",
    )
    head = git(root, d, "for-each-ref", "--format=%(objectname)", BRANCH)
    return d, head.decode().strip()


def changes(old, new):
    return sorted(n for n in old.keys() | new.keys() if old.get(n) != new.get(n))


def inspect(root, c):
    state = settings(root, c)
    result = dict(
        enabled=state.get("enabled", True),
        directory=state.get("directory"),
        available=bool(shutil.which("git")),
    )
    if result["enabled"] and result["directory"]:
        d, head = repository(root, state)
        result.update(
            head=head,
            changed=changes(tree(root, d, head), files(root)),
            staged=bool(git(root, d, "diff", "--cached", "--name-only", "-z")),
        )
    return result


def snapshot(root, c, message, expected=None):
    state = settings(root, c)
    if not state.get("enabled", True):
        return {"enabled": False}
    require(
        message.strip() and len(message) <= 200 and "\n" not in message,
        "请用一行说明业务变化",
    )
    if not state.get("directory"):
        require(not expected, "历史已变化，请重新核对")
        initialize(root, state)
    d, head = repository(root, state)
    require(expected is None or head == expected, "历史已变化，请重新核对")
    current = files(root)
    previous = tree(root, d, head)
    changed = changes(previous, current)
    require(
        not git(root, d, "diff", "--cached", "--name-only", "-z"),
        "存在手工暂存，未提交",
    )
    if not changed:
        return dict(head=head, changed=[], committed=False)
    # Reserve the real index; stage only exact paths in a fresh private index.
    index = within(d, "index.lock")
    with index.open("xb"):
        pass
    try:
        # A user may have staged files between the first check and index.lock.
        require(not git(root, d, "diff", "--cached", "--name-only", "-z"),
                "存在手工暂存，未提交")
        with tempfile.TemporaryDirectory(dir=d) as tmp:
            scratch = Path(tmp) / "index"
            # Store exact bytes, independent of checkout filters and executable bits.
            for name in changed:
                if name in current:
                    raw = within(root, name).read_bytes()
                    oid = git(root, d, "hash-object", "-w", "--stdin", data=raw)
                    require(oid.decode().strip() == current[name], "文件已变化 " + name)
            git(root, d, "update-index", "-z", "--index-info", index=scratch,
                data=b"".join(
                    f"100644 {oid}\t{name}\0".encode() for name, oid in current.items()
                ))
            new = git(root, d, "write-tree", index=scratch).decode().strip()
            require(
                tree(root, d, new) == current and files(root) == current,
                "内容、模式或路径发生变化，已停止提交",
            )
            parent = ["-p", head] if head else []
            commit = (
                git(root, d, "commit-tree", new, *parent, "-m", message)
                .decode()
                .strip()
            )
            require(repository(root, state) == (d, head), "历史发生变化")
            os.replace(scratch, index)
            git(root, d, "update-ref", BRANCH, commit, head or "0" * 40)
            try:
                os.replace(index, d / "index")
            except OSError:
                # Undo only our own ref update if installing the index failed.
                if head:
                    git(root, d, "update-ref", BRANCH, head, commit)
                else:
                    git(root, d, "update-ref", "-d", BRANCH, commit)
                raise
    finally:
        index.unlink(missing_ok=True)
    return dict(head=commit, changed=changed, committed=True)


def optional(fn, *args):
    try:
        return fn(*args)
    except (
        ValueError,
        OSError,
        subprocess.SubprocessError,
        KeyError,
        TypeError,
    ) as exc:
        return {"error": str(exc)[:240]}


def set_enabled(root, c, enabled):
    state = settings(root, c)
    state["enabled"] = enabled
    path = within(root, STATE)
    atomic(path, js(state), fp(path))
    if enabled:
        return snapshot(root, c, "开启项目本地版本管理")
    return {"enabled": False}


def restore(root, c, d, head, a, db):
    from audit import INDEX, audit, validate

    require(
        a.revision and re.fullmatch("[0-9a-f]{40}", a.revision),
        "指定历史记录中的完整版本号",
    )
    git(root, d, "merge-base", "--is-ancestor", a.revision, head)
    old = tree(root, d, head)
    target = tree(root, d, a.revision)
    require(files(root) == old, "有未保存修改，请先核对并保存")
    require(not git(root, d, "diff", "--cached", "--name-only", "-z"), "存在手工暂存")
    names = changes(old, target)
    selected = sorted(set(a.path or names))
    require(set(selected) <= set(names), "指定文件没有差异")
    before, after, blocked, diffs = {}, {}, {}, {}
    for name in selected:
        path = within(root, name)
        if name not in target:
            blocked[name] = "目标版本没有此文件，保留新增内容"
            continue
        if name.startswith("knowledge/"):
            rel = name[len("knowledge/") :]
            if rel in INDEX or rel.startswith(
                ("deliverables/", "tasks/", "preferences/")
            ):
                blocked[name] = "索引随详情重建，成果、任务和偏好须按对应流程核对"
                continue
        require(path.parent.is_dir(), "请先核对缺失目录 " + name)
        text = git(root, d, "cat-file", "blob", target[name]).decode()
        original = path.read_bytes().decode() if path.exists() else None
        if name.startswith("knowledge/"):
            doc, _ = validate(rel, text)
            require(
                doc.get("x-pw-scope", {}).get("project", c["project"]) == c["project"],
                "恢复目标项目不符",
            )
            if doc["type"] in ("Task", "Preference") or (
                original and validate(rel, original)[0]["type"] != doc["type"]
            ):
                blocked[name] = "请按任务、偏好或类型变更流程处理"
                continue
        if name == "AGENTS.md" and re.findall(
            r"^# 个人项目工作约定 .*", text, re.M
        ) != re.findall(r"^# 个人项目工作约定 .*", original or "", re.M):
            blocked[name] = "不跨模板版本恢复工作规则"
            continue
        before[name] = original
        after[name] = text
        diffs[name] = "".join(
            difflib.unified_diff(
                (original or "").splitlines(True), text.splitlines(True), name, name
            )
        )
    token = digest(
        js([c["project"], head, a.revision, selected, blocked, after]).encode()
    )
    result = dict(
        head=head,
        target=a.revision,
        skipped=blocked,
        diff=diffs,
        confirmation=token,
        applied=False,
    )
    if a.apply is None:
        return result
    require(a.apply == token and after, "预览过期或没有可恢复的文件")
    # Keep the live SQLite history. Rebuild only derived indexes, then audit all
    # current references and artifacts before committing the new version.
    baseline = audit(root, c, db, "full", False)
    require(
        not baseline["errors"] and not any(n in baseline["issues"] for n in INDEX),
        "先处理索引或校验异常",
    )
    require(not baseline.get("work", {}).get("pages"),
            "请先核对待登记成果并运行 work --apply，再恢复知识")
    for n in INDEX:
        p = within(root, "knowledge/" + n)
        before["knowledge/" + n] = p.read_bytes().decode() if p.exists() else None
    written = {}
    try:
        require(files(root) == old and config(root) == c, "工作区已变化")
        for n, text in after.items():
            atomic(
                within(root, n),
                text,
                "new" if before[n] is None else digest(before[n].encode()),
            )
            written[n] = digest(text.encode())
        check = audit(root, c, db, "write", False)
        require(
            not check["errors"] and not any(n in check["issues"] for n in INDEX),
            "恢复后索引异常",
        )
        applied = audit(root, c, db, "write", True, written=written)
        require(not applied["errors"], "恢复后重建索引失败")
        final = audit(root, c, db, "full", False)
        new_issues = {
            k: v for k, v in final["issues"].items() if v != baseline["issues"].get(k)
        }
        require(
            not final["errors"]
            and not new_issues
            and not set(INDEX).intersection(final["proposed"]),
            "恢复后校验异常 " + str(final["errors"] or new_issues or final["proposed"])[:160],
        )
        require(
            all(fp(within(root, n)) == h for n, h in written.items()),
            "恢复期间内容已变化",
        )
        require(
            set(changes(old, files(root))) <= set(written), "出现其他修改，停止恢复"
        )
        require(settings(root, c).get("enabled", True), "恢复期间已停用版本管理")
        result.update(
            applied=True,
            issues=final["issues"],
            checked=len(final["checked"]),
            snapshot=snapshot(root, c, "恢复项目知识至 " + a.revision[:12], head),
        )
        return result
    except Exception:
        rollback(root, before, written)
        raise


def arguments(sp):
    p = sp.add_parser("versions", help="本地 Git 历史与恢复")
    actions = p.add_subparsers(dest="action", required=True)
    for action in ("on", "off", "status", "log"):
        actions.add_parser(action)
    p = actions.add_parser("save")
    p.add_argument("message")
    p.add_argument("--expected", help="开工时的 Git HEAD")
    p = actions.add_parser("restore")
    p.add_argument("revision")
    p.add_argument("--path", action="append")
    p.add_argument("--apply", metavar="CONFIRMATION")


def run(root, c, a):
    write = a.action in ("on", "off", "save") or (
        a.action == "restore" and a.apply is not None
    )
    with lock(root), database(root, c, write) as db:
        require(
            config(root) == c
            and (c["project"] not in registry() or registered(root, c)),
            "项目身份或配置已变化",
        )
        if a.action in ("on", "off"):
            return set_enabled(root, c, a.action == "on")
        if a.action == "status":
            return inspect(root, c)
        state = settings(root, c)
        require(state.get("enabled", True), "已停用本地版本管理")
        if a.action == "save":
            result = snapshot(root, c, a.message, a.expected)
            if result["committed"]:
                # Report any concurrent edit without retrying a completed commit.
                after = optional(inspect, root, c)
                result["verified"] = (
                    after.get("head") == result["head"]
                    and not after.get("changed") and not after.get("staged")
                )
                if not result["verified"]:
                    result["after"] = after
            return result
        d, head = repository(root, state)
        if a.action == "log":
            rows = (
                git(root, d, "log", "--format=%H%x09%aI%x09%s", "-100")
                .decode()
                .splitlines()
                if head
                else []
            )
            return {
                "versions": [
                    dict(zip(("id", "at", "message"), row.split("\t", 2)))
                    for row in rows
                ]
            }
        return restore(root, c, d, head, a, db)
