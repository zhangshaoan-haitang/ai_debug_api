"""创建两个隔离用户，验证未登录和跨用户会话的读写改删都会被服务端拒绝。"""

from fastapi.testclient import TestClient

import auth
import database
import main


def _setup_temp_db(tmp_path, monkeypatch):
    db_file = str(tmp_path / "test_sessions.db")
    monkeypatch.setattr(database, "DB_NAME", db_file)
    database.init_db()
    database.init_sessions()
    return TestClient(main.app)


def test_save_turn_refreshes_only_owned_session(tmp_path, monkeypatch):
    _setup_temp_db(tmp_path, monkeypatch)
    sid = database.create_session("owner")["session_id"]
    old = "2000-01-01 00:00:00"
    with database.sqlite3.connect(database.DB_NAME) as conn:
        conn.execute("UPDATE sessions SET updated_at=? WHERE session_id=?", (old, sid))
    assert not database.save_turn(sid, "other", "问题", "回答")
    assert database.get_session_owned(sid, "owner")["updated_at"] == old
    assert database.save_turn(sid, "owner", "问题", "回答")
    assert database.get_session_owned(sid, "owner")["updated_at"] > old
    assert database.get_all_messages(sid) == [("user", "问题"), ("assistant", "回答")]


def test_unauthenticated_blocked(tmp_path, monkeypatch):
    client = _setup_temp_db(tmp_path, monkeypatch)
    assert client.get("/sessions").status_code == 401
    assert client.post("/sessions", json={"title": "x"}).status_code == 401


def test_idor_cross_user_blocked(tmp_path, monkeypatch):
    client = _setup_temp_db(tmp_path, monkeypatch)
    headers_a = {"Authorization": f"Bearer {auth.create_token('user_a')}"}
    headers_b = {"Authorization": f"Bearer {auth.create_token('user_b')}"}

    # B 建会话并写入一条消息
    r = client.post("/sessions", json={"title": "B的私密对话"}, headers=headers_b)
    assert r.status_code == 201
    sid_b = r.json()["session_id"]
    assert not database.save_turn(sid_b, "user_a", "越权", "拒绝")
    assert database.save_turn(sid_b, "user_b", "这是B的秘密", "回复")

    # A 列表里不能出现 B 的会话
    list_a = client.get("/sessions", headers=headers_a).json()["sessions"]
    assert all(s["session_id"] != sid_b for s in list_a)

    # A 越权读/改/删 B 一律 404（不泄露会话是否存在）
    assert client.get(f"/sessions/{sid_b}/messages", headers=headers_a).status_code == 404
    assert client.patch(f"/sessions/{sid_b}", json={"title": "偷改"}, headers=headers_a).status_code == 404
    assert client.delete(f"/sessions/{sid_b}", headers=headers_a).status_code == 404

    # B 自己读/改/删全部正常
    msgs_b = client.get(f"/sessions/{sid_b}/messages", headers=headers_b)
    assert msgs_b.status_code == 200
    assert msgs_b.json()["messages"][0]["content"] == "这是B的秘密"
    assert client.patch(f"/sessions/{sid_b}", json={"title": "已改名"}, headers=headers_b).status_code == 200
    assert client.delete(f"/sessions/{sid_b}", headers=headers_b).status_code == 200
    assert client.get(f"/sessions/{sid_b}/messages", headers=headers_b).status_code == 404
