"""Read-only project skill discovery. The generated index is never executable input."""

import re
import unicodedata
from collections import defaultdict
from html import escape
from pathlib import Path

from lifecycle import phase
from core import date, digest, fp, js, load, meta, now, pending, require, within

INDEX = "skills/index.md"
EMPTY = "# 项目技能\n\n按本项目的技能文件和确认记录生成。只复用已核验的版本。\n"
BASE = ".agents/skills"
NAME = r"[a-z0-9]+(?:-[a-z0-9]+)*"


def key(value):
    """Use stable identifiers, never the wording of individual examples."""
    return re.sub(
        r"[\s_-]+", "-", unicodedata.normalize("NFKC", value).strip().casefold()
    )


def path_for(root, name):
    require(
        isinstance(name, str) and re.fullmatch(NAME, name) and len(name) <= 64,
        "技能名应为小写英文、数字和短横线，最多 64 字符",
    )
    return within(root, f"{BASE}/{name}/SKILL.md")


def parse(raw, name):
    parts = re.split(r"(?m)^---\r?$", raw, maxsplit=2)
    require(len(parts) == 3 and not parts[0] and parts[2].strip(), "缺少技能页首或正文")
    data = load(parts[1])
    require(isinstance(data, dict) and data.get("name") == name, "技能名和目录不一致")
    desc = data.get("description")
    pattern = data.get("x-pw-pattern", name)
    require(
        all(isinstance(v, str) and v.strip() for v in (desc, pattern)),
        "缺少说明或流程键",
    )

    def strings(field):
        lst = data.get(field, [])
        require(
            isinstance(lst, list)
            and all(isinstance(x, str) and x.strip() for x in lst),
            field + " 须为字符串列表",
        )
        return [s.strip() for s in lst]

    until = data.get("x-pw-review-after")
    if until is not None:
        date(until)
    return dict(
        name=name,
        path=f"{BASE}/{name}/SKILL.md",
        sha256=digest(raw.encode()),
        description=" ".join(desc.split()),
        pattern=pattern.strip(),
        aliases=strings("x-pw-aliases"),
        depends=strings("x-pw-depends"),
        conflicts=strings("x-pw-conflicts"),
        review_after=str(until) if until is not None else None,
    )


def keys(row):
    return {key(x) for x in (row["name"], row["pattern"], *row["aliases"])}


def dependencies(root, row):
    base = path_for(root, row["name"]).parent
    fingerprints = {}
    for rel in row["depends"]:
        path = within(base, rel)
        require(
            path.is_file() and path != base / "SKILL.md", "技能依赖缺失或无效 " + rel
        )
        fingerprints[rel] = fp(path)
    return fingerprints


def conflicts(row, other):
    if keys(row) & keys(other):
        return "流程键或别名重复"
    if row["name"] in other["conflicts"] or other["name"] in row["conflicts"]:
        return "声明的流程冲突"


def citation(root, project, ref, approval=None):
    from audit import RESERVED, validate

    page, _, sid = ref.rpartition("#")
    path = within(within(root, "knowledge"), page)
    require(
        path.is_file()
        and path.suffix == ".md"
        and path.name not in RESERVED
        and not any(x.startswith(".") for x in Path(page).parts),
        "须引用项目内知识详情页",
    )
    d, body = validate(page, path.read_text())
    src = next((s for s in d.get("sources", []) if s["id"] == sid), None)
    require(
        src
        and "[^" + sid + "]" in body
        and d.get("x-pw-scope", {}).get("project", project) == project,
        "需核对来源、正文引证和项目",
    )
    if approval:
        require(
            phase(d, date(now())) == "active"
            and src.get("author") == "human:owner"
            and src["x-pw-kind"] != "agent-output"
            and src.get("x-pw-skill-revision") == approval,
            "须有本人对已验证的确切版本的确认依据",
        )
    return digest(js(src).encode())


