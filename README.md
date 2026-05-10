# 每日热点速递

每天自动搜索 AI、科技、金融三大领域过去 24 小时最热门话题，生成摘要并通过 Server酱推送到微信。

## 工作原理

```
DeepSeek 联网搜索 → 生成摘要 → Server酱 → 微信
```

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
