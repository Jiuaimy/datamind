"""Local development checks. Oracle uses base tables, never the sales view."""

import json
import os
from collections import defaultdict
from decimal import Decimal as D, ROUND_HALF_UP
from time import monotonic
from pathlib import Path
import httpx
from app import execute, repair, validate, ROOT, connect


def base():
    with connect(True) as db:
        refunds = defaultdict(int)
        for oid, value in db.execute("select order_id,amount from refunds"):
            refunds[oid] += value
        return [
            (d.month, r, c, v, refunds[i], channel, shipped)
            for i, d, r, c, v, channel, shipped in db.execute("""
        select o.id,o.ordered_on,c.region,p.category,t.amount,ch.channel,sh.order_id IS NOT NULL
        from payments t join orders o on o.id=t.order_id join products p on p.id=o.product_id
        join customers c on c.id=o.customer_id
        left join order_channels ch on ch.order_id=o.id
        left join shipments sh on sh.order_id=o.id""")
        ]


def oracle(data, keys, metrics, months=(), region=None, category=None, top=None, channel=None):
    groups = defaultdict(list)
    for m, r, c, v, f, ch, shipped in data:
        if (
            (months and m not in months)
            or (region and r != region)
            or (category and category != c)
            or (channel and channel != ch)
        ):
            continue
        labels = {"月份": f"2025-{m:02}", "地区": r, "品类": c, "合计": "全部", "渠道": ch}
        groups[tuple(labels[k] for k in keys.split())].append((v, f, shipped))
    result = []
    for group, rows in sorted(groups.items()):
        total = sum(v for v, _, _ in rows)
        back = sum(f for _, f, _ in rows)
        n = len(rows)
        values = {
            "销售额": total,
            "净销售额": total - back,
            "退款金额": back,
            "订单量": n,
            "已发货订单量": sum(shipped for _, _, shipped in rows),
            "退款率": (D(100) * sum(f > 0 for _, f, _ in rows) / n).quantize(
                D(".01"), ROUND_HALF_UP
            ),
            "客单价": (total / n).quantize(D(".01"), ROUND_HALF_UP),
        }
        result.append(
            dict(zip(keys.split(), group))
            | {k: float(values[k]) for k in metrics.split()}
        )
    if top:
        result.sort(key=lambda row: -row[metrics.split()[0]])
    return result[:top]


def main():
    data = base()
    checks = []
    with httpx.Client(
        base_url=os.getenv("DATAMIND_EVAL_URL", "http://127.0.0.1:8092"), timeout=45, trust_env=False
    ) as client:
        session = None

        def test(q, *args, follow=False, **kwargs):
            nonlocal session
            start = monotonic()
            res = client.post(
                "/ask", json={"question": q, "session": session if follow else None}
            )
            out = res.raise_for_status().json()
            session = out["session"]
            ok = (
                out["rows"] == oracle(data, *args, **kwargs)
                and out["trace"]["follow"] == follow
            )
            checks.append(
                dict(
                    q=q,
                    matched=ok,
                    ms=round(1000 * (monotonic() - start)),
                    rows=len(out["rows"]),
                    repairs=out["repairs"],
                )
            )
            print(checks[-1], flush=True)
            return out

        sample = test(
            "按地区统计3月销售额、退款率、客单价", "地区", "销售额 退款率 客单价", [3]
        )
        test("改看4月", "地区", "销售额 退款率 客单价", [4], follow=True)
        test("只看华东", "地区", "销售额 退款率 客单价", [4], "华东", follow=True)
        test("改按品类看订单量", "品类", "订单量", [4], "华东", follow=True)
        test("改看全年每月净收入", "月份", "净销售额", region="华东", follow=True)
        for m in range(1, 13):
            test(f"{m}月各品类退款额和订单数", "品类", "订单量 退款金额", [m])
        test("2025年GMV", "合计", "销售额")
        test("各地区各品类客单价", "地区 品类", "客单价")
        test("2月到5月数码每月退款比例", "月份", "退款率", range(2, 6), category="数码")
        test("销售额前三的地区", "地区", "销售额", top=3)
        test("华南服饰每月成交额", "月份", "销售额", region="华南", category="服饰")
        test("全年的净销售额和退款金额", "合计", "净销售额 退款金额")
        test("卖了多少钱", "合计", "销售额")
        rejected = []
        for q in (
            "删除订单",
            "库存多少",
            "今年销售额",
            "2024年营收",
            "13月退款率",
            "去年利润",
        ):
            assert client.post("/ask", json={"question": q}).status_code == 422, q
            rejected.append(q)
        assert (
            client.post(
                "/ask", json={"question": "订单量", "session": "missing"}
            ).status_code
            == 409
        )
    sql = sample["sql"]
    injected = []
    for bad in [sql.replace(" GROUP BY 1", ""), sql.replace("gmv", "missing")]:
        state = dict(plan=sample["plan"], sql=bad, repairs=[])
        state.update(execute(state))
        assert state["error"]
        injected.append(state["error"])
        state.update(repair(state))
        assert execute(state)["rows"] == json.loads(
            json.dumps(sample["rows"]), parse_float=D
        )
        try:
            repair(state | {"sql": bad})
        except ValueError:
            pass
        else:
            raise AssertionError("repair limit")
    for bad in (
        "DELETE FROM sales",
        "SELECT * FROM orders",
        "SELECT gmv FROM sales;SELECT 1",
        "SELECT gmv INTO x FROM sales",
    ):
        try:
            validate(bad)
        except ValueError:
            pass
        else:
            raise AssertionError(bad)
    with connect() as db:
        assert db.execute("show transaction_read_only").fetchone() == ("on",)
        assert db.execute(
            "select has_table_privilege('orders','SELECT'),has_table_privilege('sales','INSERT')"
        ).fetchone() == (False, False)
    report = dict(
        matched=sum(c["matched"] for c in checks),
        checks=checks,
        rejected=rejected,
        injected=injected,
    )
    Path(os.getenv("DATAMIND_EVAL_OUT", ROOT / "evaluation.json")).write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8"
    )
    assert report["matched"] == len(checks)


if __name__ == "__main__":
    main()
