import sqlite3
from logger import logger

DB_NAME = "chat.db"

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