#!/usr/bin/env python3
"""每日热点速递 — 从RSS抓取真实新闻 + DeepSeek总结 + Server酱推送到微信

防重复：只看最近 26 小时；记住最近 7 天推过的新闻（history.json）；三个栏目之间同一事件只出现一次。
防来源集中：每个栏目多家媒体轮流取材，同一来源最多 2 条，末尾列出来源分布。
学英语：最后从当天选中的英文新闻原文里挑几个词，附音标、释义和原句；30 天内学过的词不再出现（vocab.json）。
用法：
  python main.py             # 正常运行：总结、推送、更新 history.json
  python main.py --dry-run   # 总结但不推送、不写历史，打印结果
  python main.py --no-llm    # 只抓取和去重，打印每个栏目会交给模型的候选（不需要任何 Key）
"""

import argparse
import json
import os
import re
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path

import requests

DEEPSEEK_API_KEY = os.environ.get("DEEPSEEK_API_KEY", "")
SERVER_CHAN_KEY = os.environ.get("SERVER_CHAN_KEY", "")

DEEPSEEK_BASE = "https://api.deepseek.com"
DEEPSEEK_MODEL = "deepseek-flash"
SERVER_CHAN_URL = "https://sctapi.ftqq.com/{key}.send"

HISTORY_PATH = Path(__file__).with_name("history.json")
HISTORY_DAYS = 7
VOCAB_PATH = Path(__file__).with_name("vocab.json")
VOCAB_DAYS = 30            # 这么多天内学过的词不再重复
VOCAB_COUNT = "6-8"
WINDOW_HOURS = 26          # 每天跑一次，留 2 小时余量
PER_SOURCE_INPUT = 12      # 每个来源最多给模型看多少条
MAX_INPUT = 40             # 每个栏目最多给模型看多少条

# 政策排在金融前面：中选、监管这类事件先归到政策栏目，金融栏目再避开
CATEGORIES = ["AI", "科技", "政策", "金融"]

# 每个栏目对应的 RSS 源：(显示名, 地址)。同一家媒体不要跨栏目重复用，避免同一篇稿子出现在两个栏目
RSS_FEEDS: dict[str, list[tuple[str, str]]] = {
    "AI": [
        ("TechCrunch AI", "https://techcrunch.com/category/artificial-intelligence/feed/"),
        ("The Verge AI", "https://www.theverge.com/rss/ai-artificial-intelligence/index.xml"),
        ("MIT 科技评论", "https://www.technologyreview.com/topic/artificial-intelligence/feed"),
        ("量子位", "https://www.qbitai.com/feed"),
    ],
    "科技": [
        ("The Verge", "https://www.theverge.com/rss/index.xml"),
        ("Ars Technica", "https://feeds.arstechnica.com/arstechnica/index"),
        ("BBC 科技", "https://feeds.bbci.co.uk/news/technology/rss.xml"),
        ("IT之家", "https://www.ithome.com/rss/"),
    ],
    "政策": [
        ("中国新闻网", "https://www.chinanews.com.cn/rss/china.xml"),
        ("南华早报 中国", "https://www.scmp.com/rss/4/feed"),
        ("NPR 政治", "https://feeds.npr.org/1014/rss.xml"),
        ("Politico", "https://rss.politico.com/politics-news.xml"),
    ],
    "金融": [
        ("CNBC", "https://www.cnbc.com/id/100003114/device/rss/rss.html"),
        ("MarketWatch", "https://feeds.marketwatch.com/marketwatch/topstories/"),
        ("华尔街见闻", "https://dedicated.wallstreetcn.com/rss.xml"),
        ("FT中文网", "https://www.ftchinese.com/rss/feed"),
        ("BBC 商业", "https://feeds.bbci.co.uk/news/business/rss.xml"),
    ],
}

