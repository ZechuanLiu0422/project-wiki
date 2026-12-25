"""OKF 0.3 local checks. Never follow external resources or edit evidence."""

import json
from copy import deepcopy
from functools import lru_cache
import directory
import commitments
import insights
import deliverables
import vault
import source_index
import project_skills
from quality import signals, understanding, validate_understanding
from changes import validate_changes
from lifecycle import phase, replacement, validate_window, validate_mapping
from core import (
    Path,
    os,
    load,
    require,
    date,
    due_order,
    now,
    display_due, urgency,
    meta,
    save,
    fp, digest,
    within,
    config,
    guard,
    ask,
    js,
    atomic,
    re,
)
from urllib.parse import quote, unquote, urlsplit
from collections import defaultdict
from posixpath import normpath, relpath
from html import escape
from difflib import unified_diff

STATES = {
    "open": "待我处理",
    "awaiting_me": "待我处理",
    "awaiting_other": "等对方",
    "doing": "进行中",
    "done": None,
    "cancelled": None,
}
RESERVED = ("index.md", "log.md")
INDEX = (
    "index.md",
    "people/index.md",
    "tasks/index.md",
    source_index.INDEX,
    project_skills.INDEX,
)
OUTCOMES = {"sent", "accepted", "approved", "delivered", "completed"}


def evidence_key(src):
    return js(
        [
            src["resource"],
            src["x-pw-locator"],
            src.get("x-pw-sha256") or src.get("x-pw-revision"),
        ]
    )


def task_transition(d, previous, authorization, automatic):
    """An instruction, a draft, and an actual result are different events."""
    state = d["x-pw-state"]
    terminal = state in ("done", "cancelled")
    if previous:
        condition = ("x-pw-done-when", "x-pw-required-event")
        if automatic or terminal:
            require(
                all(previous.get(k) == d.get(k) for k in condition),
                "不能在后台或结项时更换完成条件",
            )
        fields = (
            "x-pw-state",
            "x-pw-due",
            "x-pw-milestones",
            "x-pw-owner",
            "x-pw-next",
            "x-pw-result-source",
        )
        if all(previous.get(k) == d.get(k) for k in fields):
            return
    if not terminal and not automatic:
        return
    ref = d.get("x-pw-result-source" if terminal else "x-pw-progress-source")
    source = next((s for s in d["sources"] if s["id"] == ref), None)
    old = (
        previous["sources"]
        if previous
        else [s for s in d["sources"] if s["id"] == authorization]
    )
    require(
        source and all(evidence_key(s) != evidence_key(source) for s in old),
        "进展或结果需要独立的新证据，不能复用交办记录",
    )
    if terminal:
        condition = d["x-pw-done-when"]
        expected = (
            condition
            if condition in OUTCOMES
            else d.get("x-pw-required-event", "completed")
        )
        if state == "cancelled":
            expected = "cancelled"
        require(
            source.get("x-pw-event") == expected,
            "结果事件须匹配任务完成条件 " + expected,
        )


def parse(raw):
    parts = re.split(r"(?m)^---\r?$", raw, maxsplit=2)
    require(len(parts) == 3 and not parts[0], "YAML 分隔符缺失")
    # Managed work pages use one JSON value per field. Parse that exact
    # representation cheaply. render() still verifies the complete source.
    if "\nx-pw-work: {" in parts[1]:
        try:
            pairs = [row.split(": ", 1) for row in parts[1].strip().split("\n")]
            d = {name: json.loads(value) for name, value in pairs}
            require(len(d) == len(pairs), "重复字段")
        except (ValueError, TypeError):
            d = load(parts[1])
    else:
        d = load(parts[1])
    require(isinstance(d, dict), "页首必须为映射")
    return d, parts[2]


def validate(name, raw):
    # Share only identical input within a CLI process. Mutable work records stay private.
    return deepcopy(_validated(name, raw))


