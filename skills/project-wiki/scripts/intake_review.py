"""Foreground intake progress. Never grant access, fetch data or approve claims."""

import json
import re
from collections import defaultdict

from core import digest, meta, now, require, save
from factcheck import normalize, unsupported
from takeover import citations

KEY = "intake_review_v1"


def text(value):
    return isinstance(value, str) and bool(value.strip())


def token(obj):
    return digest(json.dumps(obj, sort_keys=True, default=str).encode())


def fields(row, required, optional=()):
    require(
        isinstance(row, dict) and set(required) <= set(row) <= set(required) | set(optional),
        "请核对字段 " + ", ".join(required),
    )


def update(state, change):
    """Merge new searches, append pages and classify their hits in one transaction."""
    fields(change, ["revision"], ["streams", "batches", "reviews", "questions", "stops", "corrections", "plan", "groups", "cases", "amendments"])
    require(change["revision"] == state["revision"], "进度已变化，请重读 coverage")
    for key in ("streams", "reviews", "questions", "stops", "corrections"):
        require(isinstance(change.get(key, {}), dict), key + " 须为对象")
    require(isinstance(change.get("batches", []), list), "batches 须为数组")
    import scope_plan
    if "plan" in change:
        scope_plan.update(state, change["plan"])
    streams = state["streams"]
    for key, spec in change.get("streams", {}).items():
        fields(spec, ["query", "start"], ["basis"])
        require(text(key) and key not in streams, "检索范围重复，续查请追加批次")
        require(text(spec["query"]) and text(spec["start"]), "缺少查询条件或起点")
        require(spec["start"] == "full" or text(spec.get("basis")), "限制历史须有本人范围依据")
        streams[key] = dict(spec, batches=[], next=spec["start"])
    for row in change.get("batches", []):
        fields(row, ["stream", "cursor", "has_more", "next", "count", "ids"], ["total"])
        stream = streams.get(row["stream"])
        require(stream and text(row["cursor"]) and stream["next"] == row["cursor"],
                "未登记范围、重复页或分页不连续")
        ids = row["ids"]
        require(isinstance(ids, list) and all(map(text, ids))
                and type(row["count"]) is int and len(ids) == row["count"],
                "原始命中数与标识数不符")
        after = row["next"]
        require(row["has_more"] is (after is not None), "还有下一页时须保留续查位置，末页 next 为 null")
        require(after is None or (text(after) and after != row["cursor"]
                and all(b["cursor"] != after for b in stream["batches"])), "分页循环")
        if "total" in row:
            require(type(row["total"]) is int and row["total"] >= 0, "总数无效")
            stream["total"] = max(stream.get("total", 0), row["total"])
        require(after is not None or "total" not in stream or
                len({i for b in stream["batches"] for i in b["ids"]}.union(ids)) >= stream["total"], "数量不足，保留续查位置或记录受阻")
        stream["batches"].append(dict(row, at=now()))
        stream["next"] = after
        stream.pop("blocked", None)
    for key, reason in change.get("stops", {}).items():
        require(key in streams and streams[key]["next"] is not None and text(reason),
                "受阻须注明未完范围和原因")
        streams[key]["blocked"] = reason
    for name, question in change.get("questions", {}).items():
        require(text(name) and text(question), "缺少专题或依据原件提出的验收问题")
        state["questions"][name] = question
    hits = inventory(state)
    if "cases" in change or "amendments" in change:
        import benchmark
        benchmark.register(state, change, hits)
    for key, review in scope_plan.review_groups(change).items():
        require(key in hits, "原件尚未登记 " + key)
        require(isinstance(review, dict), "处理结果无效")
        if review.get("state") == "read":
            fields(review, ["state", "through", "points"])
            require(text(review["through"]) and isinstance(review["points"], list)
                    and review["points"], "须说明实际读到的位置和原件要点")
            for point in review["points"]:
                fields(
                    point,
                    ["topic", "page", "source", "terms"],
                    ["resource", "needs", "reuse"],
                )
                needs = point.get("needs", {})
                require(
                    isinstance(needs, dict)
                    and set(needs) <= {"actions", "roles", "outputs"}
                    and all(
                        isinstance(v, list) and v and all(map(text, v))
                        for v in needs.values()
                    ),
                    "续办要点须指明行动、分工或成果的识别词",
                )
                if "reuse" in point:
                    reuse = point["reuse"]
                    fields(reuse, ["item", "version", "stage"])
                    require(
                        "outputs" in needs
                        and isinstance(point["terms"], list)
                        and all(
                            text(v) and v in point["terms"] for v in reuse.values()
                        ),
                        "非文件成果的名称、版本及状态均须写入原件要点",
                    )
                require(
                    all(text(point[k]) for k in ("topic", "page", "source"))
                    and text(point.get("resource", key))
                    and isinstance(point["terms"], list)
                    and point["terms"]
                    and all(map(text, point["terms"])),
                    "要点缺专题、定位或关键原词",
                )
        else:
            fields(review, ["state", "reason"])
            require(review["state"] in ("excluded", "partial", "blocked")
                    and text(review["reason"]), "说明排除依据、未读位置或阻塞原因")
        old = state["reviews"].get(key, {})
        if old.get("points"):
            require(all(p in review.get("points", []) for p in old["points"])
                    or text(change.get("corrections", {}).get(key)), "移除已登记要点须注明纠正依据")
        if key in change.get("corrections", {}):
            state.setdefault("corrections", []).append(
                dict(item=key, at=now(), reason=change["corrections"][key], previous=old)
            )
        state["reviews"][key] = dict(review, at=now())
    state["revision"] += 1


