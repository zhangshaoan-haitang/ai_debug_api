# 跑单小助手 · Rider Assistant

面向外卖骑手的规则问答助手（申诉 / 罚款 / 保险 / 路线 / 超时）。

线上体验：http://49.233.189.140:8000/

## 解决什么问题

骑手遇到罚单或需申诉时，规则散落在平台公告和地方政策里，找不到、看不懂。
本项目把政策条文做成可检索的知识库，用「检索 + 大模型」给出可直接执行的处理步骤。

## 技术栈

FastAPI · DeepSeek API · RAG（切片 + 向量检索 + 余弦相似度）· Function Calling · SQLite · Docker · 腾讯云轻量 · JWT 登录

## 关键实现

- **RAG 检索**：按空行切片，短段合并、长段切碎（100–500 字）；
  问题向量与文档向量计算余弦相似度，取 top-N 拼进 system prompt。
  实测把提示词 token 降低约 86%。
- **Function Calling**：工具声明 / 分发 / tool_call_id 配对；
  while 循环限制最大轮数防死循环；业务参数（session_id）由后端注入，不让模型传。
- **鉴权与限流**：JWT 登录（/login 签发）+ Bearer token 校验（401）；
  手写滑动窗口限流（10 次/分钟，429）。
- **健壮性**：全局异常拦截、统一日志、多轮上下文 LIMIT 10 截断。
- **部署**：Dockerfile 构建镜像；`--env-file` 注入密钥；
  `-v` 挂载规则文件（改规则不用重新构建）；`--restart=always` 保证重启自愈。

## 目录结构

| 文件 | 作用 |
|---|---|
| `main.py` | 路由、JWT 登录、限流、全局异常拦截 |
| `services.py` | 拼 system prompt、调模型、RAG、Function Calling |
| `schemas.py` | Pydantic 请求模型 |
| `database.py` | SQLite 持久化，按 session_id 隔离 |
| `logger.py` | 全项目日志 |
| `rule.txt` | 人设与规则（挂载，可热更新） |
| `index.html` | 前端单页 |
| `Dockerfile` | 镜像构建 |

## 本地运行

pip install -r requirements.txt

新建 .env，写入 DEEPSEEK_API_KEY / API_TOKEN / APP_PASSWORD（不要提交）

uvicorn main:app --reload

打开 http://127.0.0.1:8000