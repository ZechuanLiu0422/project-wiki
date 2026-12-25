"""Foreground source plan and bounded reading queue. No connector access."""

from collections import Counter
from core import date, now, require
from intake_review import fields, text

TYPES = {
    "飞书": ("群聊与回复", "文档表格与云盘", "会议与妙记", "附件与版本"),
    "钉钉": ("群聊与回复", "文档与云盘", "会议与闪记", "附件与版本"),
    "企业微信": ("群聊与回复", "会议纪要"),
    "Teams": ("群聊", "会议聊天", "频道主帖", "频道回复", "会议纪要"),
    "邮箱": ("收件与关联会话", "已发与回执", "附件与版本"),
    "本地": ("递归目录与历史版本", "嵌入件与压缩包"),
}


ALIASES = {
    "企微": "企业微信", "wecom": "企业微信", "wxwork": "企业微信", "qywx": "企业微信",
    "teams": "Teams", "microsoft teams": "Teams", "ms teams": "Teams",
}


def draft(state, names):
    """Only suggest areas. The Agent must reconcile them with actual permission."""
    areas = dict(state.get("plan", {}).get("areas", {}))
    for name in names:
        name = ALIASES.get(name.strip().casefold(), name)
        for kind in TYPES.get(name, ("",)):
            area = (name + "/" + kind).rstrip("/")
            areas.setdefault(area, [area])
    return dict(
        revision=state["revision"], plan=dict(basis="", as_of=now(), areas=areas)
    )


def expand(state, term):
    """Queue a new identifier for each approved area, never expand authorization."""
    require(text(term) and state.get("plan"), "先登记本人允许的范围和有效线索")
    term = term.strip()
    areas = {}
    for name, keys in state["plan"]["areas"].items():
        key = name + "｜追查 " + term
        areas[name] = keys if key in keys else keys + [key]
    return dict(revision=state["revision"], plan=dict(state["plan"], areas=areas))


def update(state, plan):
    fields(plan, ["basis", "as_of", "areas"], ["change"])
    areas = plan["areas"]
    require(
        text(plan["basis"])
        and text(plan["as_of"])
        and date(plan["as_of"]) <= date(now()),
        "需本人授权范围依据和实际截止时间",
    )
    require(
        isinstance(areas, dict)
        and areas
        and all(
            text(name) and isinstance(keys, list) and keys and all(map(text, keys))
            for name, keys in areas.items()
        ),
        "按授权来源和内容类型列出检索键",
    )
    keys = [k for group in areas.values() for k in group]
    require(len(set(keys)) == len(keys), "不同范围须使用独立检索键")
    previous = state.get("plan")
    if previous:
        removed = any(
            not set(group) <= set(areas.get(name, []))
            for name, group in previous["areas"].items()
        )
        require(
            not removed or text(plan.get("change")), "收窄授权范围须注明本人更正依据"
        )
        state.setdefault("plan_history", []).append(previous)
    state["plan"] = plan


def progress(state, limit=0, offset=0):
    plan = state.get("plan", {})
    streams = state["streams"]
    areas = plan.get("areas", {})
    assigned = {k: a for a, keys in areas.items() for k in keys}
    missing = sorted(assigned.keys() - streams.keys())
    unmapped = sorted(streams.keys() - assigned.keys())
    counts, seen, queue, cursors, blocked = Counter(), set(), [], {}, {}
    done = set()
    for key, stream in streams.items():
        closed = stream["next"] is None
        if closed and "total" in stream:
            closed = (
                len({i for b in stream["batches"] for i in b["ids"]}) >= stream["total"]
            )
        if stream.get("blocked"):
            blocked[key] = stream["blocked"]
        elif not closed:
            cursors[key] = stream["next"]
        for batch in stream["batches"]:
            for item in batch["ids"]:
                review = state["reviews"].get(item, {})
                status = review.get("state", "unread")
                pending = status in ("unread", "partial", "blocked")
                if pending:
                    closed = False
                if item in seen:
                    continue
                seen.add(item)
                counts[status] += 1
                if limit and pending:
                    queue.append(
                        dict(
                            stream=key,
                            cursor=batch["cursor"],
                            item=item,
                            state=status,
                            reason=review.get("reason"),
                        )
                    )
        if closed:
            done.add(key)
    remaining = [a for a, keys in areas.items() if not set(keys) <= done]
    result = dict(
        as_of=plan.get("as_of"),
        areas=len(areas),
        complete=len(areas) - len(remaining),
        remaining=remaining,
        unplanned=unmapped,
        missing=missing,
        items=dict(counts),
        passed=bool(areas and not remaining and not unmapped),
    )
    if limit:
        require(0 < limit <= 500 and offset >= 0, "每批 1 到 500 项，偏移须非负")
        queue.sort(key=lambda row: row["state"] == "blocked")
        result.update(
            revision=state["revision"],
            plan=plan,
            cursors=cursors,
            blocked=blocked,
            batch=queue[offset : offset + limit],
            pending=len(queue),
            next_offset=offset + limit if offset + limit < len(queue) else None,
        )
    return result


def review_groups(change):
    """Expand explicit, fully inspected non-key hits. Never infer from missing IDs."""
    reviews = dict(change.get("reviews", {}))
    groups = change.get("groups", [])
    require(isinstance(groups, list), "groups 须为数组")
    for group in groups:
        fields(group, ["ids", "through", "reason"])
        require(
            text(group["through"])
            and text(group["reason"])
            and isinstance(group["ids"], list)
            and group["ids"],
            "须逐项读完并注明共同依据",
        )
        for item in group["ids"]:
            require(text(item) and item not in reviews, "重复或无效的原件标识")
            reviews[item] = dict(
                state="excluded", reason=group["through"] + "｜" + group["reason"]
            )
    return reviews