@lru_cache(maxsize=128)
def _validated(name, raw):
    d, body = parse(raw)
    for key in ["title", "type", "description", "generated", "status", "x-pw-audience"]:
        require(d.get(key), "缺少 " + key)
    require(d["status"] in ("draft", "stable", "deprecated"), "知识生命周期无效")
    require(d["x-pw-audience"] in ("private", "internal", "selected"), "范围无效")
    expected = {"people": "Person", "tasks": "Task", "preferences": "Preference"}.get(
        name.split("/")[0]
    )
    if expected:
        require(d["type"] == expected, "类型与目录不符")
    require(d["generated"].get("by") and date(d["generated"]["at"]), "缺少生成信息")
    verified = d.get("verified", [])
    for v in verified if isinstance(verified, list) else [verified]:
        require(v.get("by") and date(v["at"]), "缺少复核依据")
    if d.get("stale_after"):
        date(d["stale_after"])
    validate_window(d)
    if d.get("superseded_by"):
        url = d["superseded_by"]
        require(
            isinstance(url, str) and url.strip() and urlsplit(url).path,
            "替代目标须指向知识页",
        )
        require(d["status"] == "deprecated", "替代指向仅用于历史页")
    ids = set()
    for src in d.get("sources", []):
        if "x-pw-stream" in src:
            source_index.identity(src)
        i = src.get("id")
        require(i and i not in ids and src.get("resource"), "来源编号重复或缺少定位")
        ids.add(i)
        require(
            src.get("x-pw-kind") and src.get("x-pw-locator") and date(src["x-pw-at"]),
            "来源缺少渠道、时间或定位",
        )
        if "x-pw-origin" in src:
            require(src["x-pw-origin"].get("channel"), "缺少获取渠道")
        if "x-pw-sha256" in src:
            require(
                re.fullmatch("[0-9a-fA-F]{64}", src["x-pw-sha256"])
                and date(src["x-pw-captured-at"]),
                "快照字段无效",
            )
    defs = re.findall(r"^\[\^([^\]]+)\]:", body, re.M)
    refs = set(re.findall(r"\[\^([^\]]+)\](?!:)", body))
    require(
        len(set(defs)) == len(defs) and refs == set(defs) and refs <= ids,
        "脚注和来源不匹配",
    )
    require(
        refs or (name == "project.md" and d["status"] == "draft" and not ids),
        "没有逐条引证",
    )
    validate_understanding(name, d, refs)
    commitments.validate(d, refs)
    insights.validate(d, refs, evidence_key)
    directory.validate(d, refs)
    if "x-pw-terms" in d:
        require(
            name == "glossary.md"
            and d["type"] == "Reference"
            and isinstance(d["x-pw-terms"], list),
            "术语表只用于 glossary.md 参考页",
        )
        for entry in d["x-pw-terms"]:
            require(
                isinstance(entry, dict)
                and entry.get("source_id") in refs
                and isinstance(entry.get("aliases"), list)
                and entry["aliases"]
                and all(
                    isinstance(v, str) and v.strip()
                    for v in [entry.get("name"), *entry["aliases"]]
                ),
                "术语须有名称、别名及引证",
            )
            validate_window(entry, fact=True)
    if "x-pw-acceptance" in d:
        require(d["type"] in ("Topic", "Decision"), "专项映射仅用于主题和决定")
        validate_mapping(d["x-pw-acceptance"], refs)
    for role in d.get("x-pw-roles", []):
        require(
            role.get("source_id") in refs and role.get("scope") and role.get("role"),
            "角色缺少范围或来源",
        )
        for field in ("valid_from", "valid_until", "observed_at"):
            if role.get(field):
                date(role[field])
    for field in ("x-pw-observations", "x-pw-facts"):
        for item in d.get(field, []):
            require(
                item.get("source_id") in refs
                and isinstance(item.get("key"), str)
                and item["key"].strip()
                and isinstance(item.get("value"), str)
                and item["value"].strip(),
                "观察或事实缺少键、值或引用",
            )
            if field == "x-pw-facts":
                validate_window(item, fact=True)
                if "end_source_id" in item:
                    require(
                        item["end_source_id"] in refs and item.get("effective_until"),
                        "终止依据须引用正文来源并注明失效时间",
                    )
            if field == "x-pw-observations":
                require(item.get("kind") in ("preference", "skill"), "未知学习类别")
                if item["kind"] == "skill":
                    signal = item.get("signal", "ordinary")
                    require(
                        signal in ("ordinary", "complex", "requested", "exception"),
                        "技能观察信号无效",
                    )
                    if "case" in item:
                        require(
                            isinstance(item["case"], str) and item["case"].strip(),
                            "独立事项编号不能为空",
                        )
                    if signal == "complex":
                        require(
                            isinstance(item.get("reason"), str)
                            and item["reason"].strip(),
                            "首次复杂流程需说明复用价值",
                        )
                    if signal == "requested":
                        require(
                            any(
                                s["id"] == item["source_id"]
                                and s.get("author") == "human:owner"
                                and s["x-pw-kind"] != "agent-output"
                                for s in d["sources"]
                            ),
                            "明确要求须来自本人",
                        )
                if item["kind"] == "preference":
                    require(
                        any(
                            s["id"] == item["source_id"]
                            and s.get("author") == "human:owner"
                            for s in d["sources"]
                        ),
                        "偏好观察须来自本人",
                    )
    validate_changes(d, refs)
    if d["type"] == "Task":
        require(
            d.get("x-pw-state") in STATES
            and d.get("x-pw-owner")
            and d.get("x-pw-done-when"),
            "任务缺少进度、归属或完成条件",
        )
        if d.get("x-pw-due"):
            date(d["x-pw-due"])
        require(d.get("x-pw-required-event", "completed") in OUTCOMES, "未知完成事件")
        if d.get("x-pw-progress-source"):
            require(d["x-pw-progress-source"] in refs, "进展缺少引证")
        if d.get("x-pw-state") in ("done", "cancelled"):
            require(d.get("x-pw-result-source") in refs, "终态缺少结果证据")
    return d, body


