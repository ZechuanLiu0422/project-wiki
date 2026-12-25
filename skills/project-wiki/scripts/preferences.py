"""Opt-in per workspace. The shared file contains only allowlisted style choices."""

import json
from core import (
    HOME,
    atomic,
    binding,
    config,
    date,
    fp,
    js,
    lock,
    meta,
    now,
    require,
    save,
    within,
)
from lifecycle import phase

CHOICES = {
    "language": ["简体中文", "繁體中文", "English", "跟随提问"],
    "length": ["简短", "适中", "详细"],
    "order": ["结论优先", "背景优先"],
    "comparison": ["表格", "分点", "段落"],
    "tone": ["正式", "自然", "直接"],
    "decisions": ["推荐并说明依据", "列出选项与取舍", "先列风险"],
    "questions": ["每次一个", "合并相关问题"],
}


def arguments(sp):
    p = sp.add_parser("profile", help="查看、明确启用或禁用个人通用偏好")
    p.add_argument(
        "action",
        nargs="?",
        default="show",
        choices=("show", "enable", "disable", "set", "unset"),
    )
    p.add_argument("key", nargs="?", choices=CHOICES)
    p.add_argument("value", nargs="?")
    p.add_argument("--authorization", help="project.md 中本人明确授权的来源 ID")


def read():
    path = within(HOME, "preferences.json")
    values = json.loads(path.read_text()) if path.exists() else {}
    require(
        isinstance(values, dict)
        and all(k in CHOICES and v in CHOICES[k] for k, v in values.items()),
        "共享偏好内容无效，已跳过",
    )
    return values


def enabled(root, db):
    return meta(db, "inherit_profile") == binding(root)


def resolve(root, db, overrides):
    if not enabled(root, db):
        return dict(enabled=False)
    try:
        values = read()
        return dict(
            enabled=True,
            inherited={k: v for k, v in values.items() if k not in overrides},
            project_overrides=sorted(set(values) & overrides),
        )
    except (OSError, ValueError) as exc:
        return dict(enabled=True, error=type(exc).__name__)


def run(root, c, db, a):
    from audit import validate
    from review import analyze

    if a.action != "show":
        require(a.authorization and config(root) == c, "须提供本人授权依据")
        if a.action == "set":
            require(a.key and a.value in CHOICES[a.key], "仅接受预设工作风格")
        elif a.action == "unset":
            require(a.key and not a.value, "请指定要取消的偏好")
        else:
            require(not a.key and not a.value, "开关不接受其他参数")
        command = " ".join(filter(None, [a.action, a.key, a.value]))
        d, body = validate(
            "project.md", within(root, "knowledge/project.md").read_text()
        )
        require(
            d["type"] == "Project"
            and d["x-pw-audience"] == "private"
            and d.get("x-pw-scope", {}).get("project", c["project"]) == c["project"]
            and phase(d, date(now())) == "active"
            and f"[^{a.authorization}]:" in body
            and any(
                s["id"] == a.authorization
                and s.get("author") == "human:owner"
                and s["x-pw-kind"] == "session"
                and s.get("x-pw-profile") == command
                for s in d["sources"]
            ),
            "需在私人项目背景中引证本人对本次操作的明确要求",
        )
        token = "profile/approval/" + a.authorization
        require(not meta(db, token), "已使用过此授权")
        if a.action in ("enable", "disable"):
            save(db, "inherit_profile", binding(root) if a.action == "enable" else None)
        else:
            require(enabled(root, db), "本项目未启用通用偏好")
            HOME.mkdir(parents=True, exist_ok=True)
            with lock(HOME):
                path = within(HOME, "preferences.json")
                original = fp(path)
                values = read()
                if a.action == "set":
                    values[a.key] = a.value
                else:
                    values.pop(a.key, None)
                atomic(path, js(values) + "\n", original)
        save(db, token, dict(action=command, at=now()))
    overrides = set()

    def collect(name, d, body):
        if d["type"] == "Preference" and phase(d, date(now())) == "active":
            overrides.add(d.get("x-pw-pattern", d["title"]).strip().casefold())

    *_, errors, links, context = analyze(root, c, set(), on_page=collect)
    return dict(**resolve(root, db, overrides), choices=CHOICES, errors=errors)
