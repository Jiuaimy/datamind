"""Approved SQL expressions and searchable business metadata."""

METRICS = {
    "销售额": "SUM(gmv)",
    "订单量": "COUNT(*)",
    "退款金额": "SUM(refunded)",
    "退款率": "ROUND(100.0 * COUNT(*) FILTER (WHERE refunded > 0) / NULLIF(COUNT(*),0),2)",
    "客单价": "ROUND(AVG(gmv),2)",
    "净销售额": "SUM(gmv-refunded)",
    "已发货订单量": "COUNT(shipped_on)",
}
DIMS = {
    "地区": "region",
    "品类": "category",
    "月份": "TO_CHAR(ordered_on,'YYYY-MM')",
    "合计": "'全部'::text",
    "渠道": "channel",
}
ALIASES = {
    "销售额": "销售额|成交额|GMV|营收",
    "订单量": "订单量|订单数|单量|多少单",
    "退款金额": "退款金额|退款额",
    "退款率": "退款率|退款比例",
    "客单价": "客单价|每单均价",
    "净销售额": "净销售额|净收入",
    "已发货订单量": "已发货订单量|已发货单量|发货单数",
}
FILTERS = {
    "channel": ["直营", "平台", "小程序"],
    "region": ["华东", "华南", "华北", "西南", "华中"],
    "category": ["家居", "数码", "服饰"],
}

DEFINITIONS = {
    "销售额": "支付订单的实付金额之和",
    "订单量": "成功支付的订单数",
    "退款金额": "按订单归集退款后汇总",
    "退款率": "有退款的支付订单数除以支付订单数，单位百分比",
    "客单价": "每笔支付订单的平均实付金额",
    "净销售额": "实付金额扣除退款金额",
    "已发货订单量": "物流表中存在发货日期的支付订单数",
}

DIMENSION_TERMS = {
    "地区": "地区|区域|大区",
    "品类": "品类|类别|类目",
    "月份": "各月|按月|每月|趋势|月份",
    "渠道": "渠道",
}
