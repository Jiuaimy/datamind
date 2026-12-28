"""
多轮对话会话存储（进程内 LRU）

为每个 session_id 维护最近 N 轮的问数上下文（原始问题、改写后问题、最终执行的 SQL），
支撑多轮追问时的指代消解与条件继承（如“改看华东”“按品类拆一下”）。
"""

from __future__ import annotations

import secrets
from collections import OrderedDict
from dataclasses import asdict, dataclass
from threading import Lock


@dataclass(frozen=True)
class TurnRecord:
    """单轮问数历史记录"""

    query: str
    rewritten_query: str
    sql: str

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


class SessionStore:
    """线程安全的 LRU 会话历史管理器"""

    def __init__(self, max_sessions: int = 256, max_turns_per_session: int = 6):
        self._max_sessions = max_sessions
        self._max_turns = max_turns_per_session
        self._sessions: OrderedDict[str, list[TurnRecord]] = OrderedDict()
        self._lock = Lock()

    def ensure_session(self, session_id: str | None = None) -> str:
        """若传入 session_id 则复用并刷新 LRU，否则生成新的 session_id"""
        with self._lock:
            sid = (session_id or "").strip() or secrets.token_urlsafe(16)
            if sid in self._sessions:
                self._sessions.move_to_end(sid)
            else:
                self._sessions[sid] = []
                if len(self._sessions) > self._max_sessions:
                    self._sessions.popitem(last=False)
            return sid

    def get_history(self, session_id: str) -> list[dict[str, str]]:
        """返回指定会话的历史轮次列表（字典形式，便于写入 LangGraph State）"""
        with self._lock:
            turns = self._sessions.get(session_id, [])
            return [t.to_dict() for t in turns]

    def append_turn(
        self, session_id: str, query: str, rewritten_query: str, sql: str
    ) -> None:
        """在指定会话中追加一轮成功执行的问数记录"""
        with self._lock:
            turns = self._sessions.setdefault(session_id, [])
            turns.append(
                TurnRecord(
                    query=query,
                    rewritten_query=rewritten_query,
                    sql=sql,
                )
            )
            if len(turns) > self._max_turns:
                del turns[: len(turns) - self._max_turns]
            self._sessions.move_to_end(session_id)
            if len(self._sessions) > self._max_sessions:
                self._sessions.popitem(last=False)

    def clear_session(self, session_id: str) -> bool:
        """清空或删除指定会话"""
        with self._lock:
            return self._sessions.pop(session_id, None) is not None


session_store = SessionStore()
