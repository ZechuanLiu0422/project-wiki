"""Private, rebuildable Markdown views over per-matter work records."""

import hashlib
import json
import os
import re
from pathlib import Path

from core import project_parent, date, digest, js, now, require, within

STAGES = {"working": "工作版", "approved": "批准版", "external": "已对外版"}
LABELS = {
    **STAGES,
    "history": "历史版",
    "ignore": "过程件",
    "defer": "暂缺依据",
    "reference": "参考资料",
}


def signature(p):
    h = hashlib.sha256()
    with p.open("rb") as stream:
        before = os.fstat(stream.fileno())
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
        after = p.stat()
        require(
            not p.is_symlink()
            and os.path.samestat(before, after)
            and (before.st_size, before.st_mtime_ns, before.st_ctime_ns)
            == (after.st_size, after.st_mtime_ns, after.st_ctime_ns),
            "扫描中成果发生变化，请重试",
        )
    return h.hexdigest()


PROJECT = "@project/"


def business_file(base, rel):
    path = Path(rel)
    return (
        bool(path.parts)
        and path.parts[0].casefold() != "agent"
        and path.name.casefold() != "agents.md"
        and eligible(base, rel, managed=False)
    )


def original(root, rel, *, parent=None):
    """Resolve an input only. Never use this path as a write destination."""
    if rel.startswith(PROJECT):
        base = parent or project_parent(root)
        if base is not None:
            name = rel[len(PROJECT):]
            require(business_file(base, name), "项目原件超出读取范围")
            return within(base, name)
    return within(root, rel)


def eligible(root, rel, *, managed=True):
    """Also enforce these exclusions when accepting explicit in-place records."""
    path = Path(rel)
    if not path.parts or path.is_absolute() or path.as_posix() != rel:
        return False
    if managed and (
        path.parts[0].casefold() in {"work", "knowledge"}
        or rel.casefold() in {"agents.md", "readme.md"}
    ):
        return False
    if any(part.startswith(".") for part in path.parts):
        return False
    if path.name.startswith("~$") or path.name.lower().endswith(
        (
            "~",
            ".tmp",
            ".part",
            ".crdownload",
            ".swp",
            ".pyc",
            ".pem",
            ".key",
            ".p12",
            ".pfx",
        )
    ):
        return False
    if not managed and (
        path.suffix.lower() in {".env", ".keystore", ".jks", ".kdbx", ".ppk"}
        or re.search(
            r"(^|[._ -])(credentials?|secrets?|tokens?|passwords?|api[_-]?keys?|"
            r"id_(rsa|ed25519|ecdsa|dsa))([._ -]|$)|密码|密钥|凭据",
            path.name, re.I,
        )
    ):
        return False
    if path.name.lower() in {
        "credentials.json",
        "secrets.json",
        "id_rsa",
        "id_ed25519",
    }:
        return False
    folder = root
    for part in path.parts[:-1]:
        folder = folder / part
        if not allowed_dir(folder, human=not managed):
            return False
    return True


def allowed_dir(folder, *, human=False):
    return (
        not folder.is_symlink()
        and folder.name not in {"__pycache__", "node_modules", "venv"}
        and not (folder / ".workspace").exists()
        and not (folder / ".git").exists()
        and (not human or (
            folder.name.casefold() not in {"credentials", "secrets", "keys", "凭据", "密钥", "密码"}
            and not (folder / "agent").is_symlink()
            and not (folder / "agent/.workspace").exists()
        ))
    )


def file_key(path):
    stat = path.stat()
    return [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns]


def fingerprint(root, rel, previous, cache, *, parent=None):
    path = original(root, rel, parent=parent)
    key = file_key(path)
    saved = previous.get(rel)
    h = saved[1] if saved and saved[0] == key else signature(path)
    if cache is not None:
        cache[rel] = [key, h]
    return h


