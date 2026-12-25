"""Foreground discovery for existing project folders. Never move the originals."""

import os, re
from collections import Counter
from pathlib import Path

from audit import collect, validate, RESERVED
from core import project_parent, require, within, date, now
from lifecycle import explicit_scope, phase
from deliverables import PROJECT, business_file, original, allowed_dir, eligible, signature, matter, page


def discover(root, *, managed=True, human=False):
    paths, excluded, errors = scan(root, managed, human)
    parent = project_parent(root) if managed else None
    if parent:
        for items, extra in zip((paths, excluded, errors), scan(parent, False, True)):
            items.extend(PROJECT + name for name in extra)
            items.sort()
    return paths, excluded, errors


def scan(root, managed, human):
    """Names only. Before init, work, knowledge and root docs are ordinary inputs."""
    paths, excluded, errors = [], [], []

    def failed(exc):
        errors.append(str(Path(exc.filename).relative_to(root)))

    for parent, dirs, names in os.walk(root, onerror=failed):
        folder = Path(parent)
        for d in dirs.copy():
            child = folder / d
            if managed and folder == root and d == PROJECT.rstrip("/") and project_parent(root):
                excluded.append(d + "/")
                dirs.remove(d)
            elif human and folder == root and d.casefold() == "agent":
                dirs.remove(d)
            elif d.startswith(".") or (
                managed and folder == root and d in {"knowledge", "work"}
            ):
                dirs.remove(d)
            elif not allowed_dir(child, human=human):
                excluded.append(child.relative_to(root).as_posix() + "/")
                dirs.remove(d)
        for name in names:
            if name.startswith("."):
                continue
            p = folder / name
            rel = p.relative_to(root).as_posix()
            if human and name.casefold() == "agents.md":
                continue
            if managed and folder == root and name in {"README.md", "AGENTS.md"}:
                continue
            if (
                p.is_symlink()
                or not p.is_file()
                or not (business_file(root, rel) if human else eligible(root, rel, managed=managed))
            ):
                excluded.append(rel)
            else:
                paths.append(rel)
    return sorted(paths), sorted(excluded), sorted(errors)


def pending_files(root, tracked):
    """Reuse the work scan. Discover loose names without opening or hashing them."""
    paths, excluded, errors = discover(root)
    pending = {p: state for p, (_, state) in tracked.items()
               if state in ("unread", "blocked")}
    pending.update((p, "unread") for p in paths if p not in tracked)
    counts = Counter(pending.values())
    return dict(
        unread=counts["unread"], blocked=counts["blocked"],
        items=[dict(path=p, state=pending[p]) for p in sorted(pending)[:5]],
        excluded=len(excluded), errors=errors[:3], error_count=len(errors),
    )


def citations(root, pages=None, attachments=None):
    """Only business page footnotes count. Work pages cite every file automatically."""
    files, errors = collect(within(root, "knowledge"))
    cited = set()
    unclassified = []
    if attachments is not None:
        attachments.update(n for n, p in files.items() if p.suffix != ".md")
    stamp = date(now())
    for name, path in files.items():
        if (
            path.suffix != ".md"
            or path.name in RESERVED
            or name.startswith("deliverables/")
        ):
            continue
        try:
            data, body = validate(name, path.read_text())
            if pages is not None:
                pages[name] = (data, body)
            if (
                data["type"] in ("Topic", "Decision")
                and phase(data, stamp) == "active"
                and not explicit_scope(data, body)
            ):
                unclassified.append(name)
            refs = set(re.findall(r"\[\^([^\]]+)\](?!:)", body))
            for source in data.get("sources", []):
                if source["id"] in refs and source.get("x-pw-sha256"):
                    cited.add(source["x-pw-sha256"].lower())
        except Exception as exc:
            errors.append(name + " 引证检查失败 " + str(exc)[:100])
    return cited, errors, sorted(unclassified)


def queue(
    root, work, tracked, limit, offset, blocked, uncited, pages=None, attachments=None
):
    require(1 <= limit <= 100 and offset >= 0, "每批 1 到 100 份，偏移须非负")
    paths, excluded, errors = discover(root)
    # Only hash new originals in the selected batch. Later runs reuse recorded
    # versions and can identify duplicates even across separate sessions.
    for rel in paths:
        tracked.setdefault(rel, (None, "unread"))
    counts, groups, first, batch = Counter(), {}, {}, []
    cited, failures, unclassified = citations(root, pages, attachments)
    errors.extend(failures)
    parent = project_parent(root)
    wanted = "blocked" if blocked else "unread"
    without_citation = selected = 0
    for rel, (h, state) in sorted(tracked.items()):
        if h and state == "reviewed":
            first.setdefault(h, rel)
    for rel, (h, state) in sorted(tracked.items()):
        group = Path(rel).parent.as_posix()
        groups.setdefault(group, Counter())[state] += 1
        counts[state] += 1
        gap = state == "reviewed" and h not in cited
        without_citation += int(gap)
        if not (gap if uncited else state == wanted):
            continue
        selected += 1
        if selected <= offset or len(batch) >= limit:
            continue
        if not h:
            try:
                h = signature(original(root, rel, parent=parent))
            except (OSError, ValueError):
                errors.append(rel)
                continue
        row = dict(path=rel, sha256=h, page=page(matter(rel, human=bool(parent))))
        other = first.setdefault(h, rel)
        if other != rel:
            row["same_content_as"] = other
        batch.append(row)
    return dict(
        total=len(tracked),
        counts=counts,
        groups=groups,
        batch=batch,
        uncited=without_citation,
        unclassified_topics=unclassified,
        remaining=max(0, selected - offset - len(batch)),
        excluded=excluded,
        errors=errors,
        missing=work["missing"],
        pages=work["pages"],
    )