def inspect(root, db):
    """Inventory only the current project's direct children. Never run skill code."""
    records = meta(db, "skill_records", {})
    drafts = meta(db, "skill_drafts", {})
    project = meta(db, "project")
    found = {}
    issues = defaultdict(list)
    try:
        base = within(root, BASE)
        names = (
            sorted(p.name for p in base.iterdir() if not p.name.startswith("."))
            if base.exists()
            else []
        )
    except (OSError, ValueError):
        names = []
        issues[BASE].append("目录不可读或为软链接")
    for name in names:
        try:
            path = path_for(root, name)
            require(path.is_file(), "缺少 SKILL.md")
            row = parse(path.read_bytes().decode(), name)
            found[name] = row
            record = records.get(name)
            if record:
                if record["sha256"] != row["sha256"]:
                    issues[name].append("技能正文与确认版本不符")
                row["verified"] = record["verified"]
                row["revision"] = record["revision"]
                row["uses"] = record.get("uses", 0)
                if record.get("feedback"):
                    issues[name].append("有待处理的流程纠正")
                try:
                    approval = citation(
                        root, project, record["authorization"], record["revision"]
                    )
                    require(approval == record["approval_hash"], "确认引证已变化")
                except Exception:
                    issues[name].append("确认依据已失效，须回到原件核实")
            if row["review_after"] and date(row["review_after"]) <= date(now()):
                issues[name].append("到达约定复核日期")
            deps = dependencies(root, row)
            if record and record["depends"] != deps:
                issues[name].append("依赖内容已变化")
        except Exception as exc:
            issues[name].append(
                str(exc)[:140]
                if type(exc) is ValueError
                else "技能文件不可读或页首格式错误"
            )
    for name in records.keys() - found.keys():
        issues[name].append("已确认的技能缺失或无效")
    for name, row in found.items():
        for other in found.values():
            if name < other["name"]:
                problem = conflicts(row, other)
                if problem:
                    issues[name].append(problem + " " + other["name"])
                    issues[other["name"]].append(problem + " " + name)
        row["state"] = (
            "需复核"
            if name in issues
            else "已启用" if name in records else "已有，待核验"
        )
    return dict(
        files=found,
        issues=dict(sorted(issues.items())),
        confirmed_keys={k for record in records.values() for k in record["keys"]},
        drafts={
            name: {
                k: v
                for k, v in draft.items()
                if k
                in ("name", "pattern", "aliases", "description", "revision", "verified")
            }
            for name, draft in drafts.items()
        },
    )


def known(view):
    """Even an unverified or broken installation must not prompt a second creation."""
    return (
        view["confirmed_keys"]
        | {key(name) for name in view["issues"]}
        | {
            k
            for group in ("files", "drafts")
            for row in view[group].values()
            for k in keys(row)
        }
    )


def question_count(root, db):
    if not db.execute(
        "select 1 from questions where state in ('open','executing','later') "
        "and (identity like 'learn/skill/%' or identity like 'revise/skill/%')"
    ).fetchone():
        return len(pending(db))
    return len(questions(db, inspect(root, db)))


def questions(db, view):
    # Preserve old receipts but never ask to create an already-installed skill.
    installed = known(view)
    visible = []
    for q in pending(db):
        identity = q["identity"]
        if (
            identity.startswith("learn/skill/")
            and key(identity.split("/", 2)[2]) in installed
        ):
            continue
        if identity.startswith("revise/skill/") and view["drafts"].get(
            identity.split("/", 2)[2], {}
        ).get("verified"):
            continue
        visible.append(q)
    return visible


def render(view):
    def cell(v):
        return re.sub(r"([\[\]|*_\x60\\])", r"\\\1", escape(" ".join(str(v).split())))

    lines = []
    for group in ("files", "drafts"):
        for name, row in sorted(view[group].items()):
            state = row.get("state", "待确认" if row.get("verified") else "草稿待验证")
            cells = (
                name,
                row["description"],
                state,
                (row.get("verified") or "—")[:10],
                row.get("path", "仅存于本项目状态库"),
            )
            lines.append(" | ".join(map(cell, cells)))
    if not lines:
        return EMPTY
    return (
        EMPTY
        + "\n技能 | 适用场景 | 状态 | 最近验证 | 位置\n--- | --- | --- | --- | ---\n"
        + "\n".join(lines)
        + "\n"
    )


def findings(view):
    result = dict(view["issues"])
    for name, row in view["files"].items():
        if row["state"] == "已有，待核验":
            result[name] = ["已有技能缺少本项目版本确认记录"]
    return result


def summary(root, view):
    try:
        path = within(root, "knowledge/" + INDEX)
        stale = not path.is_file() or path.read_text() != render(view)
    except (OSError, ValueError):
        stale = True
    return dict(
        installed=len(view["files"]),
        drafts=len(view["drafts"]),
        unverified=sum(r["state"] == "已有，待核验" for r in view["files"].values()),
        issues=len(view["issues"]),
        index_needs_refresh=stale,
    )


def lookup(view, query):
    phrase = key(query) if query else ""
    terms = {t for t in phrase.split("-") if t}

    def score(row):
        words = keys(row)
        desc = key(row["description"])
        points = 5 if phrase in words else 0
        for term in terms:
            if term in words:
                points += 4
            elif any(term in word or word in term for word in words):
                points += 2
            elif term in desc or desc in term:
                points += 1
        return points

    def select(group):
        ranked = [(score(row), row) for row in view[group].values()]
        ranked.sort(key=lambda pair: (-pair[0], pair[1]["name"]))
        return [row for points, row in ranked if not query or points]

    rows = select("files")
    return dict(
        matches=[r for r in rows if r["state"] == "已启用"],
        review=[r for r in rows if r["state"] != "已启用"],
        drafts=select("drafts"),
        issues=view["issues"],
    )


def arguments(sp):
    p = sp.add_parser("skills", help="匹配项目技能，检查现有版本及待确认草稿")
    p.add_argument("query", nargs="?")
    p.add_argument("--refresh", action="store_true", help="重建托管索引，保留手改")
