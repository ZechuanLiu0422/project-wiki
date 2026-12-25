"""Search is read-only. A matching line alone is not a current business fact."""

import re
import directory
from language import compact, fold, words, matches, alias_pairs
from itertools import islice
from audit import RESERVED, collect, target, validate
from changes import fact_phase
from core import date, now, require, within
from lifecycle import explicit_scope, phase, replacement


def alternatives(files, project, query, stamp, errors):
    """Expand only exact unambiguous names. Never chain aliases or rewrite historical queries."""
    groups = {}
    for name, p in files.items():
        if p.suffix != ".md" or p.name in RESERVED:
            continue
        try:
            raw = p.read_text()
            if name != "glossary.md" and (
                ("x-pw-aliases:" not in raw and not ("（" in raw or "(" in raw))
                or fold(query) not in fold(raw)
            ):
                continue
            row, body = validate(name, raw)
            require(
                row.get("x-pw-scope", {}).get("project", project) == project, "项目不符"
            )
            if phase(row, stamp) != "active":
                continue
            pairs = [
                (v["name"], v["aliases"])
                for v in row.get("x-pw-terms", [])
                if phase(v, stamp, fact=True) == "active"
            ]
            if row.get("x-pw-aliases") and isinstance(row["x-pw-aliases"], list):
                pairs.append((row["title"], row["x-pw-aliases"]))
            if row["type"] in ("Topic", "Project", "Reference"):
                pairs.extend((title, [alias]) for title, alias, _ in alias_pairs(body))
            for title, aliases in pairs:
                terms = {
                    v.strip().casefold()
                    for v in [title, *aliases]
                    if isinstance(v, str) and v.strip()
                }
                if any(compact(query) == compact(v) for v in terms):
                    groups.setdefault(title.casefold(), set()).update(terms)
        except Exception as exc:
            errors.append(name + " " + type(exc).__name__)
    if len(groups) != 1:
        return [query], sorted(groups)
    return sorted(next(iter(groups.values()))), []


def matching_lines(raw, terms):
    return [
        i
        for i, line in enumerate(raw.splitlines(), 1)
        if any(term in line.casefold() for term in terms)
    ]


def visible_lines(raw, matches):
    """Only a designated current section can promote prose on a mixed topic."""
    lines = raw.splitlines()
    marked = any(line.strip() == "## 当前有效" for line in lines)
    visible = []
    section = None
    header = True
    selected = set(matches)
    for i, line in enumerate(lines, 1):
        if header:
            if i > 1 and line.strip() == "---":
                header = False
            elif i in selected and line.startswith(
                ("title:", "description:", "x-pw-aliases:")
            ):
                visible.append(i)
            continue
        if re.match(r"^#{1,2}\s", line):
            section = line.strip()
        if i not in selected or line.startswith("[^"):
            continue
        if marked and section != "## 当前有效":
            continue
        if section not in ("## 历史沿革", "## 待核实"):
            visible.append(i)
    return visible


LEAD_LIMIT = 8


def source_leads(name, row, body, query):
    """Only return locators that can be opened with read --source."""
    if row.get("type") not in ("Topic", "Decision", "Reference"):
        return
    cited = {
        ref
        for line in body.splitlines()
        if query in line.casefold()
        for ref in re.findall(r"\[\^([^\]]+)\]", line)
    }
    notes = set(re.findall(r"^\[\^([^\]]+)\]:", body, re.M))
    for src in row.get("sources", []):
        if src["id"] not in notes:
            continue
        if src["id"] in cited or any(
            query in str(src[field]).casefold()
            for field in ("resource", "x-pw-locator")
        ):
            yield dict(page=name, source_id=src["id"])


