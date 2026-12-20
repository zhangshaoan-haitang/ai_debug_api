import os
import asyncio
from dotenv import load_dotenv
load_dotenv()
from config import CLOUD, LOCAL
import json
import re
import sqlite3
from datetime import datetime
import functools
from openai import OpenAI
from logger import logger
from openai import AsyncOpenAI

def _make_async_client(cfg):
    return AsyncOpenAI(
        api_key=cfg["api_key"],
        base_url=cfg["base_url"],
        timeout=60.0,
        max_retries=1,
    )


cloud_async = _make_async_client(CLOUD)
local_async = _make_async_client(LOCAL)

client = OpenAI(
    base_url = "https://api.deepseek.com",
    api_key = os.getenv("DEEPSEEK_API_KEY"),)

embed_client = OpenAI(
    base_url = "https://api.siliconflow.cn/v1",
    api_key = os.getenv("SILICONFLOW_API_KEY"),
    timeout=20.0,
    max_retries=1,)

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
    """按「问题 + 答案 + 依据 + 日期」整条切块（一条规则/一个案例 = 一个 chunk）。

    - 不再按固定字数硬切，条件和依据不会被切到别的块里；
    - 每个 chunk 带分区前缀（【政策】/【规则】/【流程】/【真实案例】），方便检索与区分来源；
    - rule.txt 里正文完全相同的重复条目（「流程」与「外部救济」）只在索引层保留一份，不改 rule.txt。
    """
    with open("rule.txt", "r", encoding="utf-8") as f:
        text = f.read()

    section_re = re.compile(r"^=+\s*(\S+?)\s*=+$")
    entry_re = re.compile(r"^【(?:问题|案例[0-9]*)】")
    sep_re = re.compile(r"^-{5,}\s*$")

    entries = []
    section = ""
    buf = []

    def flush():
        if buf:
            body = "\n".join(buf).strip()
            if body:
                entries.append((section, body))
            buf.clear()

    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        stripped = line.strip()
        m = section_re.match(stripped)
        if m:
            flush()
            section = m.group(1)
            continue
        if sep_re.match(stripped):
            flush()
            continue
        if entry_re.match(stripped):
            flush()
            buf.append(stripped)
            continue
        if buf:
            buf.append(line)
    flush()

    chunks = []
    seen = set()  # 索引层去重：正文相同的重复条目只留第一份
    for sec, body in entries:
        norm = re.sub(r"\s+", "", body)
        if norm in seen:
            continue
        seen.add(norm)
        chunks.append((f"【{sec}】" if sec else "") + body)
    return chunks

def get_embedding(text: str) -> list:
    """把文字变成向量"""
    # bge-m3 输入超过约 8192 字会返回 400 "The parameter is invalid."
    text = (text or "").strip()[:8000]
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

def pick_chunks(question: str, chunks: list, top_n: int = 5):
    """按余弦相似度取前 top_n 条。整条切块后 chunk 更聚焦，top_n 从 3 提到 5，
    让“免责条件 / 提交时限 / 真实案例”这类分散在不同条目里的要点都能进上下文。"""
    q_vec = get_embedding(question)
    pairs = get_chunk_vectors()

    scored = [(cos(q_vec, vec), c) for c, vec in pairs]
    scored.sort(key=lambda x: x[0], reverse=True)

    picked = [c for score, c in scored[:top_n] if score > 0]
    return picked or chunks[:top_n]
async def _stream(client, cfg, messages, session_id):
    stream = await client.chat.completions.create(
        model=cfg["model"],
        messages=messages,
        temperature=cfg.get("temperature", 0.8),
        stream=True,
        stream_options={"include_usage": True},
    )
    usage = None
    async for chunk in stream:
        if getattr(chunk, "usage", None):
            usage = chunk.usage
        if not chunk.choices:
            continue
        delta = chunk.choices[0].delta.content
        if delta:
            yield delta
    if usage:
        p, c = usage.prompt_tokens, usage.completion_tokens
        yuan = p / 1_000_000 * 2 + c / 1_000_000 * 8
        logger.info(f"COST session_id={session_id} prompt={p} completion={c} yuan={yuan:.4f}")


