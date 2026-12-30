import sqlite3
from logger import logger
from datetime import datetime
import os

DB_NAME = os.path.join(os.path.dirname(os.path.abspath(__file__)), "chat.db")

def check_key(key: str) -> dict | None:
    """校验邀请码。有效返回 {"label": 备注} 并把 used 加 1，无效返回 None。"""
    key = (key or "").strip()  # 防止从 URL 带进来空格
    if not key:
        return None

    conn = sqlite3.connect(DB_NAME)
    try:
        row = conn.execute(
            "SELECT label, expires_at, max_uses, used, revoked FROM access_keys WHERE key=?",
            (key,),
        ).fetchone()
        if not row:
            return None

        label, expires_at, max_uses, used, revoked = row

        if revoked:  # 已吊销
            return None
        if expires_at and expires_at < datetime.now().strftime("%Y-%m-%d %H:%M:%S"):  # 已过期
            return None
        if max_uses and used >= max_uses:  # 次数用尽
            return None

        conn.execute("UPDATE access_keys SET used = used + 1 WHERE key=?", (key,))
        conn.commit()
        return {"label": label}
    finally:
        conn.close()  # 连接一定要关，异常也不漏


def key_is_valid(key: str) -> bool:
    """只判断邀请码现在能不能用，不消耗次数（给 GET / 放行页面用）。"""
    key = (key or "").strip()
    if not key:
        return False

    conn = sqlite3.connect(DB_NAME)
    try:
        row = conn.execute(
            "SELECT expires_at, max_uses, used, revoked FROM access_keys WHERE key=?",
            (key,),
        ).fetchone()
        if not row:
            return False

        expires_at, max_uses, used, revoked = row

        if revoked:
            return False
        if expires_at and expires_at < datetime.now().strftime("%Y-%m-%d %H:%M:%S"):
            return False
        if max_uses and used >= max_uses:
            return False
        return True
    finally:
        conn.close()

def init_db():
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()

    cursor.execute("""
                CREATE TABLE IF NOT EXISTS history (
                   id INTEGER PRIMARY KEY AUTOINCREMENT,
                   session_id TEXT NOT NULL,
                   role TEXT NOT NULL,
                   content TEXT NOT NULL)""")

    conn.commit()
    cursor.close()
    conn.close()

def init_access_keys():
    conn = sqlite3.connect(DB_NAME)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS access_keys (
            key        TEXT PRIMARY KEY,
            label      TEXT,
            created_at TEXT,
            expires_at TEXT,
            max_uses   INTEGER,
            used       INTEGER DEFAULT 0,
            revoked    INTEGER DEFAULT 0
        )
    """)
    conn.commit()
    conn.close()


 #  记录用户数据

def save_user_message(session_id: str, role: str, content: str):
    conn = None
    try:
        conn = sqlite3.connect(DB_NAME)
        cursor = conn.cursor()

        cursor.execute("INSERT INTO history(session_id, role, content) VALUES (?, ?, ?)", (session_id, role, content))

        conn.commit()
    except Exception as e:
        logger.error(f"数据库写入失败！session_id: {session_id}, 错误: {e}")
        if conn:
            conn.rollback()  # 事务回滚，撤销刚才一半的操作

    finally:
        if conn:
            conn.close()  # 不管死没死，绝对要把门关上

#   记录AI数据
def save_ai_message(session_id: str, role: str, content: str):
    conn = None
    try:
        conn = sqlite3.connect(DB_NAME)
        cursor = conn.cursor()

        cursor.execute("INSERT INTO history(session_id, role, content) VALUES (?, ?, ?)", (session_id, role, content))

        conn.commit()
    except Exception as e:
        logger.error(f"数据库写入失败！session_id: {session_id}, 错误: {e}")
        if conn:
            conn.rollback()  # 事务回滚，撤销刚才一半的操作

    finally:
        if conn:
            conn.close()  # 不管死没死，绝对要把门关上

def get_all_messages(session_id: str):
    conn = None
    rows = []
    try:
        conn = sqlite3.connect(DB_NAME)
        cursor = conn.cursor()

        rows = cursor.execute("SELECT role, content FROM history WHERE session_id = ? ORDER BY id DESC LIMIT 10", (session_id,)).fetchall()



    except Exception as e:
        logger.error(f"数据库写入失败！session_id: {session_id}, 错误: {e}")
        if conn:
            conn.rollback()  # 事务回滚，撤销刚才一半的操作

    finally:
        if conn:
            conn.close()  # 不管死没死，绝对要把门关上
    return rows[::-1]


import uuid


def init_sessions():
    conn = sqlite3.connect(DB_NAME)
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS sessions (
                session_id TEXT PRIMARY KEY,
                owner_id   TEXT NOT NULL,
                title      TEXT NOT NULL DEFAULT '新对话',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_sessions_owner ON sessions(owner_id)")
        conn.commit()
    finally:
        conn.close()


def create_session(owner_id: str, title: str = "新对话") -> dict:
    session_id = uuid.uuid4().hex
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    clean_title = (title or "新对话").strip()[:50] or "新对话"
    conn = sqlite3.connect(DB_NAME)
    try:
        conn.execute(
            "INSERT INTO sessions(session_id, owner_id, title, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
            (session_id, owner_id, clean_title, now, now),
        )
        conn.commit()
        return {"session_id": session_id, "title": clean_title, "created_at": now, "updated_at": now}
    finally:
        conn.close()


def list_sessions(owner_id: str) -> list[dict]:
    conn = sqlite3.connect(DB_NAME)
    try:
        rows = conn.execute(
            "SELECT session_id, title, created_at, updated_at FROM sessions WHERE owner_id = ? ORDER BY updated_at DESC",
            (owner_id,),
        ).fetchall()
        return [
            {"session_id": r[0], "title": r[1], "created_at": r[2], "updated_at": r[3]}
            for r in rows
        ]
    finally:
        conn.close()


def get_session_owned(session_id: str, owner_id: str) -> dict | None:
    conn = sqlite3.connect(DB_NAME)
    try:
        row = conn.execute(
            "SELECT session_id, title, created_at, updated_at FROM sessions WHERE session_id = ? AND owner_id = ?",
            (session_id, owner_id),
        ).fetchone()
        if not row:
            return None
        return {"session_id": row[0], "title": row[1], "created_at": row[2], "updated_at": row[3]}
    finally:
        conn.close()


def rename_session(session_id: str, owner_id: str, title: str) -> bool:
    clean_title = (title or "").strip()[:50]
    if not clean_title:
        return False
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = sqlite3.connect(DB_NAME)
    try:
        cur = conn.execute(
            "UPDATE sessions SET title = ?, updated_at = ? WHERE session_id = ? AND owner_id = ?",
            (clean_title, now, session_id, owner_id),
        )
        conn.commit()
        return cur.rowcount == 1
    finally:
        conn.close()


def delete_session(session_id: str, owner_id: str) -> bool:
    conn = sqlite3.connect(DB_NAME)
    try:
        # 先确认归属权，再在同一事务里删消息和会话，绝不误删别人的 history
        cur = conn.execute(
            "DELETE FROM sessions WHERE session_id = ? AND owner_id = ?",
            (session_id, owner_id),
        )
        if cur.rowcount == 0:
            conn.rollback()
            return False
        conn.execute("DELETE FROM history WHERE session_id = ?", (session_id,))
        conn.commit()
        return True
    finally:
        conn.close()