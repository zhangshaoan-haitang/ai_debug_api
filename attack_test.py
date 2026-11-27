import requests
import concurrent.futures
import time

# 你的接口地址（确保你的 Uvicorn 服务正在运行）
URL = "http://127.0.0.1:8000/ask_ai"


def send_request(i):
    """发送单次请求的函数"""
    # 为了搞死数据库，我们给每个人分配不同的 session_id，强制并发写入
    payload = {
        "session_id": f"attacker_{i}",
        "question": f"我是黑客{i}号，我正在并发攻击你的数据库！"
    }

    try:
        # 发送 POST 请求
        response = requests.post(URL, json=payload, timeout=10)
        if response.status_code == 200:
            return f"请求 {i} 成功 (200)"
        else:
            # 如果后端崩溃被 FastAPI 拦截，通常会返回 500
            return f"请求 {i} 失败 (状态码: {response.status_code}) - {response.text[:50]}"
    except Exception as e:
        # 如果服务器直接卡死断连
        return f"请求 {i} 发生网络异常: {str(e)}"


def start_attack():
    print(f"🚀 开始向 {URL} 发起 50 并发攻击...")
    start_time = time.time()

    # 使用线程池并发发送 50 个请求
    with concurrent.futures.ThreadPoolExecutor(max_workers=50) as executor:
        # 把 50 个任务丢进池子
        futures = [executor.submit(send_request, i) for i in range(50)]

        # 收集结果
        for future in concurrent.futures.as_completed(futures):
            print(future.result())

    end_time = time.time()
    print(f"🏁 攻击结束！总耗时: {end_time - start_time:.2f} 秒")


if __name__ == "__main__":
    start_attack()