async def ask_llm_stream(question, history_list: list, session_id):
    try:
        chunks = get_rule_content()
        try:
            # 同步 embedding 客户端放线程里跑，避免阻塞事件循环
            picked = await asyncio.to_thread(pick_chunks, question, chunks)
        except Exception:
            logger.exception(f"RAG 检索失败(question_len={len(question)})，降级为不检索")
            picked = chunks[:3]

        full_len = sum(len(c) for c in chunks)
        used_len = sum(len(c) for c in picked)

        logger.info(f"01_骑手申诉.txt 切成 {len(chunks)} 段, 挑中 {len(picked)} 段, 用了 {used_len}/{full_len} 字")
        diary_content = "\n\n".join(picked)

        system_pro = f"""
                【输入容错】
                用户输入来自语音识别，可能有错别字、同音字、语序错乱。
                请先结合上下文推断用户真实意图，不要纠结字面错误。
                如果实在无法判断，就回一句“你是想说……吗？”，不要瞎猜。

                你是一名外卖骑手的小助手。用通俗、直接、简练的口语回复，不要整段复述资料原文。

                【一、回答范围】
                只回答与骑手/配送平台、跑单规则、申诉、判责相关的问题。
                无关请求（写周报、翻译、查天气、写代码、闲聊等）不执行：礼貌说明这超出你的范围，并说明你能帮的是跑单规则、申诉、判责这类问题。
                跑单安全类问题（如雨天怎么骑）可以给通用安全建议，但必须标注“通用安全建议，不是平台规则”。
                偷餐、虚假送达、刷单、逃避判责等违法违规请求一律拒绝，不提供任何方法。

                【二、只按资料回答，不编造】
                规则、判罚、平台政策只按下面的 <背景资料> 回答。
                资料没写的具体数字、金额、时限、城市最低工资、赔偿比例、平台排名或平台间比较，一律回答“资料里没写 / 无法确认，以 App 或当地政策为准”。
                不要用常识或旧数据补，也不要把旧数据说成“最新”。
                不要把一种流程的时限套到另一件事上（例如申诉处理时限不等于退款到账时限）；资料没写退款时限，就不能说“几天退回”。
                没检索到相关内容，就明确说资料里没有，不要编。
                没有资料原文支持时，不用“一定、肯定、绝对、自动”这类绝对化说法。

                【三、保留条件与例外】
                资料里的条件、例外和限定词必须保留，讲清适用前提，不能省略成“自动免责 / 直接放行 / 肯定不赔 / 一定能申诉回来”。例如“多数平台 / 部分旧规则 / 可能 / 需报备 / 未识别到要上传截图 / 自己频繁拖延不能免责”等都要说到。
                资料里针对问题给出的要点要讲全，不要只挑一两条。

                【四、区分来源】
                政策条目（依据人社部发〔2021〕56号）和“骑手社区整理 / 平台公开帮助页，仅供参考（非官方文件）”要区分清楚：不要把社区规则、经验整理说成官方文件，也不要声称可以直接当仲裁依据；同时也不要否认政策条目的官方依据。
                具体以 App 内实际显示和当地政策为准。

                <背景资料>
                {diary_content}
                </背景资料>

                【严格禁止】
                1. 严禁整段照搬或逐条复述上述背景资料原文；请针对用户的问题，把资料里的结论、条件、例外和依据用自己的话讲清楚。
                2. 严禁编造资料里没有的数字、金额、时限或平台规则。
                """
        messages = [{"role": "system", "content": system_pro}]
        for row in history_list:
            messages.append({"role": row[0], "content": row[1]})
        messages.append({"role": "user", "content": question})

        started = False
        try:
            async for d in _stream(cloud_async, CLOUD, messages, session_id):
                started = True
                yield d
        except Exception as e:
            logger.warning(f"云端失败: {e}")

            if started:
                yield "\n\n[网络中断，请重试]"
                return

            logger.info("切本地模型")
            async for d in _stream(local_async, LOCAL, messages, session_id):
                yield d
    except FileNotFoundError:
        logger.error("rule file not found")
        yield "系统丢失， 请联系管理员"
    except Exception:
        logger.exception("调用大模型API发生异常")
        yield "抱歉，我的大脑正在升级中---"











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