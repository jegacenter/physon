import csv
import os
import re
import sys
import gspread
from playwright.sync_api import sync_playwright

# 같은 폴더(C:\physon\jegahomectr)에 있는 jegaAddPageFileLinkPub.py의 헬퍼 import
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from jegaAddPageFileLinkPub import (
    CDP_URL,
    connect_cdp_with_retry,
    get_google_creds,
    validate_and_get_headers,
)


def extract_published_url_from_editor(page, timeout_ms=8000):
    """편집 화면에서 게시 URL(/view/ 또는 커스텀 도메인) 후보를 추출."""
    # 1) 이미 노출된 게시 링크/입력란 확인
    for loc in (
        page.locator('input[readonly][value*="sites.google.com"]'),
        page.locator('a[href*="sites.google.com/view/"]'),
    ):
        try:
            for i in range(min(loc.count(), 10)):
                el = loc.nth(i)
                val = (
                    el.get_attribute('value') or el.get_attribute('href') or ''
                ).strip()
                if '/view/' in val:
                    return val
        except Exception:
            pass

    # 2) '게시' 옆 메뉴/드롭다운에서 '게시된 사이트 보기' 확인
    try:
        dropdown = page.locator(
            '[aria-label*="게시 옵션"], [aria-label*="Publish options"], '
            'button[aria-haspopup="menu"]:near(:text("게시"))'
        ).first
        if dropdown.count() > 0 and dropdown.is_visible():
            dropdown.click(timeout=3000)
            page.wait_for_timeout(600)

            view_item = page.get_by_role(
                'menuitem',
                name=re.compile(r'게시된 사이트 보기|View published site', re.I),
            ).first
            if view_item.count() > 0 and view_item.is_visible():
                href = view_item.get_attribute('href')
                if href:
                    page.keyboard.press('Escape')
                    return href
                with page.expect_popup(timeout=timeout_ms) as popup_info:
                    view_item.click(timeout=3000)
                popup = popup_info.value
                popup.wait_for_load_state('domcontentloaded', timeout=timeout_ms)
                url = popup.url
                popup.close()
                return url
            page.keyboard.press('Escape')
    except Exception:
        try:
            page.keyboard.press('Escape')
        except Exception:
            pass

    # 3) HTML/스크립트 내 /view/ 경로 보조 탐색
    html = page.content()
    m = re.search(
        r'https://sites\.google\.com/(?:a/[^/]+/)?view/[A-Za-z0-9\-_/%]+', html
    )
    return m.group(0) if m else ''


def export_published_urls(
    spreadsheet_url, sheet_name='시트1', out_csv=None
):
    if out_csv is None:
        out_csv = os.path.join(BASE_DIR, 'published_sites.csv')

    creds = get_google_creds()
    gc = gspread.authorize(creds)
    ws = gc.open_by_url(spreadsheet_url).worksheet(sheet_name)

    header_map = validate_and_get_headers(ws)
    pub_col = header_map.get('게시_URL')
    if not pub_col:
        pub_col = len(header_map) + 1
        ws.update_cell(1, pub_col, '게시_URL')

    rows = ws.get_all_values()
    results = []

    with sync_playwright() as p:
        browser = connect_cdp_with_retry(p, cdp_url=CDP_URL)
        context = browser.contexts[0] if browser.contexts else browser.new_context()
        page = context.new_page()

        try:
            seen_urls = {}
            for row_idx in range(2, len(rows) + 1):
                raw = rows[row_idx - 1]
                site_name = (
                    raw[header_map['사이트명'] - 1].strip()
                    if len(raw) >= header_map['사이트명']
                    else ''
                )
                edit_url = (
                    raw[header_map['사이트_편집_URL'] - 1].strip()
                    if len(raw) >= header_map['사이트_편집_URL']
                    else ''
                )

                if not edit_url.startswith('https://sites.google.com/'):
                    continue

                if edit_url in seen_urls:
                    pub_url = seen_urls[edit_url]
                else:
                    page.goto(
                        edit_url, wait_until='domcontentloaded', timeout=60000
                    )
                    page.wait_for_timeout(2000)
                    pub_url = extract_published_url_from_editor(page)
                    seen_urls[edit_url] = pub_url

                if pub_url:
                    ws.update_cell(row_idx, pub_col, pub_url)

                results.append({
                    'row': row_idx,
                    '사이트명': site_name,
                    '사이트_편집_URL': edit_url,
                    '게시_URL': pub_url,
                })
                print(f'[{row_idx}] {site_name} -> {pub_url or "(미확인)"}')
        finally:
            try:
                page.close()
            except Exception:
                pass

    # 결과가 비어 있어도 헤더가 있는 CSV 파일을 항상 생성
    os.makedirs(os.path.dirname(out_csv) or '.', exist_ok=True)
    with open(out_csv, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.DictWriter(
            f, fieldnames=['row', '사이트명', '사이트_편집_URL', '게시_URL']
        )
        writer.writeheader()
        writer.writerows(results)

    print(f'CSV 저장 완료: {out_csv} ({len(results)}건)')


if __name__ == '__main__':
    SHEET_URL = (
        'https://docs.google.com/spreadsheets/d/'
        '1b_2NEOtFqvfVwTpu3zFEpxisYKLlInzw5rqtTw7ZSp8/edit?gid=0#gid=0'
    )
    export_published_urls(SHEET_URL, sheet_name='시트1')