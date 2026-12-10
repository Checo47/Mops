from __future__ import annotations

import json
import os
import re
import time
from dataclasses import asdict, dataclass

import requests
from playwright.sync_api import Browser, Page, TimeoutError as PlaywrightTimeoutError, sync_playwright

LIST_URL = "https://mopsov.twse.com.tw/mops/web/t05sr01_1"
DETAIL_MARKERS = ("發言人", "符合條款", "事實發生日", "說明")
DETAIL_LABELS = ("序號", "發言日期", "發言時間", "發言人", "發言人職稱", "發言人電話", "主旨", "符合條款", "事實發生日", "說明")


@dataclass
class Announcement:
    stock_code: str
    company_name: str
    announcement_date: str
    announcement_time: str
    title: str
    category: str
    speaker: str
    speaker_title: str
    speaker_phone: str
    event_date: str
    explanation: str
    raw_text: str
    source_url: str


def normalize(value: str) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def classify(title: str, raw_text: str) -> str:
    text = f"{title} {raw_text}"
    rules = {
        "financial_report": ("財務報告", "財報", "合併財務", "年報"),
        "monthly_revenue": ("月營收", "營業收入", "合併營業收入", "合併營收"),
        "dividend": ("股利", "股息", "盈餘分派", "除權", "除息"),
        "asset_transaction": ("取得或處分資產", "取得資產", "處分資產", "有價證券", "不動產"),
        "insider_holding": ("內部人", "持股異動", "董事持股", "設質", "申報轉讓"),
        "operations": ("產能", "新廠", "生產", "接單", "出貨"),
        "merger_investment": ("轉投資", "併購", "合併", "收購"),
        "financing_guarantee": ("資金貸與", "背書保證"),
        "fundraising": ("現金增資", "發行新股", "可轉換公司債", "有價證券"),
        "management_change": ("董事", "經理人", "董監事", "人事異動"),
        "legal_regulatory": ("訴訟", "處分", "裁罰", "法規", "違約"),
        "investor_event": ("法說會", "投資人說明會", "法人說明會"),
        "governance": ("內部控制", "公司治理", "審計委員會", "薪酬委員會"),
    }
    for category, keywords in rules.items():
        if any(keyword in text for keyword in keywords):
            return category
    return "other"


def field(lines: list[str], label: str) -> str:
    index = next((i for i, line in enumerate(lines) if line.startswith(label)), -1)
    if index < 0:
        return ""
    same_line = re.sub(r"^\s*[:：]?\s*", "", lines[index][len(label):])
    return same_line or (lines[index + 1] if index + 1 < len(lines) else "")


def parse_detail(raw_text: str, cells: list[str]) -> Announcement:
    lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
    stock_code = next((cell for cell in cells if re.fullmatch(r"\d{4,6}", cell)), "")
    code_index = cells.index(stock_code) if stock_code else -1
    company_name = cells[code_index + 1] if code_index >= 0 and code_index + 1 < len(cells) else ""
    date = next((cell for cell in cells if re.fullmatch(r"\d{2,3}/\d{1,2}/\d{1,2}", cell)), "")
    clock = next((cell for cell in cells if re.fullmatch(r"\d{1,2}:\d{2}:\d{2}", cell)), "")
    title = field(lines, "主旨") or next((cell for cell in cells if "公告" in cell), "未命名公告")
    return Announcement(
        stock_code=stock_code,
        company_name=company_name,
        announcement_date=date,
        announcement_time=clock,
        title=title,
        category=classify(title, raw_text),
        speaker=field(lines, "發言人"),
        speaker_title=field(lines, "發言人職稱"),
        speaker_phone=field(lines, "發言人電話"),
        event_date=field(lines, "事實發生日"),
        explanation=field(lines, "說明"),
        raw_text=raw_text,
        source_url=LIST_URL,
    )


def wait_for_detail(page: Page, timeout_seconds: int = 10) -> str:
    for _ in range(timeout_seconds * 2):
        # Playwright timeout is milliseconds; timeout=5 would mean only 5 ms.
        text = page.locator("body").inner_text(timeout=5_000)
        if len(text) > 200 and any(marker in text for marker in DETAIL_MARKERS):
            return text
        page.wait_for_timeout(750)
    raise RuntimeError(f"詳細頁未載入：{page.url}")


def open_detail(browser: Browser, list_page: Page, row_index: int, control_index: int) -> tuple[Page, bool]:
    rows = list_page.locator("tr")
    row = rows.nth(row_index)
    controls = row.locator("a, input, button")
    # Keep the page list before clicking so a newly opened popup can be detected.
    before_pages = set(list_page.context.pages)
    controls.nth(control_index).click(timeout=30_000)
    list_page.wait_for_timeout(1_000)
    pages = list_page.context.pages
    popup = next((page for page in pages if page not in before_pages), None)
    if popup:
        return popup, False
    return list_page, True


def send_to_ingest(item: Announcement, screenshot: bytes, ingest_url: str, ingest_secret: str, filename: str) -> dict:
    response = requests.post(
        ingest_url,
        headers={"Authorization": f"Bearer {ingest_secret}"},
        data={"payload_json": json.dumps(asdict(item), ensure_ascii=False)},
        files={"screenshot": (filename, screenshot, "image/png")},
        timeout=60,
    )
    response.raise_for_status()
    return response.json()


def run() -> None:
    ingest_url = os.environ["INGEST_URL"]
    ingest_secret = os.environ["INGEST_SECRET"]
    max_items = int(os.getenv("MAX_ITEMS", "5"))
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 1000})
        try:
            page.goto(LIST_URL, wait_until="domcontentloaded", timeout=60_000)
            page.wait_for_selector("tr", timeout=30_000)
            records = page.locator("tr").evaluate_all("""
                (rows, limit) => rows.map((row, rowIndex) => {
                    const cells = [...row.querySelectorAll('th,td')]
                        .map(cell => cell.innerText.trim()).filter(Boolean);
                    const controls = [...row.querySelectorAll('a,input,button')];
                    const detailIndex = controls.findIndex(el =>
                        (el.innerText || el.value || el.title || '').includes('詳細'));
                    return detailIndex >= 0 && cells.length >= 4
                        ? { rowIndex, detailIndex, cells } : null;
                }).filter(Boolean).slice(0, limit)
            """, max_items)
            print(f"找到 {len(records)} 筆公告")

            for number, record in enumerate(records, start=1):
                detail = None
                same_page = False
                try:
                    detail, same_page = open_detail(browser, page, record["rowIndex"], record["detailIndex"])
                    raw_text = wait_for_detail(detail)
                    item = parse_detail(raw_text, record["cells"])
                    screenshot = detail.screenshot(full_page=True, type="png")
                    result = send_to_ingest(item, screenshot, ingest_url, ingest_secret, f"{item.stock_code}_{number}.png")
                    print(f"[{number}/{len(records)}] {item.stock_code} {item.title} -> {result}")
                except (PlaywrightTimeoutError, RuntimeError, requests.RequestException) as error:
                    print(f"[{number}] 失敗：{error}")
                finally:
                    if detail is not None and detail != page:
                        detail.close()
                    elif same_page:
                        page.go_back(wait_until="domcontentloaded", timeout=30_000)
                        page.wait_for_timeout(500)
                    time.sleep(1.0)
        finally:
            browser.close()


if __name__ == "__main__":
    run()