CATEGORY_HINT = {
    "AI": "只选和人工智能直接相关的新闻（模型、AI 公司、AI 应用与监管），自动驾驶、普通科技公司收购等不算",
    "科技": "选科技产品、互联网公司、芯片、网络安全等，AI 相关的已经在 AI 栏目，这里不要再选",
    "政策": ("只选中国和美国政府、国会、央行、监管部门新出台、正在审议或即将生效的政策和重大政治决定"
             "（经济、科技、贸易、产业、监管、外交），以及中美之间的政策互动；尽量中美各有；"
             "普通社会新闻、地方活动、人物花边不选；「重要性」里说清楚对普通人或市场有什么影响"),
    "金融": "优先选对美股、A股、港股、利率、汇率、宏观经济有影响的新闻",
}

# ---------------------------------------------------------------------------
# HTML / XML 工具
# ---------------------------------------------------------------------------
_HTML_TAG = re.compile(r"<[^>]*>")
_ATOM = "{http://www.w3.org/2005/Atom}"


def strip_html(text: str) -> str:
    """去掉 HTML 标签，合并空白"""
    text = _HTML_TAG.sub(" ", text or "")
    text = re.sub(r"\s+", " ", text).strip()
    return text


def parse_date(text: str) -> datetime | None:
    text = (text or "").strip()
    try:
        return parsedate_to_datetime(text)
    except (ValueError, TypeError):
        pass
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def tokens(title: str) -> set[str]:
    """标题指纹：英文按单词，中文按相邻两个字"""
    t = title.lower()
    words = {w for w in re.findall(r"[a-z0-9]+", t) if len(w) > 2}
    for run in re.findall(r"[一-鿿]+", t):
        words |= {run[i:i + 2] for i in range(len(run) - 1)}
    return words


# 促销/导购稿（多见于 IT之家）："3299 → 728 元""国补新低"之类，不算新闻
_PROMO = re.compile(r"→|国补|到手价|直降|新低|限时|优惠券|领券|秒杀|史低")


def is_promo(title: str) -> bool:
    return bool(_PROMO.search(title))


def similar(a: str, b: str) -> bool:
    ta, tb = tokens(a), tokens(b)
    if not ta or not tb:
        return False
    return len(ta & tb) / min(len(ta), len(tb)) >= 0.6