def inventory(state):
    return {item for stream in state["streams"].values()
            for batch in stream["batches"] for item in batch["ids"]}


def contains(line, term):
    # Do not match 8 in 18 or 8.5, even when surrounded by non-Latin text.
    term = normalize(term).strip()
    left = r"(?<!\d)(?<!\d\.)" if term[0].isdigit() else ""
    right = r"(?!\d|\.\d)" if term[-1].isdigit() else ""
    return bool(re.search(left + re.escape(term) + right, normalize(line)))


def cited_lines(pages, numbered=False):
    lines = defaultdict(list)
    for page, (data, body) in pages.items():
        resources = {s["id"]: s["resource"] for s in data.get("sources", [])}
        for number, line in enumerate(body.splitlines()):
            if line.lstrip().startswith("[^"):
                continue
            for sid in re.findall(r"\[\^([^\]]+)\](?!:)", line):
                if sid in resources:
                    prose = re.sub(r"\[\^[^\]]+\]", "", line)
                    lines[page, sid, resources[sid]].append((number, prose) if numbered else prose)
    return lines


def evaluate(state, pages, test=None):
    """Compare upstream expectations with cited prose, independently of page health."""
    streams = {}
    gaps = defaultdict(list)
    if not state["streams"]:
        gaps["inventory"].append("未登记获准范围")
    for key, stream in state["streams"].items():
        count = sum(b["count"] for b in stream["batches"])
        streams[key] = dict(count=count, pages=len(stream["batches"]), next=stream["next"])
        if stream.get("blocked"):
            gaps["blocked"].append([key, stream["blocked"]])
        if stream["next"] is not None:
            gaps["pagination"].append(key)
        unique = len({i for b in stream["batches"] for i in b["ids"]})
        if unique < stream.get("total", 0):
            gaps["short"].append([key, unique, stream["total"]])
    hits = inventory(state)
    lines = cited_lines(pages)
    required = {"project.md"} | {
        name for name, (data, _) in pages.items()
        if data["type"] in ("Topic", "Decision") and data["status"] != "deprecated"
    }
    evidence = defaultdict(list)
    excluded = 0
    for key in sorted(hits):
        row = state["reviews"].get(key, {})
        status = row.get("state", "unread")
        if status == "excluded":
            excluded += 1
            continue
        if status != "read":
            gaps[status].append([key, row.get("reason")])
            continue
        for i, point in enumerate(row["points"]):
            page, name = point["page"], point["topic"]
            values = lines.get((page, point["source"], point.get("resource", key)), [])
            found = [line for line in values if all(contains(line, t) for t in point["terms"])]
            if not found:
                gaps["unwritten" if values else "uncited"].append([key, i, name, page])
            else:
                required.discard(page)
            evidence[name].append((key, i, point, found))
    if required:
        gaps["unmapped_pages"] = sorted(required)
    topics = {}
    if test is not None:
        fields(test, ["topic", "version", "answers", "limits"])
        require(text(test["topic"]) and text(test["limits"])
                and isinstance(test["answers"], list), "请提供专题作答、边界及原件要点")
        require(test["topic"] in evidence, "未登记该专题的证据")
    for name in sorted(set(evidence) | set(state["questions"])):
        question = state["questions"].get(name)
        rows = evidence[name]
        linked = {p["page"] for _, _, p, _ in rows}
        version = token([name, question, rows, {p: pages.get(p) for p in linked}])
        valid = bool(question and rows and all(row[3] for row in rows))
        if test is not None and test["topic"] == name:
            require(valid and version == test["version"], "问题、依据或页面已变化，先补齐并重读")
            pending = {(key, i): (point, found) for key, i, point, found in rows}
            for claim in test["answers"]:
                fields(claim, ["item", "point", "answer"])
                answer = claim["answer"]
                require(text(answer) and text(claim["item"]) and type(claim["point"]) is int,
                        "请注明原件、要点序号及答案")
                match = pending.pop((claim["item"], claim["point"]), None)
                require(match and all(contains(answer, t) for t in match[0]["terms"]),
                        "答案未覆盖指定原件的要点或重复作答")
                require(any(not unsupported(answer, line) for line in match[1]),
                        "答案中的数量、日期或状态与对应引证不符")
            require(not pending, "遗漏专题要点 " + str(list(pending)[:3]))
            state["tested"][name] = dict(version=version, at=now())
            state["revision"] += 1
        tested = valid and state["tested"].get(name, {}).get("version") == version
        if not question:
            gaps["no_question"].append(name)
        if not rows:
            gaps["no_evidence"].append(name)
        if not tested:
            gaps["untested"].append(name)
        topics[name] = dict(question=question, version=version, points=len(rows), tested=tested)
    import scope_plan
    return dict(revision=state["revision"], streams=streams, hits=len(hits), excluded=excluded,
                scope=scope_plan.progress(state),
                topics=topics, gaps=dict(gaps), passed=not gaps, requires_semantic_review=True)


def load_state(db):
    return meta(db, KEY, dict(revision=0, streams={}, reviews={}, questions={}, tested={}))


def summary(result, offset=0, limit=30):
    require(offset >= 0 and 1 <= limit <= 500, "偏移须非负，limit 取 1 到 500")
    gaps = result["gaps"]
    return dict(result, gap_counts={k: len(v) for k, v in gaps.items()},
                gaps={k: v[offset:offset + limit] for k, v in gaps.items()},
                next_offset=offset + limit if any(len(v) > offset + limit for v in gaps.values()) else None)


def run(root, db, change=None, test=None, show=False, offset=0, limit=30):
    state = load_state(db)
    if show:
        return state
    if change is not None:
        update(state, change)
    pages = {}
    _, errors, _ = citations(root, pages)
    result = evaluate(state, pages, test)
    if errors:
        result.update(errors=errors, passed=False)
        require(test is None, "知识页有错误，不能记录验收")
    if change is not None or test is not None:
        save(db, KEY, state)
    return summary(result, offset, limit)
