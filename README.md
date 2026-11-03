# 每日热点速递

每天自动抓取 AI、科技、金融三大领域过去 26 小时的真实新闻，生成摘要并通过 Server酱推送到微信。

## 工作原理

```
多家媒体 RSS → 去重（7 天历史 + 跨栏目）→ 按来源轮流取材 → DeepSeek 挑选总结 → Server酱 → 微信
```

- **来源**：AI（TechCrunch AI、The Verge AI、MIT 科技评论、量子位）；科技（The Verge、Ars Technica、BBC、IT之家）；金融（CNBC、MarketWatch、华尔街见闻、FT中文网、BBC 商业）。在 `main.py` 的 `RSS_FEEDS` 里增删。
- **不重复**：推过的新闻记在 `history.json`（保留 7 天，Actions 运行后自动提交）；同一事件只在一个栏目出现；导购促销稿会被过滤。
- **不偏科**：每个来源最多给模型 12 条，同一来源最多选 2 条，推送末尾附"今日来源分布"。
- **学英语**：推送最后附「今日新闻词汇」，从当天选中的英文新闻原文里挑 6-8 个词，带音标、中文释义和原句；30 天内学过的词记在 `vocab.json`，不会重复。原句会核对是否真的出自原文。
- 本地预览：`python main.py --no-llm` 只看候选（不需要 Key），`python main.py --dry-run` 生成摘要但不推送。

## 快速开始

### 1. 获取 API Key

- **DeepSeek API Key**：[platform.deepseek.com](https://platform.deepseek.com) 注册后在「API Keys」页面创建
- **Server酱 SendKey**：[sct.ftqq.com](https://sct.ftqq.com) 登录后获取

### 2. 本地运行

```bash
# 设置环境变量
export DEEPSEEK_API_KEY="sk-xxx"
export SERVER_CHAN_KEY="SCTxxx"

# 安装依赖
pip install -r requirements.txt

# 运行
python main.py
```

### 3. GitHub Actions 自动运行

在仓库 Settings → Secrets and variables → Actions 中添加两个 secrets：

| Secret | 说明 |
|--------|------|
| `DEEPSEEK_API_KEY` | DeepSeek API 密钥 |
| `SERVER_CHAN_KEY` | Server酱 SendKey |

每天新加坡时间 8:00 AM 自动运行，也可以在 Actions 页面手动触发。

## 推送格式示例

```
每日热点速递 | 2026年05月10日

## AI
### 1. OpenAI 发布 GPT-5
- **摘要**：...
- **重要性**：...

## 科技
...

## 金融
...
```