def work_paths(root):
    base = within(root, "work")
    if not base.exists():
        return
    require(base.is_dir(), "work 必须是目录")

    def fail(e):
        raise e

    for parent, dirs, names in os.walk(base, onerror=fail):
        folder = Path(parent)
        dirs[:] = sorted(
            d
            for d in dirs
            if not d.startswith(".")
            and d not in {"__pycache__", "node_modules"}
            and not (folder / d).is_symlink()
        )
        for name in sorted(names):
            if (
                name.startswith((".", "~$"))
                or name.endswith("~")
                or name.lower().endswith((".tmp", ".part", ".crdownload", ".swp"))
            ):
                continue
            p = folder / name
            if not p.is_symlink() and p.is_file():
                yield p.relative_to(root).as_posix()


def inventory(root, previous, cache):
    return {rel: fingerprint(root, rel, previous, cache) for rel in work_paths(root)}


def matter(path, *, human=False):
    if human and path.startswith(PROJECT):
        name = path[len(PROJECT):]
        return "原位资料/@project/" + (name.split("/")[0] if "/" in name else ".")
    if not path.startswith("work/"):
        return "原位资料/" + (path.split("/")[0] if "/" in path else ".")
    return "/".join(path.split("/")[:2]) if path.count("/") > 1 else "work"


def page(group):
    return "deliverables/work-" + digest(group.encode())[:24] + ".md"


def clean(s):
    # Keep filenames and evidence out of Markdown links, HTML and footnotes.
    return re.sub(r"[\x00-\x1f\x7f\u0085\u2028\u2029]", " ", s).translate(
        str.maketrans(
            {"[": "［", "]": "］", "<": "＜", ">": "＞", "`": "｀", "\\": "＼"}
        )
    )


def current(state):
    heads = {}
    for i, event in enumerate(state["events"], 1):
        stage = event["stage"]
        if stage in STAGES:
            key = event["item"], stage
            if key not in heads or date(event["at"]) >= date(heads[key][1]["at"]):
                heads[key] = i, event
    return heads


def dispositions(state):
    # An approval or a send receipt cannot fill gaps in the decision history.
    covered = {}
    for event in state["events"]:
        key = event["path"], event["sha256"]
        if event["stage"] == "ignore":
            covered[key] = "ignored"
        elif event["stage"] == "defer":
            covered[key] = "blocked"
        elif event["stage"] in ("working", "history", "reference"):
            if any(
                "待核实" in event[field]
                for field in ("summary", "why", "change", "evidence")
            ):
                covered[key] = "blocked"
            else:
                covered[key] = "reviewed"
    return {p: (h, covered.get((p, h), "unread")) for p, h in state["live"].items()}


def pending(state):
    return {
        p: h for p, (h, s) in dispositions(state).items() if s in ("unread", "blocked")
    }


