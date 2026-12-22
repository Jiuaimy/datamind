"""Extract explicit query clauses and keep filter spans out of grouping."""
import re

from catalog import ALIASES, DIMENSION_TERMS, FILTERS, METRICS
from retrieval import FIELD_TERMS, METRIC_TERMS, VALUE_INDEX


FILTER_NAMES = {
    "region": "地区|地域|区域|大区",
    "category": "品类|类别|类目|商品类型|商品大类",
    "channel": "渠道|销售入口|成交入口|店铺来源",
}
MONTH_PATTERN = r"(?<!\d)(\d{1,2})月"
RELATIVE_OR_UNSUPPORTED_DATE = (
    r"几月|[上下]半年|最近|近几|近\d+|第[^，。； ]+周|"
    r"[零〇一二两三四五六七八九十百]+个?月|"
    r"第\s*\d+\s*个月|\d{1,2}月\s*\d{1,2}[日号]|\d+-\d+"
)
UNSUPPORTED_CONDITION = (
    r"大于|小于|超过|低于|不少于|不超过|不高于|高于|至少|至多|"
    r"不低于|等于|介于|[<>≤≥＝=]|排除|剔除|除[^，。；]+以外|"
    r"仅限于[^，。；]+(昵称|编号)|按[^，。；]*(昵称|订单编号)|"
    r"(?:且|同时)满足|(?:附近|以内|以外)"
)


def expression(terms):
    return "|".join(re.escape(term) for term in sorted(set(terms), key=len, reverse=True))


def scan(text, vocabulary):
    """Prefer the longest spelling at each position, leaving distinct mentions intact."""
    entries = sorted(
        ((term, key) for key, terms in vocabulary.items() for term in terms),
        key=lambda pair: -len(pair[0]),
    )
    lookup = {term.casefold(): key for term, key in entries}
    if not entries:
        return []
    pattern = expression([term for term, _ in entries])
    return [(lookup[match[0].casefold()], *match.span()) for match in re.finditer(pattern, text, re.I)]


def parse_months(text):
    if re.search(RELATIVE_OR_UNSUPPORTED_DATE, text):
        raise ValueError("请用阿拉伯数字指定月份，例如 3月到6月")
    months = [int(raw) for raw in re.findall(MONTH_PATTERN, text)]
    if any(not 1 <= m <= 12 for m in months) or any(
        y != "2025" for y in re.findall(r"(?<!\d)\d{4}(?=\s*年)", text)
    ):
        raise ValueError("数据范围为 2025 年 1 至 12 月")
    ranges = list(re.finditer(r"(\d{1,2})月\s*(?:到|至|-)\s*(\d{1,2})月", text))
    if ranges:
        if len(ranges) != 1 or len(months) != 2 or months[0] > months[1]:
            raise ValueError("月份范围无效，或包含多个时间段")
        return list(range(months[0], months[1] + 1))
    return list(dict.fromkeys(months))


def parse_filters(text, previous, use_aliases):
    conditions = dict(previous)
    grouping_text = text
    for field, names in FILTER_NAMES.items():
        clear = rf"(?:全部|所有|不限|任意)(?:{names})|(?:{names})不限"
        if re.search(clear, grouping_text):
            conditions.pop(field, None)
            grouping_text = re.sub(clear, " ", grouping_text)
    if re.search("全年|整年", grouping_text):
        conditions.pop("month", None)
    value_terms = {entry.name: entry.aliases if use_aliases else (entry.name,) for entry in VALUE_INDEX}
    spans = scan(grouping_text, value_terms)
    found = {name for name, _, _ in spans}
    for field, catalog_values in FILTERS.items():
        if matches := [value for value in catalog_values if value in found]:
            conditions[field] = matches
    for _, start, end in reversed(spans):
        grouping_text = grouping_text[:start] + " " + grouping_text[end:]
    if months := parse_months(text):
        conditions["month"] = months
    return conditions, grouping_text


def parse_dimensions(text, use_aliases):
    catalog = {}
    for dimension, labels in DIMENSION_TERMS.items():
        terms = [label for label in labels.split("|") if label not in ("按月", "各月", "每月", "趋势")]
        catalog[dimension] = [*terms, *FIELD_TERMS[dimension]] if use_aliases else terms
    all_terms = expression([term for terms in catalog.values() for term in terms])
    coordinated = rf"(?:按|分|各)\s*((?:{all_terms})(?:\s*[和与及、]\s*(?:{all_terms}))+)"
    crossed = rf"((?:{all_terms})(?:\s*[和与及、]\s*(?:{all_terms}))+)(?:交叉|组合)"
    explicit = {
        dimension
        for pattern in (coordinated, crossed)
        for match in re.finditer(pattern, text)
        for dimension, _, _ in scan(match[1], catalog)
    }
    grouped = []
    for dimension, terms in catalog.items():
        term = expression(terms)
        # Grouping is expressed by a directive, a distributive phrase, or a ranking target.
        signal = (
            rf"(?:按|分|各|每个|逐个|每一|对比|比较)\s*({term})"
            rf"|(?:{term})(?:\s*(?:维度|分布|分组|拆分))"
            rf"|(?:的|各个)(?:{term})[。！？? ]*$"
            rf"|(?:前|top)\s*[0-9一二三四五]+\s*(?:个|组)\s*(?:{term})"
        )
        if dimension in explicit or re.search(signal, text, re.I) or (
            dimension == "月份" and re.search(r"各月|每个?月|逐月|月度|按月|趋势", text)
        ):
            grouped.append(dimension)
    return grouped


def parse_metrics(text, use_aliases):
    terms = {
        key: (*labels.split("|"), *METRIC_TERMS[key]) if use_aliases else labels.split("|")
        for key, labels in ALIASES.items()
    }
    flexible = {
        "客单价": r"平均[^，。；]{0,6}(?:一单|每单|每笔)[^，。；]{0,5}(?:多少钱|花多少|实付多少)",
        "订单量": r"(?:成交|支付)(?:了)?多少笔",
    }
    # Match phrases that contain generic metric terms as one span first.
    found = set()
    if use_aliases:
        for key, pattern in flexible.items():
            text, count = re.subn(pattern, " ", text)
            if count:
                found.add(key)
    found.update(key for key, _, _ in scan(text, terms))
    return [key for key in METRICS if key in found]
