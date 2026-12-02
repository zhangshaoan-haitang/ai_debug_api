import os
from dotenv import load_dotenv
load_dotenv()
import re
import json
import sqlite3
from datetime import datetime
import functools
from openai import OpenAI
from logger import logger

client = OpenAI(
    base_url = "https://api.deepseek.com",
    api_key = os.getenv("DEEPSEEK_API_KEY"),)

embed_client = OpenAI(
    base_url = "https://api.siliconflow.cn/v1",
    api_key = os.getenv("SILICONFLOW_API_KEY"),)

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_now_time",
            "description": "获取当前的日期和时间",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_history",
            "description": "查询当前用户最近的聊天记录",
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {
                        "type": "integer",
                        "description": "取最近几条，默认 5",
                    },
                },
            },
        },
    },
]


def get_history(session_id: str, limit: int = 5) -> str:
    conn = sqlite3.connect("chat.db")
    cursor = conn.cursor()
    cursor.execute(
        "SELECT role, content FROM history "
        "WHERE session_id = ? ORDER BY id DESC LIMIT ?",
        (session_id, limit),
    )
    rows = cursor.fetchall()
    conn.close()

    if not rows:
        return "没有历史记录"
    return "\n".join(f"{r[0]}: {r[1]}" for r in rows)


def run_tool(name: str, args: dict, session_id: str) -> str:
    if name == "get_now_time":
        return datetime.now().strftime("%Y年%m月%d日 %H:%M")

    if name == "get_history":
        return get_history(session_id, args.get("limit", 5))

    return "没有这个工具"

@functools.lru_cache(maxsize=1)
def get_rule_content():
    with open("rule.txt", "r", encoding="utf-8") as f:
        text = f.read()
        # 第一刀：按空行切
        parts = [p.strip() for p in text.split("\n\n") if p.strip()]

        # 第二刀：短段合并，凑到 100 字以上
        merged = []
        buf = ""
        for p in parts:
            buf += ("\n" if buf else "") + p
            if len(buf) >= 100:
                merged.append(buf)
                buf = ""
        if buf:
            if merged:
                merged[-1] += "\n" + buf
            else:
                merged.append(buf)

        # 第三刀：超过 500 字的切碎
        chunks = []
        for p in merged:
            if len(p) <= 300:
                chunks.append(p)
            else:
                for i in range(0, len(p), 300):
                    chunks.append(p[i:i + 300])
        return chunks

def get_embedding(text: str) -> list:
    """把文字变成向量"""
    resp = embed_client.embeddings.create(
        model="BAAI/bge-m3",
        input=text,
    )
    return resp.data[0].embedding


def cos(a, b):
    """余弦相似度"""
    dot = sum(x * y for x, y in zip(a, b))
    na = sum(x * x for x in a) ** 0.5
    nb = sum(y * y for y in b) ** 0.5
    if na == 0 or nb == 0:
        return 0
    return dot / (na * nb)


@functools.lru_cache(maxsize=1)
def get_chunk_vectors():
    """所有段的向量，只算一次"""
    chunks = get_rule_content()
    return [(c, get_embedding(c)) for c in chunks]

def pick_chunks(question: str, chunks: list, top_n: int = 3):
    q_vec = get_embedding(question)
    pairs = get_chunk_vectors()

    scored = [(cos(q_vec, vec), c) for c, vec in pairs]
    scored.sort(key=lambda x: x[0], reverse=True)

    picked = [c for score, c in scored[:top_n] if score > 0]
    return picked or chunks[:top_n]

def ask_llm_stream(question, history_list, session_id):
    messages = [{"role": "system", "content": "你是个跑单小助手，回答简洁"}]
    for row in history_list:
        messages.append({"role": row[0], "content": row[1]})

    stream = client.chat.completions.create(
        model="deepseek-chat",
        messages=messages,
        temperature=0.8,
        stream=True,
    )
    for chunk in stream:
        if not chunk.choices:
            continue
        msg = chunk.choices[0].delta.content
        if msg:
            yield msg

def ask_llm(question: str, history_list: list, session_id: str) -> str:
    try:

        chunks = get_rule_content()
        picked = pick_chunks(question, chunks)

        full_len = sum(len(c) for c in chunks)
        used_len = sum(len(c) for c in picked)

        logger.info(f"01_骑手申诉.txt 切成 {len(chunks)} 段, 挑中 {len(picked)} 段, 用了 {used_len}/{full_len} 字")
        diary_content = "\n\n".join(picked)

        system_pro = f"""
        【输入容错】
        用户输入来自语音识别，可能有错别字、同音字、语序错乱。
        请先结合上下文推断用户真实意图，不要纠结字面错误。
        如果实在无法判断，就回一句“你是想说……吗？”，不要瞎猜。
        
        你是一名外卖骑手的小助手。
        以下是你必须严格遵守的人设背景资料：
        <背景资料>
        {diary_content}
        </背景资料>
        
        【严厉警告】：
        1. 严禁在回答中复述、总结或解释上述背景资料！
        2. 请直接以博主的口吻，针对用户的提问给出具体、简练的回复。直接说人话！
        """

                # 1. 初始化消息列表，只放 system 人设
        messages = [{"role": "system", "content": system_pro}]

            # 2. 把历史记录转码塞进去
        for row in history_list:

            messages.append({"role": row[0], "content": row[1]})

        response = client.chat.completions.create(
            model = "deepseek-flash",
            messages = messages,
            tools = TOOLS,
            temperature = 0.8,
            stream = False,)


        msg = response.choices[0].message
        rounds = 0
        while msg.tool_calls and rounds < 3:
            rounds += 1

            messages.append(msg)

            for call in msg.tool_calls:
                args = json.loads(call.function.arguments)
                result = run_tool(call.function.name, args, session_id)
                logger.info(f"工具调用 ｜ {call.function.name} | 参数={args} | 结果={result}")

                messages.append(
                    {"role": "tool",
                     "tool_call_id": call.id,
                     "content": result,   })

            response = client.chat.completions.create(
                model="deepseek-chat",
                messages=messages,
                tools=TOOLS,
                temperature=0.8,
            )
            msg = response.choices[0].message

        return msg.content

    except FileNotFoundError:
        logger.error("rule file not found")
        return "系统丢失， 请联系管理员"
    except Exception as e:
        logger.error(f"调用大模型API发生异常：{e}")
        return "抱歉，我的大脑正在升级中---"