def render(state):
    title = "工作成果 · " + clean(state["group"])
    sources, notes = [], []
    body = ["# " + title, "## 各成果最近有依据的版本"]

    def cite(key, label, at, locator, resource, kind, **extra):
        sources.append(
            {
                "id": key,
                "resource": resource,
                "x-pw-kind": kind,
                "x-pw-at": at,
                "x-pw-locator": locator,
                **extra,
            }
        )
        notes.append(f"[^{key}]: {clean(label)} · {at}")
        return f"[^{key}]"

    def available(e):
        return state["live"].get(e["path"]) == e["sha256"]

    refs = {}
    for i, f in enumerate(state["seen"], 1):
        p, h, t = f["path"], f["sha256"], f["at"]
        refs[p, h] = cite(
            f"f{i}",
            p + " · SHA-256 " + h,
            t,
            p,
            "urn:sha256:" + h,
            "file",
            **{"x-pw-sha256": h, "x-pw-captured-at": t},
        )
    for (item, stage), (i, e) in sorted(current(state).items()):
        mark = "" if available(e) else "（原路径已变更或缺失，须重新定位）"
        body.append(
            f"- {clean(item)} · {STAGES[stage]} · {clean(e['path'])} · {e['sha256'][:12]}{mark} {refs[e['path'],e['sha256']]}[^e{i}]"
        )
    body.append("## 版本与依据")
    for i, e in enumerate(state["events"], 1):
        evidence = e["evidence"]
        ref = cite(
            f"e{i}",
            evidence,
            e["at"],
            evidence,
            "urn:sha256:" + digest(js(e).encode()),
            "work-record",
            **({"x-pw-origin": e["origin"]} if "origin" in e else {}),
        )
        text = f"- {e['at']} · {clean(e['item'])} · {LABELS[e['stage']]} · {clean(e['path'])} {refs[e['path'],e['sha256']]}"
        for field, label in [("summary", "内容"), ("change", "变化"), ("why", "原因")]:
            if e.get(field):
                text += f"\n  - {label}　{clean(e[field])}"
        if e.get("inputs"):
            text += "\n  - 输入版本或来源　" + "、".join(e["inputs"])
        body.append(text + " " + ref)
    unreviewed = pending(state)
    body.append("## 文件记录")
    for (path, h), ref in refs.items():
        status = (
            ("待核实用途与依据" if path in unreviewed else "已登记")
            if state["live"].get(path) == h
            else "原路径已变更或缺失"
        )
        body.append(f"- {clean(path)} · {h[:12]} · {status} {ref}")
    data = {
        "type": "Reference",
        "title": title,
        "description": f"版本、变化与依据，{len(unreviewed)} 份文件待核实",
        "status": "draft",
        "generated": {"by": "pw/work-1", "at": state["updated"]},
        "x-pw-audience": "private",
        "x-pw-scope": {"project": state["project"]},
        "sources": sources,
        "x-pw-work": state,
    }
    header = "\n".join(k + ": " + js(v) for k, v in data.items())
    return "---\n" + header + "\n---\n\n" + "\n\n".join(body + notes) + "\n"


def validate_origin(origin):
    require(
        isinstance(origin, dict)
        and {"channel", "original_filename"} <= origin.keys()
        and origin.keys()
        <= {
            "channel",
            "original_filename",
            "mailbox",
            "sender",
            "received_at",
            "message_id",
            "attachment_id",
            "url",
            "tenant",
            "chat_id",
        }
        and all(isinstance(v, str) and v.strip() for v in origin.values()),
        "来源须含渠道和原文件名，其他定位字段按实填写",
    )


def record(state, event, stamp):
    required = {"path", "sha256", "item", "stage", "evidence"}
    optional = {"summary", "change", "why", "at", "origin", "inputs"}
    require(
        isinstance(event, dict)
        and required <= event.keys() <= required | optional
        and all(
            isinstance(v, str) and v.strip()
            for k, v in event.items()
            if k not in ("origin", "inputs")
        ),
        "成果登记字段不完整或为空",
    )
    if "inputs" in event:
        require(
            isinstance(event["inputs"], list)
            and all(
                isinstance(k, str) and re.fullmatch("[sv]_[a-f0-9]{24}", k)
                for k in event["inputs"]
            ),
            "输入应为来源或版本 ID 列表",
        )
    if "origin" in event:
        validate_origin(event["origin"])
    path, h, stage = event["path"], event["sha256"], event["stage"]
    require(state["live"].get(path) == h, "成果指纹不符或路径不存在，请重读原件")
    require(stage in LABELS, "成果状态无效")
    if stage in ("working", "history", "reference"):
        require(
            all(event.get(k) for k in ("summary", "change", "why")),
            "请登记内容、变更与原因，未知处写待核实",
        )
    if stage in ("approved", "external"):
        require(
            "at" in event
            and not any(
                token in event["evidence"] for token in ("待核实", "未知", "待确认")
            )
            and any(
                e["stage"] in ("working", "history")
                and e["item"] == event["item"]
                and e["sha256"] == h
                and e["path"] == path
                for e in state["events"]
            ),
            "需要同一成果的已登记版本、实际发生时间和独立依据",
        )
    if "at" in event:
        require(
            len(event["at"]) > 10 and date(event["at"]) <= date(stamp),
            "需要已发生的带时区时间",
        )
    else:
        # Re-issuing an older working version after a different one is a
        # real transition. Replaying the current record is still idempotent.
        head = (
            current(state).get((event["item"], stage)) if stage == "working" else None
        )
        if head and (head[1]["path"], head[1]["sha256"]) != (path, h):
            event["at"] = stamp
            state["events"].append(event)
            return
        if any(
            {k: v for k, v in e.items() if k != "at"} == event for e in state["events"]
        ):
            return
        event["at"] = stamp
    if event not in state["events"]:
        state["events"].append(event)


