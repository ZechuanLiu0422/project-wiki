"""Source-first questions for a conversation using only the project knowledge."""

from core import meta, now, require, save
from factcheck import unsupported
from intake_review import cited_lines, contains, fields, load_state, text, token
from takeover import citations

KEY = "conversation_benchmark_v1"


def strings(values):
    return (
        isinstance(values, list)
        and values
        and all(map(text, values))
        and len(set(values)) == len(values)
    )


def register(state, change, hits):
    cases = state.setdefault("cases", {})
    new = change.get("cases", {})
    amendments = change.get("amendments", {})
    require(
        isinstance(new, dict)
        and new
        and isinstance(amendments, dict)
        and amendments.keys() <= new.keys(),
        "请按编号登记问题和修订依据",
    )
    for name, case in new.items():
        fields(case, ["question", "checks", "avoid"])
        require(
            text(name)
            and text(case["question"])
            and strings(case["avoid"])
            and isinstance(case["checks"], list)
            and case["checks"],
            "缺少真实问题、必答要点或容易误判的反例",
        )
        for check in case["checks"]:
            fields(check, ["topic", "items", "terms"])
            require(
                text(check["topic"])
                and strings(check["terms"])
                and strings(check["items"])
                and set(check["items"]) <= hits,
                "须用已登记原件、专题与可核实的原词出题",
            )
        if name in cases:
            require(text(amendments.get(name)), "修改基准题须保留修订依据")
            state.setdefault("case_history", []).append(
                dict(name=name, previous=cases[name], reason=amendments[name], at=now())
            )
        cases[name] = dict(case, at=now())


def match(check, claim, points, lines):
    """The same cited line must support the answer and its source bindings."""
    answer = claim["answer"]
    if not all(contains(answer, t) for t in check["terms"]):
        return False
    support = None
    used = set()
    anchored = False
    for item in check["items"]:
        found = set()
        for p in points.get(item, []):
            page, sid = p["page"], p["source"]
            ref = page + "#" + sid
            if ref not in claim["refs"]:
                continue
            for number, line in lines.get((page, sid, p.get("resource", item)), []):
                if all(
                    contains(line, t) for t in check["terms"] + p["terms"]
                ) and not unsupported(answer, line):
                    found.add((page, number))
                    anchored |= p["topic"] == check["topic"]
                    used.add(ref)
        support = found if support is None else support & found
        if not support:
            return False
    return anchored and used == set(claim["refs"]) and len(used) == len(check["items"])


def evaluate(db, state, pages, submission=None, prompts=False):
    cases = state.get("cases", {})
    receipt = meta(db, KEY, {})
    points = {k: v["points"] for k, v in state["reviews"].items() if v.get("points")}
    topics = set(state["questions"]) | {
        p["topic"] for rows in points.values() for p in rows
    }
    areas = state.get("plan", {}).get("areas", {})
    version = token(
        [
            state.get("plan"),
            state["streams"],
            state["reviews"],
            state["questions"],
            cases,
            pages,
        ]
    )
    if receipt.get("version") != version:
        receipt = dict(version=version, results={})
    results = receipt["results"]
    checks = [check for c in cases.values() for check in c["checks"]]
    tested_items = {i for check in checks for i in check["items"]}
    gaps = {}
    if not cases:
        gaps["cases"] = ["先从原件和本人问题建立对话基准"]
    missing = topics - {check["topic"] for check in checks}
    if missing:
        gaps["topics"] = sorted(missing)
    invalid = tested_items - points.keys()
    if invalid:
        gaps["evidence"] = sorted(invalid)
    missing = []
    for area, keys in areas.items():
        items = {
            i
            for k in keys
            for b in state["streams"].get(k, {}).get("batches", [])
            for i in b["ids"]
            if i in points
        }
        if items and not items.intersection(tested_items):
            missing.append(area)
    if missing:
        gaps["areas"] = missing
    links = sum(len(c["items"]) > 1 for c in checks)
    if len(points) > 1 and not links:
        gaps["links"] = ["需跨原件核对关联、差异或适用边界"]
    if submission is not None:
        fields(submission, ["version", "answers", "mode"])
        require(submission["version"] == version, "资料或题库已变化，请重新出题")
        answers = submission["answers"]
        require(
            submission["mode"] in ("simulation", "fresh")
            and isinstance(answers, dict)
            and answers
            and answers.keys() <= cases.keys(),
            "请核对试答方式与题号",
        )
        lines = cited_lines(pages, numbered=True)
        for name, claims in answers.items():
            case = cases[name]
            require(isinstance(claims, list), "每题按必答项顺序逐条提交")
            errors = []
            for i, claim in enumerate(claims):
                fields(claim, ["answer", "refs"])
                require(
                    text(claim["answer"]) and strings(claim["refs"]),
                    "逐条附答案和页内引证",
                )
                if (
                    i >= len(case["checks"])
                    or any(contains(claim["answer"], t) for t in case["avoid"])
                    or not match(case["checks"][i], claim, points, lines)
                ):
                    errors.append(i + 1)
            errors.extend(range(len(claims) + 1, len(case["checks"]) + 1))
            results[name] = dict(at=now(), mode=submission["mode"], failed=errors)
        save(db, KEY, receipt)
    passed = {k for k, r in results.items() if not r["failed"]}
    if cases.keys() - passed:
        gaps["unanswered"] = sorted(cases.keys() - results.keys())
        gaps["failed"] = {k: v["failed"] for k, v in results.items() if v["failed"]}
        gaps = {k: v for k, v in gaps.items() if v}
    report = dict(
        version=version,
        total=len(cases),
        correct=len(passed),
        checks=len(checks),
        cross_checks=links,
        fresh=sum(results[k]["mode"] == "fresh" for k in passed),
        passed=not gaps,
        gaps=gaps,
        requires_semantic_review=True,
    )
    report["all_fresh"] = bool(report["passed"] and report["fresh"] == report["total"])
    if prompts:
        report["questions"] = {k: c["question"] for k, c in cases.items()}
    return report


def run(root, db, submission):
    pages = {}
    _, errors, _ = citations(root, pages)
    require(not errors, "请先处理知识页错误 " + str(errors[:3]))
    return evaluate(db, load_state(db), pages, submission, prompts=True)
