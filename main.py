#!/usr/bin/env python3
"""每日热点速递 — 从RSS抓取真实新闻 + DeepSeek总结 + Server酱推送到微信"""

import os
import re
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime

import requests

DEEPSEEK_API_KEY = os.environ.get("DEEPSEEK_API_KEY", "")
SERVER_CHAN_KEY = os.environ.get("SERVER_CHAN_KEY", "")

DEEPSEEK_BASE = "https://api.deepseek.com"
SERVER_CHAN_URL = "https://sctapi.ftqq.com/{key}.send"

CATEGORIES = ["AI", "科技", "金融"]

# 每个分类对应的 RSS 源（可按需增删）
RSS_FEEDS: dict[str, list[str]] = {
    "AI": [
        "https://www.technologyreview.com/topic/artificial-intelligence/feed/",
        "https://www.theverge.com/rss/ai-artificial-intelligence/index.xml",
    ],
    "科技": [
        "https://feeds.bbci.co.uk/news/technology/rss.xml",
        "https://rss.nytimes.com/services/xml/rss/nyt/Technology.xml",
    ],
    "金融": [
        "https://feeds.bbci.co.uk/news/business/rss.xml",
        "https://rss.nytimes.com/services/xml/rss/nyt/Business.xml",
    ],
}

# ---------------------------------------------------------------------------
# HTML / XML 工具
# ---------------------------------------------------------------------------
_HTML_TAG = re.compile(r"<[^>]*>")


def strip_html(text: str) -> str:
    """去掉 HTML 标签，合并空白"""
    text = _HTML_TAG.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


# ---------------------------------------------------------------------------
# RSS 抓取
# ---------------------------------------------------------------------------
def fetch_rss_items(url: str, cutoff: datetime) -> list[dict]:
    """抓取单个 RSS 源，返回 cutoff 之后发布的条目"""
    items: list[dict] = []
    try:
        resp = requests.get(url, timeout=30, headers={"User-Agent": "daily-news-bot/1.0"})
        resp.raise_for_status()
        root = ET.fromstring(resp.content)

        for item_elem in root.iter("item"):
            title = item_elem.findtext("title", "").strip()
            link = item_elem.findtext("link", "").strip()
            desc = item_elem.findtext("description", "")
            pub_str = item_elem.findtext("pubDate", "")

            if not title:
                continue

            # 时间过滤
            if pub_str:
                try:
                    pub_date = parsedate_to_datetime(pub_str)
                    if pub_date < cutoff:
                        continue
                except (ValueError, TypeError):
                    pass  # 无法解析的日期保留

            items.append({
                "title": title,
                "link": link,
                "description": strip_html(desc)[:300],
            })
    except Exception as exc:
        print(f"   ⚠️ RSS 源获取失败 {url}: {exc}")

    return items


def fetch_all_news(category: str) -> list[dict]:
    """拉取某个分类下所有 RSS 源的新闻，去重后返回"""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=48)
    seen: set[str] = set()
    all_items: list[dict] = []

    for url in RSS_FEEDS.get(category, []):
        print(f"   📡 拉取 {url}")
        for item in fetch_rss_items(url, cutoff):
            key = item["title"].lower()
            if key not in seen:
                seen.add(key)
                all_items.append(item)

    print(f"   📰 共获取 {len(all_items)} 条真实新闻")
    return all_items


# ---------------------------------------------------------------------------
# DeepSeek 总结
# ---------------------------------------------------------------------------
def summarize_news(category: str, items: list[dict]) -> str:
    """将真实新闻列表交给 DeepSeek 总结为 3-5 条热点"""
    if not items:
        return f"> ⚠️ 未能获取 {category} 领域新闻，请检查 RSS 源"

    # 构建给 DeepSeek 的上下文（最多 40 条，避免 token 超限）
    news_lines: list[str] = []
    for i, item in enumerate(items[:40], 1):
        news_lines.append(f"{i}. [{item['title']}]({item['link']})\n   {item['description']}")
    news_text = "\n\n".join(news_lines)

    yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")

    prompt = (
        f"以下是过去 48 小时内（{yesterday} 至今）{category}领域的真实新闻列表。"
        f"请从中挑选 3-5 条最重要或最有影响力的新闻，严格按以下格式输出：\n\n"
        f"### 1. [中文标题]\n"
        f"- **摘要**：[基于下方新闻原文撰写的 2-3 句简洁中文摘要，不要编造]\n"
        f"- **重要性**：[1 句中文解释为什么这件事重要]\n\n"
        f"要求：标题和摘要必须基于下面提供的真实新闻，不得凭空编造。"
        f"如果下方新闻不足以选出 3-5 条，只输出能确认的真实新闻。\n\n"
        f"真实新闻列表：\n\n{news_text}"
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
                    "content": "你是一个严谨的新闻编辑。你只基于用户提供的真实新闻源进行总结，绝不编造任何内容。输出使用中文。",
                },
                {"role": "user", "content": prompt},
            ],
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
    """通过 Server酱 推送到微信"""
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
        print(f"🔍 正在获取 {cat} 领域热点 …")
        try:
            items = fetch_all_news(cat)
            text = summarize_news(cat, items)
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