def plan(root, project, pages, entries, previous, cache, tracked=None, routes=None):
    """Return proposed pages and read-only diagnostics. No DB or file changes."""

    def group_of(p):
        return (routes or {}).get(p) or matter(p, human=bool(parent))

    live = inventory(root, previous, cache)
    # Only explicitly recorded originals outside work/ are checked on later runs.
    originals = {e["path"] for e in entries}
    for d, _ in pages.values():
        originals.update(f["path"] for f in d["x-pw-work"]["seen"])
    parent = project_parent(root)
    for rel in sorted(originals):
        if rel.startswith("work/"):
            continue
        if parent and rel.startswith(PROJECT):
            name = rel[len(PROJECT):]
            if not business_file(parent, name):
                continue
            path = parent / name
        elif eligible(root, rel):
            path = root / rel
        else:
            continue
        if not path.is_symlink() and path.is_file():
            live[rel] = fingerprint(root, rel, previous, cache, parent=parent)
    groups = {}
    for path, h in live.items():
        groups.setdefault(group_of(path), {})[path] = h
    for name, (d, _) in pages.items():
        if name.startswith("deliverables/work-") and "x-pw-work" in d:
            group = d["x-pw-work"]["group"]
            require(page(group) == name, "成果页位置变化，请核对 " + name)
            groups.setdefault(group, {})
    actions = {}
    for e in entries:
        require(
            isinstance(e, dict) and e.get("path") in live, "成果不存在或不在扫描范围内"
        )
        actions.setdefault(group_of(e["path"]), []).append(e)
    changes, heads, gaps, missing = {}, [], {}, []
    stamp = now()
    for group, files in sorted(groups.items()):
        n = page(group)
        old = pages.get(n)
        if old:
            state = old[0].get("x-pw-work")
            require(
                state and state["project"] == project and state["group"] == group,
                "成果页归属冲突 " + n,
            )
            original = render(state)
            require(
                within(root, "knowledge/" + n).read_bytes() == original.encode(),
                "成果页有人工修改，保留原文，请先合并 " + n,
            )
        else:
            state = dict(
                group=group, project=project, seen=[], events=[], live={}, updated=stamp
            )
            original = None
        state["live"] = files
        seen = {(f["path"], f["sha256"]) for f in state["seen"]}
        for path, h in sorted(files.items()):
            if (path, h) not in seen:
                state["seen"].append(dict(path=path, sha256=h, at=stamp))
        for event in actions.get(group, []):
            record(state, event, stamp)
        if render(state) != original:
            state["updated"] = stamp
            changes[n] = render(state)
        if not group.startswith("work/") and group != "work":
            linked = {
                (e["item"], e["sha256"], e["stage"])
                for e in state["events"]
                if parent and e["path"] in (routes or {}) and files.get(e["path"]) == e["sha256"]
            }
            missing.extend(
                sorted(
                    {
                        e["path"]
                        for e in state["events"]
                        if e["stage"] in ("reference", "history")
                        and e["path"] not in files
                        and (e["item"], e["sha256"], e["stage"]) not in linked
                    }
                )
            )
        if tracked is not None:
            tracked.update(dispositions(state))
        gaps.update(pending(state))
        for _, e in current(state).values():
            ok = files.get(e["path"]) == e["sha256"]
            heads.append(
                {k: e[k] for k in ("item", "path", "sha256", "stage", "at")}
                | {"available": ok, "page": n}
            )
            if not ok:
                missing.append(e["path"])
    return changes, dict(
        pending=gaps,
        versions=heads,
        missing=sorted(set(missing)),
        pages=sorted(changes),
    )