# ---------------------------------------------------------------------------
# 推送历史
# ---------------------------------------------------------------------------
def load_history() -> list[dict]:
    try:
        items = json.loads(HISTORY_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    cutoff = (datetime.now(timezone.utc) - timedelta(days=HISTORY_DAYS)).date().isoformat()
    return [h for h in items if h.get("date", "") >= cutoff]


def save_history(history: list[dict]) -> None:
    HISTORY_PATH.write_text(json.dumps(history, ensure_ascii=False, indent=1), encoding="utf-8")


def load_vocab() -> list[dict]:
    try:
        items = json.loads(VOCAB_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    cutoff = (datetime.now(timezone.utc) - timedelta(days=VOCAB_DAYS)).date().isoformat()
    return [v for v in items if v.get("date", "") >= cutoff]


def save_vocab(vocab: list[dict]) -> None:
    VOCAB_PATH.write_text(json.dumps(vocab, ensure_ascii=False, indent=1), encoding="utf-8")


# ---------------------------------------------------------------------------
# RSS 抓取
# ---------------------------------------------------------------------------
def fetch_rss_items(source: str, url: str, cutoff: datetime) -> list[dict]:
    """抓取单个 RSS/Atom 源，返回 cutoff 之后发布的条目"""
    items: list[dict] = []
    try:
        resp = requests.get(url, timeout=30, headers={"User-Agent": "Mozilla/5.0 (daily-news-bot/1.0)"})
        resp.raise_for_status()
        root = ET.fromstring(resp.content)

        entries = [(e.findtext("title", ""), e.findtext("link", ""), e.findtext("description", ""),
                    e.findtext("pubDate") or e.findtext("{http://purl.org/dc/elements/1.1/}date"))
                   for e in root.iter("item")]
        for e in root.iter(_ATOM + "entry"):
            link = e.find(_ATOM + "link")
            entries.append((e.findtext(_ATOM + "title", ""), link.get("href", "") if link is not None else "",
                            e.findtext(_ATOM + "summary") or e.findtext(_ATOM + "content") or "",
                            e.findtext(_ATOM + "published") or e.findtext(_ATOM + "updated")))

        for title, link, desc, pub in entries:
            title = strip_html(title)
            if not title:
                continue
            pub_date = parse_date(pub)
            # 没有日期的条目无法判断新旧，宁可不要，免得旧闻混进来
            if not pub_date or pub_date < cutoff:
                continue
            items.append({"title": title, "link": (link or "").strip(), "source": source,
                          "description": strip_html(desc)[:300]})
    except Exception as exc:
        print(f"   ⚠️ RSS 源获取失败 {source} {url}: {exc}")

    return items


def fetch_all_news(category: str, history: list[dict]) -> list[dict]:
    """拉取某个栏目所有源，去掉推过的和重复的，再按来源轮流排好"""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=WINDOW_HOURS)
    pushed_links = {h["link"] for h in history}
    pushed_titles = [h["title"] for h in history]

    per_source: list[list[dict]] = []
    kept: list[dict] = []
    skipped_history = skipped_dup = 0
    for source, url in RSS_FEEDS.get(category, []):
        print(f"   📡 拉取 {source}")
        bucket = []
        for item in fetch_rss_items(source, url, cutoff):
            if is_promo(item["title"]):
                continue
            if item["link"] in pushed_links or any(similar(item["title"], t) for t in pushed_titles):
                skipped_history += 1
                continue
            if any(similar(item["title"], k["title"]) for k in kept):
                skipped_dup += 1
                continue
            kept.append(item)
            bucket.append(item)
        per_source.append(bucket[:PER_SOURCE_INPUT])

    # 轮流取：第 1 个源第 1 条、第 2 个源第 1 条……避免排在前面的源占满名额
    mixed: list[dict] = []
    for i in range(PER_SOURCE_INPUT):
        mixed += [b[i] for b in per_source if i < len(b)]
    mixed = mixed[:MAX_INPUT]
    counts = Counter(x["source"] for x in mixed)
    print(f"   📰 候选 {len(mixed)} 条（跳过推过的 {skipped_history}、重复的 {skipped_dup}）：{dict(counts)}")
    return mixed


# ---------------------------------------------------------------------------
# DeepSeek 总结
# ---------------------------------------------------------------------------
def deepseek_chat(system: str, prompt: str, json_mode: bool = False) -> str:
    # 旧模型名 deepseek-chat 已于 2026-07-24 下线；新模型默认带思考，这里关掉，保持原来的直接输出
    payload = {
        "model": DEEPSEEK_MODEL,
        "thinking": {"type": "disabled"},
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        "temperature": 0.3,
        "max_tokens": 4096,
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    resp = requests.post(
        f"{DEEPSEEK_BASE}/chat/completions",
        headers={"Authorization": f"Bearer {DEEPSEEK_API_KEY}", "Content-Type": "application/json"},
        json=payload,
        timeout=120,
    )
    resp.raise_for_status()
    return (resp.json()["choices"][0]["message"].get("content") or "").strip()


def summarize_news(category: str, items: list[dict], chosen_elsewhere: list[str]) -> str:
    """将真实新闻列表交给 DeepSeek 总结为 3-5 条热点"""
    if not items:
        return f"> ⚠️ 未能获取 {category} 领域新闻，请检查 RSS 源"

    news_lines: list[str] = []
    for i, item in enumerate(items, 1):
        news_lines.append(f"{i}. 【{item['source']}】[{item['title']}]({item['link']})\n   {item['description']}")
    news_text = "\n\n".join(news_lines)
    avoid = "\n".join(f"- {t}" for t in chosen_elsewhere) or "（无）"

    prompt = (
        f"以下是过去 {WINDOW_HOURS} 小时内{category}领域的真实新闻列表，每条开头【】里是来源媒体。"
        f"请从中挑选 3-5 条最重要或最有影响力的新闻，严格按以下格式输出：\n\n"
        f"### 1. [中文标题]\n"
        f"- **摘要**：[基于下方新闻原文撰写的 2-3 句简洁中文摘要，不要编造]\n"
        f"- **重要性**：[1 句中文解释为什么这件事重要]\n"
        f"📎 来源：[媒体名] · [原文标题](原文链接)\n\n"
        f"挑选要求：\n"
        f"1. {CATEGORY_HINT[category]}。\n"
        f"2. 同一件事有多篇报道时只选一条，选信息最全的那篇。\n"
        f"3. 同一来源最多选 2 条，尽量覆盖不同媒体。\n"
        f"4. 下面这些事件已经在其他栏目出现过，不要再选同一事件：\n{avoid}\n"
        f"5. 标题和摘要必须基于下面提供的真实新闻，不得凭空编造；链接必须原样使用列表里的链接。"
        f"如果符合要求的新闻不足 3 条，只输出能确认的。\n\n"
        f"真实新闻列表：\n\n{news_text}"
    )

    for attempt in (1, 2):
        text = deepseek_chat("你是一个严谨的新闻编辑。你只基于用户提供的真实新闻源进行总结，绝不编造任何内容。输出使用中文。",
                             prompt)
        # 合格的输出至少有一个"### "标题，并且引用了列表里的真实链接
        if "### " in text and picked_items(text, items):
            return text
        print(f"   ⚠️ 第 {attempt} 次总结结果不合格（{len(text)} 字），{'重试' if attempt == 1 else '改发原始标题'}")
    return fallback_list(items)


def fallback_list(items: list[dict]) -> str:
    """模型总结失败时，直接列出前几条原始标题，至少不推乱码"""
    lines = ["> ⚠️ 今天 AI 总结失败，下面是原始新闻标题"]
    for i, it in enumerate(items[:5], 1):
        lines.append(f"{i}. 【{it['source']}】[{it['title']}]({it['link']})")
    return "\n".join(lines)


def picked_items(text: str, items: list[dict]) -> list[dict]:
    """从模型输出里认出它选中的新闻（按链接对回原始条目）"""
    links = set(re.findall(r"\]\((https?://[^)\s]+)\)", text))
    return [it for it in items if it["link"] in links]


# ---------------------------------------------------------------------------
# 今日新闻词汇
# ---------------------------------------------------------------------------
def is_english(text: str) -> bool:
    return len(re.findall(r"[A-Za-z]", text)) > len(text) * 0.5


def vocab_section(chosen: list[dict], learned: list[str]) -> tuple[str, list[str]]:
    """从今天选中的英文新闻原文（标题+摘要）里挑词，返回推送用的 Markdown 和挑中的词"""
    english = [c for c in chosen if is_english(c["title"])]
    if not english:
        return "", []

    material = "\n\n".join(f"{i}. {c['title']}\n   {c['description']}" for i, c in enumerate(english, 1))
    prompt = (
        f"下面是今天推送的英文新闻原文（标题和摘要）。请从中挑 {VOCAB_COUNT} 个值得中国英语学习者积累的单词或短语。\n\n"
        f"挑选要求：\n"
        f"1. 适合四六级以上水平，新闻和职场里常用；优先选短语搭配和有引申义的词。\n"
        f"2. 不要人名、公司名、地名、产品名，也不要 the、company 这类太简单的词。\n"
        f"3. 最近已经学过的不要再选：{', '.join(learned) or '（无）'}\n"
        f"4. sentence 必须从下面原文里原样摘出包含这个词的那句或那段（可截断但不得改写）。\n\n"
        f'只输出 JSON：{{"words": [{{"word": "原形", "phonetic": "美式音标，不带斜杠", '
        f'"meaning": "中文释义，结合原文语境", "sentence": "原文句子", "sentence_zh": "句子中文翻译"}}]}}\n\n'
        f"新闻原文：\n\n{material}"
    )
    data = json.loads(deepseek_chat("你是一位英语老师，擅长从真实新闻里给学生挑词。", prompt, json_mode=True))

    # 原句必须真的出自原文，防止模型自己造句
    plain = material.lower()
    words = [w for w in data.get("words", [])
             if w.get("word") and w.get("sentence") and w["sentence"].lower().strip(" .…\"'") in plain
             and w["word"].lower() not in {x.lower() for x in learned}]
    if not words:
        return "", []

    lines = ["## 📖 今日新闻词汇"]
    for i, w in enumerate(words, 1):
        phonetic = f" /{w['phonetic'].strip('/ ')}/" if w.get("phonetic") else ""
        lines.append(f"**{i}. {w['word']}**{phonetic} — {w.get('meaning', '')}\n"
                     f"> {w['sentence']}\n>\n> {w.get('sentence_zh', '')}")
    return "\n\n".join(lines), [w["word"] for w in words]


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
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="总结但不推送、不写历史")
    ap.add_argument("--no-llm", action="store_true", help="只抓取和去重，打印候选")
    args = ap.parse_args()

    if not args.no_llm and not DEEPSEEK_API_KEY:
        print("❌ 未设置 DEEPSEEK_API_KEY 环境变量", file=sys.stderr)
        sys.exit(1)
    if not (args.no_llm or args.dry_run) and not SERVER_CHAN_KEY:
        print("❌ 未设置 SERVER_CHAN_KEY 环境变量", file=sys.stderr)
        sys.exit(1)

    tz = timezone(timedelta(hours=8))
    today = datetime.now(tz).strftime("%Y年%m月%d日")
    history = load_history()
    print(f"📚 最近 {HISTORY_DAYS} 天推过 {len(history)} 条")

    sections: list[str] = []
    chosen: list[dict] = []

    for cat in CATEGORIES:
        print(f"🔍 正在获取 {cat} 领域热点 …")
        try:
            items = fetch_all_news(cat, history)
            # 前面栏目选过的同一事件，这里直接剔除
            items = [it for it in items if not any(similar(it["title"], c["title"]) for c in chosen)]
            if args.no_llm:
                for it in items:
                    print(f"      · 【{it['source']}】{it['title'][:70]}")
                continue
            text = summarize_news(cat, items, [c["title"] for c in chosen])
            chosen += picked_items(text, items)
            sections.append(f"## {cat}\n\n{text}")
            print(f"   ✅ {cat} 完成")
        except Exception as exc:
            sections.append(f"## {cat}\n\n> ⚠️ 获取失败：{exc}")
            print(f"   ❌ {cat} 失败：{exc}")

    if args.no_llm:
        return

    dist = Counter(c["source"] for c in chosen)
    footer = "📊 今日来源分布：" + " · ".join(f"{s} {n}" for s, n in dist.most_common()) if dist else ""
    body = "\n\n---\n\n".join(sections) + (f"\n\n---\n\n{footer}" if footer else "")

    # 词汇板块失败不影响新闻推送
    vocab = load_vocab()
    new_words: list[str] = []
    try:
        vocab_text, new_words = vocab_section(chosen, [v["word"] for v in vocab])
        if vocab_text:
            body += f"\n\n---\n\n{vocab_text}"
        print(f"📖 今日词汇 {len(new_words)} 个：{', '.join(new_words)}")
    except Exception as exc:
        print(f"   ⚠️ 词汇板块失败，跳过：{exc}")
    title = f"每日热点速递 | {today}"

    if args.dry_run:
        print("\n" + title + "\n\n" + body)
        return

    print("📤 正在推送到微信 …")
    push_wechat(title, body)
    print("🎉 推送成功！")

    date = datetime.now(timezone.utc).date().isoformat()
    save_history(history + [{"date": date, "title": c["title"], "link": c["link"]} for c in chosen])
    print(f"📝 已记录今日推送 {len(chosen)} 条")
    save_vocab(vocab + [{"date": date, "word": w} for w in new_words])


if __name__ == "__main__":
    main()