def target(name, url):
    if url.startswith("//") or urlsplit(url).scheme:
        return None
    part = unquote(urlsplit(url).path)
    if not part:
        return None
    rel = normpath(part[1:] if part.startswith("/") else str(Path(name).parent / part))
    require(".." not in Path(rel).parts and not Path(rel).is_absolute(), "包外引用")
    return rel


def link(t, s):
    return (
        "["
        + escape(str(s)).replace("[", "\\[").replace("]", "\\]").replace("\n", " ")
        + "]("
        + quote(t)
        + ")"
    )


def indexes(pages, base, sources, skills=project_skills.EMPTY):
    cat = []
    people = []
    tasks = defaultdict(list)
    stamp = date(now())
    for n, (d, _) in sorted(pages.items()):
        state = phase(d, stamp)
        if state in ("historical", "future", "expired"):
            continue
        title = d["title"]
        info = d["description"].replace("\n", " ")
        if n.startswith("people/"):
            people.extend(directory.index_rows(n, d, stamp, link))
        elif n.startswith("tasks/"):
            group = STATES[d["x-pw-state"]]
            if group:
                due = insights.first_due(d)
                text = display_due(due) if due else "对方未给出期限"
                owner = d["x-pw-owner"]
                tasks[group].append(
                    (
                        due_order(due).timestamp() if due else float("inf"),
                        "* "
                        + link(n[6:], title)
                        + " - "
                        + ("本人" if owner == "human:owner" else owner)
                        + " · "
                        + text
                        + " · "
                        + d.get("x-pw-next", info),
                    )
                )
        elif n != "project.md":
            if state in ("pending", "stale"):
                info = "【需复核】" + info
            cat.append("* " + link(n, title) + " - " + info)
    p = "# 人员与分工\n\n" + (
        "| 姓名 | 角色 | 事项 | 有效期 | 渠道 |\n| --- | --- | --- | --- | --- |\n"
        + "\n".join(sorted(set(people)))
        if people
        else "暂无已确认的项目分工。"
    )
    t = (
        "\n\n".join(
            "# " + k + "\n\n" + "\n".join(row for _, row in sorted(tasks[k]))
            for k in ["待我处理", "等对方", "进行中"]
            if tasks[k]
        )
        or "# 当前待办\n\n暂无已登记的活跃任务。"
    )
    root = parse(base)[0]
    require(root.get("okf_version") == "0.3", "知识包版本错误")
    require(
        base.count("<!-- catalog:start -->") == base.count("<!-- catalog:end -->") == 1,
        "导航托管区域缺失",
    )
    if skills != project_skills.EMPTY:
        cat.insert(0, "* [项目技能](skills/index.md) - 按场景查找可复用的流程")
    if any(sources.values()):
        cat.insert(0, "* [项目来源目录](sources/index.md) - 按渠道追溯事项和引证")
    section = ("# 更多项目记录\n\n" + "\n".join(cat) + "\n") if cat else ""
    raw = re.sub(
        r"(?s)(<!-- catalog:start -->\n).*?(<!-- catalog:end -->)",
        lambda m: m[1] + section + m[2],
        base,
    )
    return dict(
        zip(INDEX, (raw, p + "\n", t + "\n", source_index.render(sources), skills))
    )


