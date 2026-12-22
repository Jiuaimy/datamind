"""Search small, curated text catalogs without model or database dependencies."""
from dataclasses import dataclass
from math import sqrt
import re

from catalog import ALIASES, METRICS, DEFINITIONS, DIMENSION_TERMS, FILTERS


@dataclass(frozen=True)
class Entry:
    name: str
    aliases: tuple[str, ...]
    description: str = ""
    field: str = ""


METRIC_TERMS = {
    "销售额": ("卖了多少钱", "收了多少钱", "实收总额", "卖货收入"),
    "订单量": ("成交多少笔", "成交笔数", "支付笔数"),
    "退款金额": ("退了多少钱", "退回多少钱", "退回金额"),
    "退款率": ("退单占比", "退货占比", "有退款的比例"),
    "客单价": ("平均每笔", "平均花费", "一单平均花多少钱"),
    "净销售额": ("扣退款后", "扣掉退款", "净实收"),
    "已发货订单量": ("多少单发出了", "发货笔数", "已出库单数"),
}
FIELD_TERMS = {
    "地区": ("地域", "按哪儿", "地理分布"),
    "品类": ("商品大类", "商品类型", "货品类别"),
    "月份": ("逐月", "月度", "按时间走势"),
    "渠道": ("销售入口", "成交入口", "店铺来源"),
}
VALUE_TERMS = {
    "直营": ("直营店", "自营"),
    "平台": ("平台店", "第三方平台"),
    "小程序": ("微信店", "微信小店"),
    "数码": ("电子产品", "电子类"),
    "服饰": ("衣服", "服装"),
    "家居": ("家具", "家用品"),
    "华东": ("东部大区",),
    "华北": ("北部大区",),
    "华南": ("南部大区",),
}

METRIC_INDEX = tuple(
    Entry(name, (*re.split(r"\|", ALIASES[name]), *METRIC_TERMS[name]), DEFINITIONS[name])
    for name in METRICS
)
FIELD_INDEX = tuple(
    Entry(name, (*DIMENSION_TERMS[name].split("|"), *FIELD_TERMS[name]))
    for name in DIMENSION_TERMS
)
VALUE_INDEX = tuple(
    Entry(value, (value, *VALUE_TERMS.get(value, ())), field=field)
    for field, values in FILTERS.items()
    for value in values
)


def normalize(text):
    return re.sub(r"[^\w]", "", text.casefold())


def grams(text):
    return {text[i:i+2] for i in range(len(text) - 1)}


def rank(question, index):
    query = normalize(question)
    tokens = grams(query)
    result = []
    for entry in index:
        aliases = [normalize(alias) for alias in entry.aliases]
        match = max((len(alias) for alias in aliases if alias in query), default=0)
        vector = grams(normalize(entry.name + entry.description + " ".join(entry.aliases)))
        similarity = len(tokens & vector) / sqrt(max(1, len(tokens) * len(vector)))
        if match or similarity:
            result.append(dict(name=entry.name, field=entry.field, description=entry.description,
                               match=match, score=round(match + similarity, 4)))
    return sorted(result, key=lambda row: (-row["score"], row["name"]))[:5]


def recall_fields(state):
    return {"fields": rank(state["question"], FIELD_INDEX)}


def recall_metrics(state):
    return {"metrics": rank(state["question"], METRIC_INDEX)}


def recall_values(state):
    return {"values": rank(state["question"], VALUE_INDEX)}
