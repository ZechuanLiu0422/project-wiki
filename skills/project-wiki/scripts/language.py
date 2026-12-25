"""Normalization for discovery only. Never change identifiers or evidence."""

import re
import unicodedata


def fold(value):
    value = unicodedata.normalize("NFKD", str(value).casefold()).replace("đ", "d")
    return "".join(c for c in value if not unicodedata.combining(c))


def compact(value):
    return re.sub(r"[\s·•_‐‑–—-]+", "", fold(value))


def words(query):
    query = re.sub(
        r"(?<=\d)\s+(?=套|件|台|个|人|次|份|元|美元|欧元|小时|天|公里|千克|%|pcs?\b|sets?\b)",
        "",
        query,
        flags=re.I,
    )
    if re.fullmatch(r"[a-z]+(?:\s+[a-z]+)+", fold(query)):
        return [compact(query)]
    parts = []
    for token in re.split(r"[\s，,、？?；;]+", fold(query)):
        if not token:
            continue
        # Separate an ordinal from its object in Chinese even without spaces.
        for part in re.split(
            r"(第[零一二两三四五六七八九十百0-9]+(?:阶段|[批轮期版组次]))", token
        ):
            if compact(part):
                parts.append(compact(part))
    return parts


def matches(needles, fields):
    values = [compact(s) for s in fields]
    return any(
        all(any(part in s for s in values) for part in words(term))
        for term in needles
        if words(term)
    )


def current_lines(body):
    """Only explicit current sections and only lines with inline citations."""
    heading = ""
    fenced = False
    for line in body.splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
            continue
        if fenced:
            continue
        if re.match(r"^#{1,6}\s", line):
            heading = line.lstrip("# ").strip()
            continue
        if heading not in (
            "当前有效",
            "目标与阶段",
            "项目目标",
            "当前阶段",
            "目标",
            "阶段",
            "成功标准",
            "关键约束",
            "隐性规则",
            "判断边界",
            "术语与别名",
            "决策逻辑",
            "项目历史",
            "当前分工",
        ):
            continue
        refs = re.findall(r"\[\^([^\]]+)\](?!:)", line)
        if refs and not line.lstrip().startswith("[^"):
            text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", line)
            text = re.sub(r"\[\^[^\]]+\]|\*\*", "", text).strip()
            if text:
                yield heading, text, refs


def alias_pairs(body):
    for heading, line, refs in current_lines(body):
        for m in re.finditer(
            r"([\w.-]{2,32})\s*[（(](?:英文名?|简称|又称|别名|下称|即|aka)?[：: ]*([A-Za-z][\w. -]{1,40})[)）]",
            line,
        ):
            left, right = m.groups()
            if re.search(r"[\u4e00-\u9fff]", left) and not re.search(
                r"[，。的]|^(?:已|按|由|与|向|联系)", left
            ):
                yield left, right, refs
