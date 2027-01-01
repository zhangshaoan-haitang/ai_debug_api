"""从运行环境获取签名配置，签发七天有效的登录凭证，验签失败或过期时返回空值供接口拒绝请求。"""

import os, datetime, jwt
from dotenv import load_dotenv

load_dotenv()

SECRET = os.getenv("JWT_SECRET", "")
if not SECRET:
    raise RuntimeError("JWT_SECRET 未配置，拒绝启动")
ALGO = "HS256"

def create_token(user_id: str):
    payload = {
        "sub": user_id,
        "exp": datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=7),
    }
    return jwt.encode(payload, SECRET, algorithm=ALGO)

def verify_token(token: str):
    """验票：真票返回票里的内容（dict），假票/过期票一律返回 None。

    注意为什么原来返回 "过期" / "伪造" 是致命错：
    字符串在 Python 里是「真值」，if verify_token(...) 会把它们当成验票通过。
    验票函数失败时必须返回 None（假），不能返回有内容的文字。
    """
    if not token:
        return None
    try:
        return jwt.decode(token, SECRET, algorithms=[ALGO])
    except jwt.ExpiredSignatureError:
        return None
    except jwt.InvalidTokenError:
        return None
