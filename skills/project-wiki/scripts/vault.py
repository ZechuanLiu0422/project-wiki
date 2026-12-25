"""Project-private, immutable copies of local evidence. No external lookups."""

import hashlib
import os
import re
import tempfile
from fnmatch import fnmatchcase
from pathlib import Path

from core import project_parent, require, within, meta, save
from deliverables import PROJECT, allowed_dir, signature, file_key


def object_path(root, sha):
    require(re.fullmatch("[0-9a-f]{64}", sha), "需要完整 SHA-256")
    return within(root, f".workspace/objects/{sha[:2]}/{sha}")


def candidates(root, tracked):
    rules = within(root, ".workspace/archive-exclude")
    patterns = rules.read_text().splitlines() if rules.exists() else []
    wanted, excluded = {}, []
    parent = project_parent(root)
    for rel, (sha, state) in sorted(tracked.items()):
        p = Path(rel)
        if (
            (parent and rel.startswith(PROJECT))
            or state == "ignored"
            or p.name.lower()
            in {"credentials.json", "secrets.json", "id_rsa", "id_ed25519", "id_ecdsa"}
            or p.suffix.lower() in {".key", ".pem", ".pfx", ".p12", ".env", ".pyc"}
            or any(fnmatchcase(rel, pattern) or sha == pattern for pattern in patterns)
            or any(
                not allowed_dir(root / parent) for parent in p.parents if parent.parts
            )
        ):
            excluded.append(rel)
            continue
        wanted.setdefault(sha, []).append(rel)
    return wanted, excluded


def publish(source, dest, sha, replace_sha=None):
    """Publish an independently verified copy. Replacements require the previous digest."""
    require(source.is_file() and not source.is_symlink(), "原件不可用")
    if replace_sha is None:
        require(not dest.exists() and not dest.is_symlink(), "目标已存在，禁止覆盖")
    with tempfile.NamedTemporaryFile(
        dir=dest.parent, prefix=".pw-", delete=False
    ) as tmp:
        path = Path(tmp.name)
        try:
            h = hashlib.sha256()
            with source.open("rb") as src:
                start = os.fstat(src.fileno())
                for chunk in iter(lambda: src.read(1024 * 1024), b""):
                    h.update(chunk)
                    tmp.write(chunk)
                end = source.stat()
                require(
                    os.path.samestat(start, end)
                    and not source.is_symlink()
                    and start.st_ctime_ns == end.st_ctime_ns
                    and h.hexdigest() == sha,
                    "内容与登记指纹不符，未写入",
                )
            tmp.flush()
            os.fsync(tmp.fileno())
            require(signature(path) == sha, "副本回读失败")
            if replace_sha is None:
                os.link(path, dest)
            else:
                require(
                    not dest.is_symlink() and signature(dest) == replace_sha,
                    "写入期间目标变化",
                )
                os.replace(path, dest)
        finally:
            path.unlink(missing_ok=True)


def capture(root, tracked, db=None):
    wanted, excluded = candidates(root, tracked)
    created = []
    cache = meta(db, "object_keys", {}) if db is not None else {}
    reused = 0
    for sha, paths in wanted.items():
        obj = object_path(root, sha)
        if obj.exists():
            require(obj.is_file(), "归档文件无效")
            key = file_key(obj)
            if cache.get(sha) == key:
                reused += 1
            else:
                require(signature(obj) == sha, "归档损坏，禁止覆盖 " + sha)
                cache[sha] = key
            continue
        obj.parent.parent.mkdir(mode=0o700, exist_ok=True)
        obj.parent.mkdir(mode=0o700, exist_ok=True)
        publish(within(root, paths[0]), obj, sha)
        created.append(sha)
        cache[sha] = file_key(obj)
    if db is not None:
        save(db, "object_keys", cache)
    return dict(created=created, unique=len(wanted), excluded=excluded, reused=reused)


def inventory(root, tracked, history, verify=False, detail=False):
    wanted, excluded = candidates(root, tracked)
    rows, errors, pending, lost = {}, [], [], []
    for sha, paths in sorted(history.items()):
        obj = object_path(root, sha)
        present = obj.is_file()
        if present and verify and signature(obj) != sha:
            errors.append("归档指纹不匹配 " + sha)
        if not present:
            if sha in wanted:
                pending.append(sha)
            elif not any(tracked.get(p, (None,))[0] == sha for p in paths):
                lost.append(sha)
        if detail:
            rows[sha] = dict(
                paths=sorted(paths),
                live=wanted.get(sha, []),
                present=present,
                origins=[
                    {"path": path, **origin}
                    for path, sources in paths.items()
                    for origin in sources
                ],
            )
    if verify:
        errors.extend("历史版本无可用副本 " + sha for sha in lost)
        errors.extend("原件尚未归档 " + sha for sha in pending)
    result = dict(pending=pending, unavailable=lost, excluded=excluded, errors=errors)
    if detail:
        result["versions"] = rows
    return result


def restore(root, sha, rel):
    path = Path(rel)
    require(
        path.parts
        and path.parts[0] == "work"
        and len(path.parts) >= 2
        and all(not part.startswith(".") for part in path.parts)
        and path.as_posix() == rel,
        "仅恢复到 work/ 下的新文件",
    )
    dest = within(root, rel)
    require(
        dest.parent.is_dir()
        and all(allowed_dir(root / p) for p in path.parents if p.parts),
        "恢复目录不存在或不属于本项目",
    )
    publish(object_path(root, sha), dest, sha)
    return dict(restored=rel, sha256=sha)