def collect(k):
    files = {}
    errors = []

    def fail(e):
        raise e

    for parent, dirs, names in os.walk(k, onerror=fail):
        for part in dirs.copy() + names:
            p = Path(parent) / part
            rel = p.relative_to(k).as_posix()
            if part.startswith(".") or p.is_symlink():
                if p.is_symlink() and not part.startswith("."):
                    errors.append(rel + " 为软链接，未读取")
                if part in dirs:
                    dirs.remove(part)
            elif p.is_file():
                files[rel] = p
    return files, errors


def work_plan(
    root,
    c,
    db,
    entries=(),
    *,
    cache=None,
    full=False,
    tracked=None,
    history=None,
    states=None
):
    folder = within(root, "knowledge/deliverables")
    records = {}
    if folder.exists():
        require(folder.is_dir(), "成果目录不可用")
        for p in folder.glob("work-*.md"):
            require(not p.is_symlink() and p.is_file(), "成果页必须为普通文件")
            n = "deliverables/" + p.name
            records[n] = validate(n, p.read_text())
            require("x-pw-work" in records[n][0], "成果页格式冲突 " + n)
    require(
        set(meta(db, "work_pages", [])) <= records.keys(),
        "成果页丢失，先核实备份和历史",
    )
    if any(isinstance(e, dict) and e.get("inputs") for e in entries):
        from catalog import versions

        known = set(
            versions(
                c["project"], {n: d["x-pw-work"] for n, (d, _) in records.items()}, db
            )
        ) | set(meta(db, "receipts", {}))
        for e in entries:
            require(set(e.get("inputs", [])) <= known, "未登记的来源或版本")
    previous = meta(db, "work_cache", {})
    observed = {} if cache is None else cache
    result = deliverables.plan(
        root,
        c["project"],
        records,
        entries,
        {} if full else previous,
        observed,
        tracked,
        meta(db, "work_routes", {}),
    )
    fresh = [path for path in observed if path not in previous]
    changed = [
        path
        for path in observed
        if path in previous and observed[path][1] != previous[path][1]
    ]
    removed = sorted(previous.keys() - observed.keys())
    by_hash = defaultdict(list)
    for p in removed:
        by_hash[previous[p][1]].append(p)
    result[1]["scan"] = dict(
        added=fresh,
        changed=changed,
        removed=removed,
        reused=0 if full else sum(v == previous.get(p) for p, v in observed.items()),
        move_candidates={
            p: by_hash[observed[p][1]] for p in fresh if observed[p][1] in by_hash
        },
    )
    if states is not None:
        states.update({n: d["x-pw-work"] for n, (d, _) in records.items()})
    if history is not None:
        for src in meta(db, "receipts", {}).values():
            history.setdefault(src["sha256"], {})["source:" + src["source_id"]] = [
                src["origin"]
            ]
        for d, _ in records.values():
            state = d["x-pw-work"]
            for f in state["seen"]:
                history.setdefault(f["sha256"], {}).setdefault(f["path"], [])
            for event in state["events"]:
                if "origin" in event:
                    history[event["sha256"]][event["path"]].append(event["origin"])
        for path, (sha, _) in tracked.items():
            history.setdefault(sha, {}).setdefault(path, [])
    return result


