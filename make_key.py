import secrets
import sqlite3
import sys

from database import DB_NAME, init_access_keys

# 用法：
#   python make_key.py                 → 随机 key，备注"未命名"
#   python make_key.py 老同学           → 随机 key，备注"老同学"
#   python make_key.py --key demo2026 老同学 → 自己指定 key（方便记）
args = sys.argv[1:]
custom_key = ""
if "--key" in args:
    i = args.index("--key")
    if i + 1 >= len(args):
        print("错误：--key 后面要跟一个 key，比如 --key demo2026")
        sys.exit(1)
    custom_key = args[i + 1]
    del args[i:i + 2]

label = args[0] if args else "未命名"
key = custom_key or secrets.token_urlsafe(16)

init_access_keys()  # 表不存在就先建，避免 "no such table: access_keys"

conn = sqlite3.connect(DB_NAME)  # 注意：DB_NAME 是变量，不能加引号，否则会生成一个叫 DB_NAME 的空文件
try:
    conn.execute(
        "INSERT INTO access_keys(key, label, created_at) VALUES (?, ?, datetime('now', 'localtime'))",
        (key, label),
    )
    conn.commit()
except sqlite3.IntegrityError:
    # 主键冲突：这个 key 已经存在了
    print(f"这个 key 已存在，换一个：{key}")
    sys.exit(1)
finally:
    conn.close()

print(f"链接：http://49.233.189.140:8000/?pw={key}")
print(f"备注：{label}")
