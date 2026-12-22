"""Run this checkout on an ephemeral loopback socket before exercising HTTP."""
import os
import socket
import sys
import subprocess
import threading
import time
from contextlib import contextmanager

import httpx
import uvicorn

from database import connect


@contextmanager
def serve():
    from app import app

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                if not worker.is_alive():
                    raise RuntimeError("Gateway failed to start")
                time.sleep(.05)
            else:
                raise TimeoutError("Gateway not ready")
            yield url
        finally:
            server.should_exit = True
            worker.join(timeout=5)


def verify_catalog(client):
    assert "已发货订单量" in client.get("/catalog").raise_for_status().json()["metrics"]
    with connect(True) as db:
        expected = db.execute("""
            SELECT c.channel, COUNT(s.order_id)
            FROM payments p JOIN order_channels c USING(order_id)
            LEFT JOIN shipments s USING(order_id)
            GROUP BY c.channel
        """).fetchall()
    with connect() as db:
        assert db.execute("SELECT has_table_privilege('shipments','SELECT')").fetchone() == (False,)
    out = client.post("/ask", json={"question": "按渠道统计已发货订单量"}).raise_for_status().json()
    assert {r["渠道"]: r["已发货订单量"] for r in out["rows"]} == dict(expected)
    print("catalog, 3 channel totals and denied shipment table verified", flush=True)


if __name__ == "__main__":
    stage = int(sys.argv[1])
    with serve() as url, httpx.Client(base_url=url, trust_env=False, timeout=60) as client:
        verify_catalog(client)
        if stage >= 2:
            question = "电子产品按渠道看净收入"
            out = client.post("/ask", json={"question": question}).raise_for_status().json()
            trace = out["trace"]["recall"]
            for key, expected in (("fields", "渠道"), ("metrics", "净销售额"), ("values", "数码")):
                assert trace[key][0]["name"] == expected, trace
            print("three parallel retrieval branches verified", flush=True)
            if stage >= 3:
                assert out["plan"]["filters"] == {"category": ["数码"]}
                assert out["plan"]["metrics"] == ["净销售额"]
                from app import model_plan
                proposal, tokens = model_plan("卖了多少钱", {}, {})
                assert tokens > 0 and "销售额" in proposal["metrics"]
                from evaluate import oracle, base
                assert out["rows"] == oracle(base(), "渠道", "净销售额", category="数码")
                print("grounded model plan, compile and EXPLAIN verified", flush=True)
        if stage >= 4:
            env = os.environ | {"DATAMIND_EVAL_URL": url + "/"}
            subprocess.run(["node", "ui-test.mjs"], env=env, check=True)
        if "--regression" in sys.argv:
            os.environ["DATAMIND_EVAL_URL"] = url
            os.environ["DATAMIND_EVAL_OUT"] = f".local/stage-{stage}-regression.json"
            from evaluate import main
            main()
