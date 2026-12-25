"""Conservative contradiction checks. Passing a comparison never proves the prose."""

import re
import unicodedata
from decimal import Decimal

UNITS = {
    "元": "cny",
    "人民币": "cny",
    "元人民币": "cny",
    "美元": "usd",
    "美金": "usd",
    "欧元": "eur",
    "秒": "s",
    "毫秒": "ms",
    "小时": "h",
    "天": "day",
    "套": "set",
    "件": "pc",
    "个": "个",
    "台": "台",
    "次": "次",
    "人": "人",
    "万元": "万元",
    "%": "%",
    "千克": "kg",
    "公里": "km",
    "分钟": "min",
}
CURRENCY = {"$": "usd", "¥": "cny", "€": "eur"}
NUMBER = re.compile(
    r"(?<![a-z0-9.])(?:(usd|cny|eur|[$¥€])\s*)?(-?\d+(?:\.\d+)?)\s*("
    + "|".join(sorted(UNITS, key=len, reverse=True))
    + r"|(?:sets?|pcs?|usd|cny|eur|ms|s|h|min|days?|kg|km)\b)?",
    re.I,
)
DATES = re.compile(
    r"(?<!\d)(?:(\d{4})\s*[年./-]\s*)?(\d{1,2})\s*[月/-]\s*(\d{1,2})(?:日)?(?!\d)"
)
STATUS = {
    "下单": r"已(?:经|确认|正式)?(?:下单|订购|发出?订单|发出?\s*PO)|(?:确认|正式)下单|订单已(?:确认|生效)|order (?:placed|confirmed)",
    "批准": r"已(?:经|获|通过)?(?:审批通过|批准|获批)|审批已通过|\bapproved\b",
    "发出": r"已(?:经|正式)?(?:发送|发出|回复|回信)|\bsent\b",
    "交付": r"已(?:经|完成)?(?:交付|送达)|\bdelivered\b",
    "验收": r"已(?:经|通过)?验收|验收通过|\baccepted\b",
    "承诺": r"已(?:经|明确)?承诺|承诺(?:于|在|按期|交付)|保证交付",
    "敲定": r"已(?:经)?(?:确认|确定|敲定|定稿)|双方一致同意|\bconfirmed\b",
}
NEG = re.compile(
    r"未|没有|不(?:能|是|代表|可|等|应|算|构成|承诺)|并非|待|拟|是否|如果|如若|仅假设|要求|无证据|尚无|不能据此认定|\b(?:not|no|never|if)\b",
    re.I,
)


def normalize(text):
    return re.sub(
        r"(?<=\d),(?=\d{3}(?:\D|$))", "", unicodedata.normalize("NFKC", text).casefold()
    )


def quantities(text):
    text = DATES.sub(" ", normalize(text))
    for m in NUMBER.finditer(text):
        prefix, num, suffix = m.groups()
        unit = prefix or suffix
        if not unit:
            continue
        unit = CURRENCY.get(unit, UNITS.get(unit, unit))
        yield Decimal(num), {"sets": "set", "pcs": "pc", "days": "day"}.get(unit, unit)


def dates(text):
    for year, month, num in DATES.findall(normalize(text)):
        if 1 <= int(month) <= 12 and 1 <= int(num) <= 31:
            yield (int(year) if year else None, int(month), int(num))


def positive(text, pattern):
    for clause in re.split(r"[，,；;。！？\n]", text):
        if re.search(r"(?:不构成|并非|未作|不能视为).{0,8}承诺",clause) and "承诺" in pattern:
            continue
        for m in re.finditer(pattern, clause, re.I):
            if not NEG.search(clause[: m.start()]) and not re.match(
                "前|后再|后才|后方|条件", clause[m.end() :]
            ):
                return True
    return False


def unsupported(claim, evidence):
    errors = []
    values = set(quantities(evidence))
    for value, unit in quantities(claim):
        if (value, unit) not in values:
            errors.append(f"数量、金额或单位缺依据 {value} {unit}")
    known = set(dates(evidence))
    for y, m, d in dates(claim):
        if not any(
            (not y or year == y) and (m, d) == (month, num)
            for year, month, num in known
        ):
            errors.append("日期与依据不符")
    for event, pattern in STATUS.items():
        if positive(claim, pattern) and not positive(evidence, pattern):
            errors.append("依据未证明" + event)
    return list(dict.fromkeys(errors))


def check_result(result, claims):
    """Check a clause against one basis, never the union of unrelated prices."""
    def compact(text):
        return re.sub(r"\s+", "", normalize(text))

    for match in re.finditer(r"[^，。；;\n]+", result):
        part = match[0]
        past = re.search(r"此前|历史|早期|上版|旧版|曾经|原先|原为|previously|formerly", part, re.I)
        rows = claims["history" if past or not claims["current"] else "current"]
        if not rows:
            errors = unsupported(part, "")
            if errors:
                raise ValueError("实际产出 " + "、".join(errors))
            continue
        units = {u for _, u in quantities(part)}
        dated = any(dates(part))
        if not units and not dated and len(rows) > 1:
            # Do not silently accept an unlabelled price copied without its currency.
            numbers = {Decimal(m[2]) for m in NUMBER.finditer(normalize(part))}
            if numbers and any(v in numbers for _, _, basis in rows for v, _ in quantities(basis)):
                raise ValueError("同类数值请写明单位及对应对象")
        if units or dated:
            # If competing facts share a unit, require an explicit binding.
            peers = [(key, claim, basis) for key, claim, basis in rows
                     if units.intersection(u for _, u in quantities(basis))
                     or (dated and any(dates(basis)))]
            if len(peers) > 1:
                text = compact(part)
                label = re.split(r"[0-9$¥€]", text, maxsplit=1)[0].rstrip(":为是")
                named = [r for r in peers if r[0] and (compact(r[0]) in text
                         or (len(label) >= 2 and label in compact(r[0])))]
                rows = named or [r for r in peers if compact(r[1]) == text and label]
                if not label and not rows:
                    # A comma may join two quantities from one verified fact.
                    # Bind the complete pair, not just the second number.
                    through = compact(result[:match.end()])
                    rows = [r for r in peers if "，" in r[1]
                            and through.endswith(compact(r[1]))
                            and compact(r[1]) in compact(r[2])]
                if len(rows) != 1:
                    raise ValueError("同类数值请按对象分句，写明唯一事实键或逐条使用对应的完整结论")
        checks = [unsupported(part, basis) for _, _, basis in rows]
        if all(checks):
            raise ValueError("实际产出 " + "、".join(min(checks, key=len)))
