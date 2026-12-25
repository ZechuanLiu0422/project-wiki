"""Business validity is independent of verification and document edit time."""

from core import date, require

FIELDS = ("x-pw-business-state", "x-pw-effective-from", "x-pw-effective-until")
FACT_FIELDS = ("state", "effective_from", "effective_until")


def validate_window(row, *, fact=False):
    keys = FACT_FIELDS if fact else FIELDS
    if not any(k in row for k in keys):
        return
    if not fact:
        require(
            row["type"] in ("Topic", "Decision", "Reference"),
            "业务有效期仅用于主题、决定、参考页，其他类型请标注具体事实",
        )
    state, start, end = (row.get(k) for k in keys)
    if keys[0] in row:
        require(state in ("current", "historical", "pending"), "业务状态无效")
        require(
            row.get("status") != "deprecated" or state == "historical",
            "废弃页不能声明现行或待定",
        )
    for key in keys[1:]:
        if key in row:
            require(row[key] and date(row[key]), "业务有效期不能为空")
    if start and end:
        require(date(start) < date(end), "生效时间必须早于失效时间")


def phase(row, stamp, *, fact=False, as_of=False):
    """Half-open business window. Never reconstruct a past state from edit dates."""
    state, start, end = (row.get(k) for k in (FACT_FIELDS if fact else FIELDS))
    retired = row.get("status") == "deprecated" or state == "historical"
    if retired and not as_of:
        return "historical"
    if retired and not end:
        return "undated"
    if start and date(start) > stamp:
        return "future"
    if end and date(end) <= stamp:
        return "expired"
    if state == "pending":
        return "pending"
    if row.get("stale_after") and date(row["stale_after"]) <= stamp:
        return "stale"
    if row.get("status") == "draft":
        return "draft"
    if as_of and not start:
        return "undated"
    return "active"


def explicit_scope(row, body):
    """Unmarked legacy prose is a clue, even if the file was just updated."""
    return bool(
        row.get("x-pw-business-state") == "current"
        or row.get("x-pw-effective-from")
        or any(line.strip() == "## 当前有效" for line in body.splitlines())
    )


def replacement(name, get_page, resolve):
    """Resolve only local concepts. The caller never fetches external links."""
    seen = set()
    while True:
        require(name not in seen, "替代关系循环 " + name)
        seen.add(name)
        row = get_page(name)
        require(row is not None, "替代目标不存在或无效 " + name)
        url = row.get("superseded_by")
        if not url:
            return name
        name = resolve(name, url)
        if name is None:
            return None


def validate_mapping(mapping, refs):
    legacy = {"current", "decider", "reason", "sent", "impact"}
    require(
        isinstance(mapping, dict) and set(mapping) <= legacy, "验收问题映射无效"
    )
    keys = set()
    for question, key in mapping.items():
        if isinstance(key, dict):
            require(
                question != "current"
                and set(key) == {"not_applicable", "source_id"}
                and isinstance(key["not_applicable"], str)
                and key["not_applicable"].strip()
                and key["source_id"] in refs,
                "不适用须说明理由并引用正文依据，现状不能豁免",
            )
        else:
            require(
                isinstance(key, str) and key.strip() and key not in keys,
                "验收问题应分别指向不同事实键",
            )
            keys.add(key)