def search(root, project, query, history=False, as_of=None, locate=False):
    query = query.strip().casefold()
    require(query and words(query), "搜索词不能为空")
    dated = as_of is not None
    stamp = date(as_of) if dated else date(now())
    files, errors = collect(within(root, "knowledge"))
    terms, ambiguous = (
        ([query], [])
        if history or dated
        else alternatives(files, project, query, stamp, errors)
    )
    hits, current, context = {}, {}, {}
    needs_review, redirects, facts = {}, {}, {}
    pages = {}
    leads = []
    tokens = set(part for t in terms for part in words(t))
    ranked = {}
    related = []

    def get_page(name, raw=None):
        if name not in pages:
            p = files.get(name)
            if not p or p.suffix != ".md" or p.name in RESERVED:
                return None
            if raw is None:
                raw = p.read_text()
            row, body = validate(name, raw)
            require(
                row.get("x-pw-scope", {}).get("project", project) == project, "项目不符"
            )
            if locate and not dated and len(leads) <= LEAD_LIMIT:
                for term in terms:
                    for lead in islice(
                        source_leads(name, row, body, term), LEAD_LIMIT + 1 - len(leads)
                    ):
                        if lead not in leads:
                            leads.append(lead)
            # An organization next to a work address is a clue, never a confirmed synonym.
            if not (dated or history) and phase(row, stamp) == "active" and "@" in body:
                for lead in directory.table_hints(name, row, body, raw):
                    company = lead["organization"]
                    domain = lead["value"].split("@")[1].split(".")[0].casefold()
                    if (
                        company
                        and re.fullmatch(r"[\w .／/（）()-]{2,60}", company)
                        and query == domain
                    ):
                        related.append(
                            dict(
                                term=company,
                                page=name,
                                line=lead["line"],
                                refs=lead["refs"],
                                reason="联系表中的邮箱域名匹配，须核实组织及简称",
                            )
                        )
            pages[name] = row
        return pages[name]

    for name, p in sorted(files.items()):
        if p.suffix != ".md" or (not history and p.name in RESERVED):
            continue
        try:
            raw = p.read_text()
            literal = history or dated
            if not literal and not matches(terms, [raw]):
                continue
            lines = (
                matching_lines(raw, terms)
                if literal
                else [
                    i
                    for i, line in enumerate(map(compact, raw.splitlines()), 1)
                    if any(t in line for t in tokens)
                ]
            )
            if not lines:
                continue
            if history:
                hits[name] = lines
                continue
            row = get_page(name, raw)
            redirected = False
            state = phase(row, stamp, as_of=dated)
            if state == "historical" and row.get("superseded_by"):
                dest = replacement(name, get_page, target)
                if dest is None:
                    needs_review[name] = "external"
                    continue
                redirects[name] = dest
                redirected = True
                name, row, lines = dest, get_page(dest), []
                state = phase(row, stamp)
                raw = files[name].read_text()
            if state in ("historical", "expired", "future"):
                continue
            if dated and state == "draft":
                continue
            if state in ("pending", "stale") or (
                state == "draft" and not row.get("x-pw-work")
            ):
                needs_review[name] = state
                continue
            visible = visible_lines(raw, lines)
            fields = directory.fields(row, stamp)
            split = raw.splitlines()
            eligible = [split[i - 1] for i in visible]
            if not literal and not matches(terms, eligible + fields):
                visible = []
            field_hit = state == "active" and (
                any(query in field.casefold() for field in fields)
                if literal
                else matches(terms, fields)
            )
            # A page without a start date may still contain individually dated facts.
            if state == "undated" and (
                row["status"] != "stable"
                or row.get("x-pw-business-state") == "historical"
            ):
                continue
            matched = []
            for fact in row.get("x-pw-facts", []):
                if not (
                    visible
                    or redirected
                    or (
                        query in (fact["key"] + " " + fact["value"]).casefold()
                        if literal
                        else matches(terms, [fact["key"], fact["value"]])
                    )
                ):
                    continue
                fact_state = fact_phase(row, fact, stamp, as_of=dated)
                if fact_state == "active" and state != "draft":
                    matched.append(fact)
                elif fact_state == "pending":
                    needs_review[name] = "pending"
            if matched:
                facts[name] = matched
            if state == "undated":
                visible = []
            if not (visible or matched or redirected or field_hit):
                continue
            explicit = explicit_scope(row, raw)
            bucket = current if state == "active" and explicit else context
            if not literal:
                score = (
                    (40 if bucket is current else 0)
                    + (30 if matches(terms, [row["title"]]) else 0)
                    + (15 if matches(terms, [row["description"]]) else 0)
                )
                score += (
                    10
                    if any(matches(terms, [f["key"], f["value"]]) for f in matched)
                    else 0
                ) + (5 if any(compact(query) in compact(x) for x in eligible) else 0)
                ranked[name] = max(score, ranked.get(name, 0))
            if name not in hits or visible:
                hits[name] = bucket[name] = visible
        except Exception as exc:
            errors.append(
                name
                + " "
                + (str(exc)[:120] if type(exc) is ValueError else type(exc).__name__)
            )
    result = dict(
        mode="history" if history else "as-of" if dated else "current",
        expanded=[t for t in terms if t != query],
        ambiguous=ambiguous,
        related=related[:LEAD_LIMIT],
        ranked=sorted(ranked, key=lambda n: (-ranked[n], n)),
        hits=hits,
        current=current,
        context=context,
        facts=facts,
        needs_review=needs_review,
        redirects=redirects,
        errors=errors,
    )
    if locate:
        if not history and not dated and not current and not facts:
            result["discovery"] = dict(
                reason="检索不完整" if errors else "未定位到现行依据",
                leads=leads[:LEAD_LIMIT],
                more=len(leads) > LEAD_LIMIT,
                next="先核对线索和已有来源。仍有缺口时按来源发现手册在获准范围内查找，必要时向本人追问。",
            )
        for key in ("hits", "facts", "current", "context"):
            result[key] = sorted(result[key], key=lambda n: (-ranked.get(n, 0), n))
    return result
