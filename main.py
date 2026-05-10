#!/usr/bin/env python3
"""每日热点速递 — DeepSeek 联网搜索 + Server酱推送到微信"""

import os
import sys
import requests
from datetime import datetime, timezone, timedelta

DEEPSEEK_API_KEY = os.environ.get("DEEPSEEK_API_KEY", "")
SERVER_CHAN_KEY = os.environ.get("SERVER_CHAN_KEY", "")

DEEPSEEK_BASE = "https://api.deepseek.com"
SERVER_CHAN_URL = "https://sctapi.ftqq.com/{key}.send"

CATEGORIES = ["AI", "科技", "金融"]

# ---------------------------------------------------------------------------
# 搜索
# ---------------------------------------------------------------------------
def search_hot_topics(category: str) -> str:
    """搜索指定领域过去 24 小时热门话题，返回 Markdown 片段"""

    yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")

    prompt = (
        f"请联网搜索过去 24 小时内（{yesterday} 至今）{category}领域全球最热门的 3-5 个话题。\n\n"
        "对每个话题严格按以下格式输出：\n"
        "### 1. [标题]\n"
        "- **摘要**：[2-3句话的简洁摘要]\n"
        "- **重要性**：[1句话解释为什么这件事重要]\n\n"
        "确保引用真实新闻事件，优先选择影响力大的话题。"
    )

    resp = requests.post(
        f"{DEEPSEEK_BASE}/chat/completions",
        headers={
            "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
            "Content-Type": "application/json",
        },
        json={
            "model": "deepseek-chat",
            "messages": [
                {
                    "role": "system",
                    "content": "你是一个专业的新闻编辑，擅长搜索最新热点并撰写简洁准确的摘要。请务必联网搜索真实新闻。",
                },
                {"role": "user", "content": prompt},
            ],
            "enable_search": True,
            "temperature": 0.3,
            "max_tokens": 4096,
        },
        timeout=120,
    )
    resp.raise_for_status()
    return resp.json()["choices"][0]["message"]["content"]


# ---------------------------------------------------------------------------
# 推送
# ---------------------------------------------------------------------------
def push_wechat(title: str, content: str) -> dict:
    """通过 Server酱 推送到微信，返回 API 响应"""
    resp = requests.post(
        SERVER_CHAN_URL.format(key=SERVER_CHAN_KEY),
        data={"title": title, "desp": content},
        timeout=30,
    )
    resp.raise_for_status()
    return resp.json()


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def main() -> None:
    if not DEEPSEEK_API_KEY:
        print("❌ 未设置 DEEPSEEK_API_KEY 环境变量", file=sys.stderr)
        sys.exit(1)
    if not SERVER_CHAN_KEY:
        print("❌ 未设置 SERVER_CHAN_KEY 环境变量", file=sys.stderr)
        sys.exit(1)

    tz = timezone(timedelta(hours=8))
    today = datetime.now(tz).strftime("%Y年%m月%d日")

    sections: list[str] = []

    for cat in CATEGORIES:
        print(f"🔍 正在搜索 {cat} 领域热点 …")
        try:
            text = search_hot_topics(cat)
            sections.append(f"## {cat}\n\n{text}")
            print(f"   ✅ {cat} 完成")
        except Exception as exc:
            sections.append(f"## {cat}\n\n> ⚠️ 获取失败：{exc}")
            print(f"   ❌ {cat} 失败：{exc}")

    body = "\n\n---\n\n".join(sections)
    title = f"每日热点速递 | {today}"

    print("📤 正在推送到微信 …")
    push_wechat(title, body)
    print("🎉 推送成功！")


if __name__ == "__main__":
    main()
