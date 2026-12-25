"""Set up local self-checks by default. Source polling and Agent review are opt-in."""

import argparse, sys, json, os, io, shutil, re
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]
from core import (
    HOME,
    CFG, has_route, workspace_root,
    YAML,
    require,
    config,
    fp, digest,
    atomic,
    within,
    now,
    register,
    registered,
    registry,
    init,
    load,
    database,
    lock,
    binding,
    js,
)
import local_git
from pw import check
from takeover import discover

from upgrade import target_version, DOCS, DIRS, STATE, migrate, snapshot, templates
PAGES = [
    "knowledge/" + n
    for n in ("index.md", "people/index.md", "tasks/index.md", "sources/index.md", "skills/index.md", "project.md")
]


def dump(d):
    y = YAML()
    y.width = 1000
    out = io.StringIO()
    y.dump(d, out)
    return out.getvalue()


def require_target(root):
    require(
        root != Path.home()
        and root != Path("/")
        and SKILL.parent.parent != root
        and SKILL.parent.parent not in root.parents,
        "请从独立目标项目运行",
    )


def new_project(parent):
    require_target(parent)
    require(not within(parent, ".workspace").exists()
            and all(item["path"] != str(parent) for item in registry().values()),
            "发现旧工作区痕迹，先核对原配置及备份")
    if parent.name == "agent":
        outer = within(parent.parent, "AGENTS.md")
        require(not outer.is_file() or not has_route(outer.read_text()),
                "当前是已有 agent/，请先核对缺失的配置")
    child = within(parent, "agent")
    require(not child.exists() or (child.is_dir() and not any(child.iterdir())),
            "agent/ 已有内容，保留原样，请先核实用途")
    rules = within(parent, "AGENTS.md")
    require(not rules.exists() or rules.is_file(), "AGENTS.md 不是普通文件")
    raw = rules.read_bytes() if rules.exists() else None
    body = raw.decode("utf-8") if raw is not None else ""
    require(not has_route(body)
            and "# 个人项目工作约定 · " not in body,
            "已有工作区规则，请核对原配置，勿重复初始化")
    return child, (rules, body, "new" if raw is None else digest(raw))


