"""多轮会话存储与 LangGraph 路由逻辑单元测试（离线可运行）"""

import os
import unittest

os.environ.setdefault("LLM_API_KEY", "offline-test-only")

from langgraph.constants import END

from app.agent.graph import _route_after_validate, graph
from app.core.session_store import SessionStore


class TestSessionStore(unittest.TestCase):
    def test_session_lifecycle_and_turn_cap(self):
        store = SessionStore(max_sessions=2, max_turns_per_session=2)
        s1 = store.ensure_session()
        store.append_turn(s1, "q1", "q1", "SELECT 1")
        store.append_turn(s1, "q2", "q2_rw", "SELECT 2")
        store.append_turn(s1, "q3", "q3_rw", "SELECT 3")

        hist = store.get_history(s1)
        self.assertEqual(len(hist), 2)
        self.assertEqual([h["query"] for h in hist], ["q2", "q3"])

        # LRU 淘汰最早未使用的会话
        s2 = store.ensure_session()
        store.ensure_session(s1)  # 刷新 s1
        s3 = store.ensure_session()
        self.assertEqual(store.get_history(s2), [])
        self.assertEqual(len(store.get_history(s1)), 2)
        self.assertTrue(store.clear_session(s3))
        self.assertFalse(store.clear_session(s3))


class TestGraphRouting(unittest.TestCase):
    def test_graph_contains_rewrite_and_retry_loop(self):
        nodes = set(graph.get_graph().nodes.keys())
        self.assertIn("rewrite_query", nodes)
        self.assertIn("validate_sql", nodes)
        self.assertIn("correct_sql", nodes)

    def test_validate_routing(self):
        self.assertEqual(_route_after_validate({"error": None}), "run_sql")
        self.assertEqual(
            _route_after_validate({"error": "syntax error", "retry_count": 0, "max_retries": 2}),
            "correct_sql",
        )
        self.assertEqual(
            _route_after_validate({"error": "syntax error", "retry_count": 2, "max_retries": 2}),
            END,
        )


if __name__ == "__main__":
    unittest.main()
