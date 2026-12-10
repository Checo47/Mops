# GitHub Actions MOPS Crawler

這個爬蟲不使用 Cloudflare Browser Run。它在 GitHub Actions 的 Ubuntu runner 上執行 Playwright，抓取 MOPS 公告列表，點擊每列的「詳細資料」，截取圖一並以 multipart POST 傳到 Cloudflare Worker `/ingest`。

## 必要環境變數

```text
INGEST_URL=https://你的-worker.workers.dev/ingest
INGEST_SECRET=與Cloudflare Worker相同的密鑰
MAX_ITEMS=5
```

## 本機測試

```cmd
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
playwright install chromium

set "INGEST_URL=https://你的-worker.workers.dev/ingest"
set "INGEST_SECRET=你的密鑰"
python crawler.py
```

`/ingest` 尚需在 Cloudflare Worker 中建立；它會驗證 Bearer secret、用 D1 的 `dedupe_key` 去重、直接把截圖與整理後文字送到 Discord Bot，並回傳 JSON 給 Actions。