def prepare(root, a, entrance=None):
    require_target(root)
    require(
        re.fullmatch("[A-Za-z0-9_-]{1,80}", a.id),
        "使用字母数字下划线或短横线作为项目编号",
    )
    if a.id in registry():
        require(registered(root, {"project": a.id}), "同一编号已由另一个项目登记")
    for key, item in registry().items():
        require(item["path"] != str(root) or key == a.id, "此路径已绑定另一项目")
    existing = within(root, CFG).exists()
    if existing:
        c = config(root)
        require(c["project"] == a.id, "已有配置的项目身份不同")
    else:
        c = load((SKILL / "assets/sources.yaml").read_text())
        c["project"] = a.id
        if entrance:
            c["layout"] = "agent"
        else:
            c["discovery"].pop("directory", None)
            c["maintenance"].pop("cadence", None)
        if a.no_maintenance:
            c["maintenance"].update(enabled=False, repair_mode="report_only")
    enroll = not existing and c["maintenance"]["enabled"] is True
    for d in DIRS:
        p = within(root, d)
        require(not p.exists() or p.is_dir(), "目录冲突 " + d)
    files = {}
    conflicts = []
    preserved = []
    stamp = now()
    version = target_version(c)
    docs = templates(version)
    for name in list(DOCS) + PAGES:
        p = within(root, name)
        raw = docs[name] if name in docs else (
            (SKILL / "assets/workspace" / name)
            .read_text()
            .replace("{{created_at}}", stamp)
        )
        before = fp(p) if p.is_file() else "new"
        if p.exists():
            require(p.is_file(), "文件冲突 " + name)
            if existing or p.read_text() == raw:
                preserved.append(name)
                continue
            if name in DOCS and a.merge_docs:
                # Keep previous instructions as inert input, never as active rules.
                pending = ".workspace/pending-" + name + ".txt"
                if within(root, pending).exists():
                    conflicts.append(pending)
                    continue
                files[pending] = (p.read_bytes().decode(), "new")
            else:
                conflicts.append(name)
                continue
        files[name] = (raw, before)
    dbfile = within(root, ".workspace/state.sqlite")
    if dbfile.exists():
        require(existing, "存在无配置状态库，先核实历史")
        with database(root, c):
            pass
    elif existing and not a.resume:
        conflicts.append("已有配置但缺少数据库，先核对是否有备份")
    ignore = within(root, ".workspace/.gitignore")
    if not ignore.exists():
        files[".workspace/.gitignore"] = ("*\n!.gitignore\n", "new")
    else:
        require(
            "*" in ignore.read_text().splitlines(),
            "请确认 .workspace 运行数据已排除版本控制",
        )
    if not existing:
        # Activate only after the local preview and registry write both succeed.
        c["maintenance"]["enabled"] = False
        files[CFG] = (dump(c), "new")
        require(not within(root, STATE).exists(), "已有模板记录，先核实原项目")
        files[STATE] = (snapshot(a.id, docs, version), "new")
    upgrade = migrate(root, c) if existing and dbfile.exists() else None
    if upgrade:
        conflicts.extend(upgrade["conflicts"])
        preserved = [n for n in preserved if n not in upgrade["write"]]
    if entrance:
        rules, body, expected = entrance
        block = (SKILL / "assets/workspace/project-agents.txt").read_text().replace("{{project}}", a.id)
        paths, excluded, errors = discover(root.parent, managed=False, human=True)
    else:
        paths, excluded, errors = discover(root)
    result = {
        "local_git": not a.no_git and local_git.settings(root,c).get("enabled", True),
        "source_guide": "setup discover",
        "takeover": {
            "outside_work": len(paths),
            "excluded": len(excluded),
            "unreadable": errors,
            "next": "pw takeover",
        },
        "root": str(root),
        "layout": c.get("layout", "flat"),
        "parent_rules": ("create" if expected == "new" else "append") if entrance else None,
        "project": a.id,
        "upgrade": upgrade,
        "write": sorted(set(files).union(upgrade["write"] if upgrade else [])),
        "keep": preserved,
        "conflicts": conflicts,
        "new_database": not dbfile.exists(),
        "enroll_maintenance": enroll,
        "applied": False,
    }
    if not a.apply:
        return result
    require(not conflicts, "请先处理冲突 " + str(conflicts))
    if upgrade and a.no_git:
        with lock(root):
            local_git.set_enabled(root, c, False)
    if upgrade:
        result["upgrade"] = migrate(root, c, True)
        require(not result["upgrade"]["conflicts"], "项目有变化，请重新预览")
        c = config(root)
    if entrance:
        require(not existing and fp(rules) == expected, "目录或入口已变化，请重新预览")
        if not root.exists():
            root.mkdir(mode=0o700)
        require(not root.is_symlink() and not any(root.iterdir()), "agent/ 已变化")
    for d in DIRS:
        within(root, d).mkdir(mode=0o700, parents=True, exist_ok=True)
    for n, (raw, old) in files.items():
        atomic(within(root, n), raw, old)
    if not dbfile.exists():
        init(root, c)
    if entrance:
        atomic(rules, body + ("\n\n" if body else "") + block, expected, preserve_mode=True)
    result["applied"] = True
    file = within(root, CFG)
    original = fp(file)
    require(config(root) == c, "配置有变化，请重读")
    result["preview"] = check(root, c, report=True, force_full=True)
    if enroll and not result["preview"]["errors"]:
        register(root, c, True)
        c["maintenance"]["enabled"] = True
        atomic(file, dump(c), original)
        require(config(root) == c and registered(root, c), "自检登记回读失败")
        result["schedule"] = "需核实共享计划及下次运行时间"
    from readiness import inspect

    with database(root, c) as db:
        result["readiness"] = inspect(root, c, db)
    with lock(root):
        if not upgrade:
            if a.no_git:
                local_git.set_enabled(root, c, False)
            result["initial_snapshot"] = local_git.optional(
                local_git.snapshot, root, c, "初始化项目知识与工作规则"
            )
        result["git"] = local_git.optional(local_git.inspect, root, c)
    result["next"] = (
        "仅完成目录准备。除明确只搭空架外，补问项目和来源，逐渠道查原件，"
        "用 pw coverage --plan 按授权列范围，--record 登记原件、线索和基准题，--next 逐批查完。核实行动、分工和成果，逐专题验收并用 pw rehearsal 试做续办，用 pw benchmark 验证对话，再检查 pw readiness --full 的 takeover_ready。"
    )
    return result


