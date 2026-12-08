import time, threading, requests

URL = "http://127.0.0.1:8000/ask_ai_stream"
HEAD = {"Content-Type": "application/json", "Authorization": "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiJ3ZWItdXNlciIsImV4cCI6MTc5Njk5NTA0M30.Pixvzl6XZjxpRRPVbHs66sw83hZaftwYtAvkxuKkBww"}

def one(i):
    with requests.post(URL, json={"session_id": f"c{i}", "question": "1+1=?"},
                       headers=HEAD, stream=True) as r:
        for _ in r.iter_content(256):
            pass

N = 100
t0 = time.time()
ts = [threading.Thread(target=one, args=(i,)) for i in range(N)]
[t.start() for t in ts]; [t.join() for t in ts]
print(f"{N} 并发总耗时 {time.time()-t0:.1f}s")