def audit(
    root,
    c,
    db,
    mode="full",
    apply=False,
    auto=False,
    scope=None,
    entries=(),
    tracked=None,
    archive_scope=None,
    written=None,
):
    k = within(root, "knowledge")
    files, errors = collect(k)
    stamp = date(now())
    pages = {}
    hashes = {}
    issues = {}
    changes = {}
    due = set()
    refs = defaultdict(set)
    names = defaultdict(list)
    prev = meta(db, "files", {})

    def issue(n, msg):
        issues.setdefault(n, []).append(msg)

    for n, p in files.items():
        names[p.name].append(n)
        try:
            if p.suffix != ".md" or p.name in RESERVED:
                hashes[n] = fp(p)
                continue
            content = p.read_bytes()
            hashes[n] = digest(content)
            raw = content.decode()
            try:
                d, b = validate(n, raw)
            except Exception as exc:
                issue(
                    n,
                    "字段或引用异常 "
                    + (
                        str(exc)[:100]
                        if type(exc) in (ValueError, KeyError)
                        else type(exc).__name__
                    ),
                )
                continue
            pages[n] = (d, b)
            if phase(d, stamp) == "stale":
                due.add(n)
                issue(n, "已到复核时间，需查原件")
            if any(
                r.get("valid_until") and date(r["valid_until"]) <= stamp
                for r in d.get("x-pw-roles", [])
            ):
                due.add(n)
            if (
                d["status"] != "deprecated"
                and insights.first_due(d)
                and STATES.get(d.get("x-pw-state"))
                and urgency(insights.first_due(d), stamp) == "已到期"
            ):
                due.add(n)
                issue(n, "期限已到，请核实执行结果")
        except (OSError, UnicodeError):
            errors.append(n + " 读取失败")
    work_changes, work, cache = {}, None, {}
    routes = meta(db, "work_routes", {})
    if mode == "work" and tracked is None:
        tracked = {}
    if not scope and mode != "write":
        try:
            work_changes, work = work_plan(
                root, c, db, entries, cache=cache, full=mode == "full", tracked=tracked
            )
            for name, raw in work_changes.items():
                pages[name] = validate(name, raw)
                changes[name] = raw
            human = c.get("layout") == "agent"
            for path in work["pending"]:
                issue(
                    deliverables.page(routes.get(path, deliverables.matter(path, human=human))),
                    "待核实成果内容与依据 " + path,
                )
            for path in work["missing"]:
                issue(
                    deliverables.page(routes.get(path, deliverables.matter(path, human=human))),
                    "登记版本已不在原路径 " + path,
                )
        except Exception as exc:
            errors.append("成果核对失败 " + str(exc)[:180])
    changed = {n for n in set(prev) | set(hashes) if prev.get(n) != hashes.get(n)}
    for n in set(prev) - set(hashes) - set(INDEX):
        issue(n, "上次检查后文件缺失，请核实历史")
    for n, (d, b) in pages.items():
        if d.get("superseded_by"):
            try:
                replacement(
                    n, lambda path: pages[path][0] if path in pages else None, target
                )
            except ValueError as exc:
                issue(n, str(exc))
        urls = re.findall(r"\]\(([^)\n]+)\)", b)
        for url, h in (
            [(url, None) for url in urls]
            + [(s["resource"], s.get("x-pw-sha256")) for s in d.get("sources", [])]
            + [(d[key], None) for key in ("superseded_by", "resource") if d.get(key)]
        ):
            try:
                t = target(n, url)
            except ValueError:
                issue(n, "越界或无效引用")
                continue
            if not t:
                continue
            refs[t].add(n)
            if t not in files:
                candidates = names.get(Path(t).name, [])
                if (
                    url in urls
                    and not url.startswith("/")
                    and len(candidates) == 1
                    and t.endswith(".md")
                    and candidates[0] in pages
                    and candidates[0] != n
                    and t not in prev
                    and "#" not in url
                    and "?" not in url
                    and not (k / t).is_symlink()
                ):
                    src = changes.get(n, files[n].read_text())
                    newlink = quote(relpath(candidates[0], str(Path(n).parent)))
                    changes[n] = src.replace("](" + url + ")", "](" + newlink + ")")
                else:
                    issue(n, "找不到 " + t)
            elif h and hashes.get(t) != h.lower():
                issue(n, "证据指纹不符 " + t)
    if scope:
        require(scope in pages or scope in issues, "指定范围不存在")
        selected = {scope}
    elif mode == "full":
        selected = set(files) | set(issues)
    else:
        selected = changed | due | set(meta(db, "unresolved", []))
    selected.update(work_changes)
    selected.update(n for n in issues if n.startswith("deliverables/"))
    while True:
        nxt = selected.union(*(refs[t] for t in list(selected)))
        if nxt == selected:
            break
        selected = nxt
    if scope:
        selected.update(t for t, parents in refs.items() if scope in parents)
    if not scope:
        for name in ("project.md", "index.md"):
            if name not in files:
                errors.append("缺少 " + name)
        for name in INDEX:
            if name not in files:
                continue
            raw = files[name].read_text()
            if name == "index.md":
                for path in ("project.md", "people/index.md", "tasks/index.md"):
                    if "](" + path + ")" not in raw:
                        issue(name, "缺少入口 " + path)
            elif raw.startswith("---"):
                issue(name, "子索引不应有 YAML")
        for t in files:
            if t.startswith("references/") and t not in refs:
                issue(t, "未关联的证据，请核实用途")
        selected.update(n for n in issues if n.startswith("references/"))
    skills = project_skills.inspect(root, db) if not scope else None
    if (
        not scope
        and not errors
        and all(
            n in pages
            for n, p in files.items()
            if p.suffix == ".md" and p.name not in RESERVED
        )
    ):
        try:
            base = files["index.md"].read_text()
            sources = source_index.build(c["project"], pages)
            idx = indexes(pages, base, sources, project_skills.render(skills))
            empty = indexes({}, base, {})
            for n, want in idx.items():
                old = files[n].read_text() if n in files else None
                if old == want:
                    continue
                baseline = meta(db, "index:" + n)
                # Before the first write, trust only the exact empty view.
                # The root view preserves all text outside the catalog.
                if baseline is None and old == empty[n]:
                    baseline = old
                if old is not None and baseline != old:
                    issue(n, "索引存在手改或未建立基线，保留原文待合并")
                else:
                    changes[n] = want
        except Exception as e:
            errors.append("索引校验失败 " + str(e)[:80])
    elif not scope and not errors:
        errors.append("有无效详情页，未重建索引")
    selected.update(INDEX if not scope else [])
    issues = {n: v for n, v in issues.items() if n in selected}
    changes = {
        n: v
        for n, v in changes.items()
        if n in selected
        and (mode not in ("write", "work") or n in INDEX or n in work_changes)
    }
    out = {
        "mode": mode,
        "scope": scope,
        "checked": sorted(selected),
        "quality": {
            n: signals(*pages[n], stamp)
            for n in sorted(selected & pages.keys())
            if pages[n][0]["type"] in ("Topic", "Decision", "Reference")
            or pages[n][0].get("x-pw-facts")
        },
        "issues": issues,
        "errors": errors,
        "proposed": sorted(changes),
        "applied": [],
        "repair_mode": "safe" if apply else "report_only",
    }
    if "project.md" in pages and (not scope or scope == "project.md"):
        out["understanding"] = understanding(pages["project.md"][0])
    if skills is not None:
        out["skill_findings"] = project_skills.findings(skills)
    if work is not None:
        out["work"] = work
    if not apply:
        return out

    def recheck():
        if auto:
            guard(root, c)
        else:
            require(config(root) == c, "配置已变化")

    recheck()
    if not errors:
        for n, p in files.items():
            require(fp(p) == hashes[n], "检查期间文件发生变化")
        if work_changes:
            within(k, "deliverables").mkdir(exist_ok=True)
        for event in entries:
            require(
                deliverables.signature(deliverables.original(root, event["path"])) == event["sha256"],
                "写入前成果已变化",
            )
        if mode == "work":
            # A targeted record must not retain unrelated project files.
            selected_paths = {e["path"]: tracked[e["path"]] for e in entries}
            targets = selected_paths if entries else tracked
            if archive_scope is not None:
                targets = {path: targets[path] for path in archive_scope}
            out["archive"] = vault.capture(root, targets, db)
        for n, raw in changes.items():
            recheck()
            if n not in INDEX:
                validate(n, raw)
            dest = within(k, n)
            if n in (source_index.INDEX, project_skills.INDEX):
                dest.parent.mkdir(mode=0o700, exist_ok=True)
            atomic(dest, raw, hashes.get(n, "new"))
            if written is not None:
                written["knowledge/" + n] = fp(dest)
            hashes[n] = fp(dest)
            out["applied"].append(n)
        if work is not None:
            save(db, "work_cache", cache)
            save(
                db,
                "work_pages",
                sorted(n for n in pages if n.startswith("deliverables/work-")),
            )
        if not scope:
            source_index.cache(db, k, sources, hashes)
            for n in INDEX:
                if n not in issues:
                    save(db, "index:" + n, within(k, n).read_text())
    recheck()
    for n, items in issues.items():
        if n in INDEX and any("手改" in x for x in items):
            ask(db, "manual:" + n, "请先核对索引手改 " + n, [n], hashes[n])
    if not scope and mode not in ("work", "write"):
        save(db, "unresolved", sorted(issues))
        if not errors:
            save(db, "files", hashes)
            save(db, "daily", now())
            if mode == "full":
                save(db, "full", now())
        else:
            save(db, "incomplete", {"files": hashes, "errors": errors})
        if not errors:
            save(db, "incomplete", None)
    db.execute(
        "insert into runs(at,scope,result) values(?,?,?)",
        (now(), scope or mode, js(out)),
    )
    return out
