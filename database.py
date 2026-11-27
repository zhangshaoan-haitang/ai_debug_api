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