def bind(root, c, a):
    from channels import probe

    require(not c["sync"]["enabled"], "请先暂停本项目同步")
    require(re.fullmatch("[a-zA-Z0-9_-]{1,64}", a.alias), "别名无效")
    if a.kind == "files":
        require(a.directory and a.sample, "需要指定获准目录与已知样本文件")
        path = Path(a.directory).expanduser().resolve(strict=True)
        require(
            path.is_dir()
            and path != root
            and root not in path.parents
            and path not in root.parents,
            "输入目录须独立于项目",
        )
        sample = within(path, a.sample)
        require(sample.is_file(), "找不到已知文件")
        auth = binding(path)
        name = "folders.json"
        source = {"kind": "files", "root_ref": a.alias}
    else:
        require(
            a.account and a.scope and a.sample, "需要本人身份、授权范围和已知样本 ID"
        )
        auth = {"kind": a.kind, "account": a.account, "scope": a.scope}
        if a.kind in ("feishu", "feishu-folder"):
            require(
                (
                    a.scope.startswith("oc_")
                    if a.kind == "feishu"
                    else re.fullmatch(r"[A-Za-z0-9_-]+", a.scope)
                )
                and a.account.startswith("ou_"),
                "请核实用户和会话 ID",
            )
            auth.update(profile=a.profile, cli=shutil.which("lark-cli"))
            require(auth["cli"], "找不到 lark-cli")
        else:
            require(a.tenant and a.client and a.cloud, "缺少租户、应用或云环境")
            auth.update(tenant=a.tenant, client=a.client, cloud=a.cloud)
        probe(auth, a.sample, interactive=a.login)
        name = "channels.json"
        source = {"kind": a.kind, "account_ref": a.alias}
    if not a.apply:
        return {"verified": True, "source": source, "bound": False}
    HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    with lock(HOME):
        path = HOME / name
        sig = fp(path)
        records = json.loads(path.read_text()) if path.exists() else {}
        group = records.setdefault(c["project"], {})
        require(
            a.alias not in group or group[a.alias] == auth,
            "别名已绑定其他来源，请使用新别名",
        )

        def same(v):
            if name == "folders.json":
                left, right = Path(auth["path"]), Path(v["path"])
                return left == right or left in right.parents or right in left.parents
            return v["kind"] == auth["kind"] and v["scope"] == auth["scope"]

        require(
            not any(k != a.alias and same(v) for k, v in group.items()),
            "相同范围已经绑定",
        )
        require(
            not any(
                k != c["project"] and any(same(v) for v in m.values())
                for k, m in records.items()
            ),
            "来源与另一项目重叠，需先拆分",
        )
        group[a.alias] = auth
        atomic(path, js(records) + "\n", sig)
    if not registered(root, c):
        register(root, c, False)
    if source not in c["seed_sources"]:
        c["seed_sources"].append(source)
    return {"verified": True, "source": source, "bound": True}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sp = p.add_subparsers(dest="op", required=True)
    sp.add_parser("doctor")
    sp.add_parser("discover", help="从本项目本地资料提取候选渠道，不访问外部账号")
    a = sp.add_parser("init")
    a.add_argument("--id", required=True)
    a.add_argument("--no-git", action="store_true", help="不启用本地 Git 快照")
    a.add_argument("--no-maintenance", action="store_true", help="新项目不加入定期自检")
    for opt in ["apply", "merge-docs", "resume"]:
        a.add_argument("--" + opt, action="store_true")
    a = sp.add_parser("bind")
    a.add_argument(
        "kind",
        choices=["feishu", "outlook", "files", "feishu-folder", "outlook-folder"],
    )
    for opt in [
        "alias",
        "sample",
        "scope",
        "account",
        "profile",
        "client",
        "tenant",
        "directory",
    ]:
        a.add_argument("--" + opt, required=opt in ["alias", "sample"])
    a.add_argument("--cloud", choices=["cn", "global"])
    a.add_argument("--login", action="store_true")
    a.add_argument("--apply", action="store_true")
    a = sp.add_parser("set")
    a.add_argument("feature", choices=["sync", "maintenance", "review"])
    a.add_argument("state", choices=["on", "off"])
    a.add_argument("--mode", choices=["safe", "report_only"])
    a.add_argument("--source", action="append", default=[])
    a = sp.add_parser("service")
    a.add_argument("action", choices=["plan", "install", "status", "remove"])
    a = p.parse_args()
    root = Path.cwd().resolve()
    if a.op == "doctor":
        return {
            "python": sys.version.split()[0],
            "system": sys.platform,
            "git": bool(shutil.which("git")),
            "lark-cli": bool(shutil.which("lark-cli")),
            "wecom-cli": bool(shutil.which("wecom-cli")),
            "pwsh": bool(shutil.which("pwsh")),
            "graph_env": (HOME / "graph-env/bin/python").is_file(),
            "registry": (HOME / "projects.json").exists(),
            "templates": (SKILL / "assets/workspace/project-agents.txt").is_file() and all(
                (SKILL / "assets/workspace" / n).is_file() for n in list(DOCS) + PAGES
            ),
            "linked": {
                SKILL.name: (
                    Path(os.getenv("CODEX_HOME", Path.home() / ".codex"))
                    / "skills" / SKILL.name
                ).resolve() == SKILL,
            },
        }
    if a.op == "service":
        from service import manage

        return manage(a.action)
    root = workspace_root(root)
    if a.op == "init":
        if within(root, CFG).exists():
            return prepare(root, a)
        child, entrance = new_project(root)
        return prepare(child, a, entrance)
    file = within(root, CFG)
    if a.op == "discover" and not file.exists():
        from source_guide import guide

        new_project(root)
        return guide(root, None)
    original = fp(file)
    c = config(root)
    with database(root, c):
        pass
    require(c["project"] not in registry() or registered(root, c), "项目目录身份不匹配")
    if a.op == "discover":
        from source_guide import guide

        return guide(root, c["project"])
    if a.op == "bind":
        result = bind(root, c, a)
        if not a.apply:
            return result
    else:
        enabled = a.state == "on"
        require(
            not a.source or (a.feature == "review" and enabled),
            "仅开启项目复核时指定来源",
        )
        if a.feature == "review":
            selected = []
            for alias in sorted(set(a.source)):
                matches = [
                    s
                    for s in c["seed_sources"]
                    if s.get("account_ref", s.get("root_ref")) == alias
                ]
                require(
                    c["sync"]["enabled"] and len(matches) == 1,
                    "复核来源须已启用同步且别名唯一",
                )
                selected.extend(matches)
            c["review"] = dict(
                enabled=enabled, mode=a.mode or "report_only", sources=selected
            )
        elif enabled:
            if a.feature == "maintenance":
                report = check(root, c, report=True, force_full=True)
                require(not report["errors"], "试跑有错误，请先检查")
                c[a.feature]["repair_mode"] = a.mode or "safe"
            else:
                require(c["seed_sources"], "先绑定并验证至少一个来源")
                for src in c["seed_sources"]:
                    local = src["kind"] == "files"
                    where = HOME / ("folders.json" if local else "channels.json")
                    refs = json.loads(where.read_text())[c["project"]]
                    require(
                        src["root_ref" if local else "account_ref"] in refs,
                        "来源未绑定",
                    )
        c[a.feature]["enabled"] = enabled
        register(
            root, c, c["maintenance"]["enabled"] is True, review=a.feature == "review"
        )
        result = {"feature": a.feature, "enabled": enabled}
        if a.feature == "review":
            result.update(c["review"])
    require(fp(file) == original, "配置有变化，请重读")
    if config(root) != c:
        atomic(file, dump(c), original)
    require(config(root) == c, "配置回读失败")
    return result


if __name__ == "__main__":
    try:
        result = main()
        print(js(result))
        if result.get("preview", {}).get("errors"):
            sys.exit(1)
    except Exception as e:
        print(
            js(
                {
                    "error": type(e).__name__,
                    "reason": (
                        str(e)[:200]
                        if type(e) == ValueError
                        else "请核对本机依赖、登录和授权范围"
                    ),
                }
            ),
            file=sys.stderr,
        )
        sys.exit(2)
