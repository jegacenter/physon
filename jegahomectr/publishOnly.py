import hashlib
import os
import random
import re
import string
import gspread
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from playwright.sync_api import sync_playwright

SCOPES = [
    'https://www.googleapis.com/auth/spreadsheets',
    'https://www.googleapis.com/auth/drive.readonly',
]

STATUS_COL = 10       # J열: 작업상태
PUBLISH_URL_COL = 12  # L열: 게시 URL (K열을 쓰려면 11로 변경)


def get_google_creds():
    creds = None
    if os.path.exists('token.json'):
        creds = Credentials.from_authorized_user_file('token.json', SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(
                'credentials.json', SCOPES
            )
            creds = flow.run_local_server(port=0)
        with open('token.json', 'w') as token:
            token.write(creds.to_json())
    return creds


def make_site_slug(
    site_name: str,
    row_idx: int,
    edit_url: str = '',
    prefix: str = 'jegacenter',
) -> str:
    """Google Sites 주소 규칙에 맞고 중복 확률이 낮은 슬러그를 생성합니다."""
    text = str(site_name).strip().lower()
    text = re.sub(r'[^a-z0-9\s_-]', '', text)
    text = re.sub(r'[\s_]+', '-', text)
    text = re.sub(r'-+', '-', text).strip('-')

    seed = edit_url or f'{site_name}-{row_idx}'
    unique_key = hashlib.md5(seed.encode('utf-8')).hexdigest()[:6]

    if not text:
        return f'{prefix}-s{row_idx:02d}-{unique_key}'
    return f'{prefix}-{text}-{row_idx:02d}-{unique_key}'


def find_editor_scope(page, row_idx):
    """메인 페이지 또는 iframe 내부에서 Google Sites 편집 영역 스코프를 찾습니다."""
    page_tab = page.get_by_role('tab', name='페이지')
    try:
        page_tab.wait_for(state='visible', timeout=5000)
        return page
    except Exception:
        print(' -> 메인 화면에 없어 iframe 내부를 탐색합니다...')
        for frame in page.frames:
            try:
                frame_tab = frame.get_by_role('tab', name='페이지')
                if frame_tab.is_visible():
                    print(' -> iframe 내부에서 편집 화면을 찾았습니다.')
                    return frame
            except Exception:
                continue

        try:
            page_tab.wait_for(state='visible', timeout=55000)
            return page
        except Exception as e:
            page.screenshot(path=f'error_publish_row_{row_idx}.png')
            print(
                ' -> [에러] 편집 화면 요소를 찾지 못해'
                f' error_publish_row_{row_idx}.png 로 저장했습니다.'
            )
            raise e


def extract_actual_published_url(page, target_scope, fallback_slug=None):
    """화면이나 링크 복사 팝업에서 실제 게시된 사이트 URL을 추출합니다."""
    dialog_inputs = target_scope.locator('div[role="dialog"]:visible input')
    for i in range(dialog_inputs.count()):
        val = (dialog_inputs.nth(i).input_value() or '').strip()
        if 'sites.google.com/view/' in val:
            return val if val.startswith('http') else f'https://{val.lstrip("/")}'

    view_link = target_scope.locator('a[href*="sites.google.com/view/"]').first
    if view_link.count() > 0:
        href = (view_link.get_attribute('href') or '').strip()
        if href:
            return href

    dialog = target_scope.locator('div[role="dialog"]:visible')
    if dialog.count() > 0:
        cancel_btn = dialog.get_by_role('button', name='취소')
        if cancel_btn.count() > 0 and cancel_btn.first.is_visible():
            cancel_btn.first.click()
            page.wait_for_timeout(400)
        else:
            page.keyboard.press('Escape')
            page.wait_for_timeout(400)

    link_btn = target_scope.locator(
        '[role="button"][aria-label*="게시된 사이트 링크"], '
        '[role="button"][aria-label*="링크 복사"], '
        '[role="button"][aria-label*="사이트 링크"]'
    ).first
    if link_btn.count() > 0 and link_btn.is_visible():
        link_btn.click()
        page.wait_for_timeout(500)

        url_input = target_scope.locator('input[value*="sites.google.com/view/"]')
        if url_input.count() > 0:
            val = (url_input.first.input_value() or '').strip()
            if val:
                return val

        try:
            clip_text = page.evaluate('() => navigator.clipboard.readText()')
            if clip_text and 'sites.google.com/view/' in clip_text:
                return clip_text.strip()
        except Exception:
            pass

    if fallback_slug:
        return f'https://sites.google.com/view/{fallback_slug}'
    return ''


def publish_single_site(
    page, target_scope, site_slug=None, skip_if_disabled=True, max_retries=3
):
    """게시 처리 후 (작업상태, 게시_URL) 튜플을 반환합니다."""
    page.keyboard.press('Escape')
    page.wait_for_timeout(800)

    enabled_publish_btn = target_scope.locator(
        '[role="button"][aria-label="게시"]:not([aria-disabled="true"]), '
        '[role="button"]:has-text("게시"):not([aria-disabled="true"])'
    ).first

    try:
        enabled_publish_btn.wait_for(state='visible', timeout=8000)
    except Exception:
        if skip_if_disabled:
            published_url = extract_actual_published_url(
                page, target_scope, fallback_slug=site_slug
            )
            return '변경없음(게시비활성)', published_url
        raise

    enabled_publish_btn.click()
    page.wait_for_timeout(1500)

    used_slug = site_slug
    dialog = target_scope.locator('div[role="dialog"]:visible')
    if dialog.count() > 0:
        url_input = dialog.get_by_placeholder('웹 주소')
        if url_input.count() == 0:
            url_input = dialog.locator("input[type='text']").first

        confirm_btn = dialog.get_by_role('button', name='게시', exact=True)

        if url_input.count() > 0 and url_input.is_visible() and site_slug:
            for attempt in range(max_retries):
                suffix = ''.join(
                    random.choices(string.ascii_lowercase + string.digits, k=3)
                )
                candidate = site_slug if attempt == 0 else f'{site_slug}-{suffix}'
                print(
                    f' -> 최초 게시 창 감지 ({attempt + 1}/{max_retries}차 시도): '
                    f'{candidate}'
                )
                url_input.click()
                url_input.fill('')
                url_input.type(candidate, delay=20)
                used_slug = candidate
                page.wait_for_timeout(1800)

                if (
                    confirm_btn.count() > 0
                    and confirm_btn.first.get_attribute('aria-disabled') != 'true'
                ):
                    break
            else:
                published_url = extract_actual_published_url(
                    page, target_scope, fallback_slug=used_slug
                )
                return '주소중복/비활성', published_url

        if confirm_btn.count() > 0:
            confirm_btn.first.wait_for(state='visible', timeout=10000)
            if confirm_btn.first.get_attribute('aria-disabled') == 'true':
                published_url = extract_actual_published_url(
                    page, target_scope, fallback_slug=used_slug
                )
                return '주소중복/비활성', published_url

            confirm_btn.first.click()
            page.wait_for_timeout(2500)

    published_url = extract_actual_published_url(
        page, target_scope, fallback_slug=used_slug
    )
    return '게시완료', published_url


def run_publish_only(spreadsheet_url, sheet_name='시트1', skip_if_disabled=True):
    creds = get_google_creds()
    gc = gspread.authorize(creds)
    worksheet = gc.open_by_url(spreadsheet_url).worksheet(sheet_name)
    rows = worksheet.get_all_records()

    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp('http://127.0.0.1:9222')
        context = browser.contexts[0]
        page = context.new_page()

        for row_idx, row in enumerate(rows, start=2):
            current_status = str(row.get('작업상태', '')).strip()
            if current_status in ('완료', '게시완료'):
                continue

            edit_url = str(row.get('사이트_편집_URL', '')).strip()
            if not edit_url:
                print(
                    f'[{row_idx - 1}/{len(rows)}] '
                    '사이트_편집_URL이 비어 건너뜁니다.'
                )
                continue

            site_label = str(row.get('사이트명', '')).strip() or edit_url
            site_slug = make_site_slug(
                row.get('사이트명', ''),
                row_idx,
                edit_url=edit_url,
                prefix='jegacenter',
            )
            print(f'[{row_idx - 1}/{len(rows)}] 게시 작업 중: {site_label}')

            try:
                page.goto(edit_url, wait_until='domcontentloaded')
                target_scope = find_editor_scope(page, row_idx)
                result_status, published_url = publish_single_site(
                    page,
                    target_scope,
                    site_slug=site_slug,
                    skip_if_disabled=skip_if_disabled,
                )

                worksheet.update_cell(row_idx, STATUS_COL, result_status)
                if published_url:
                    worksheet.update_cell(row_idx, PUBLISH_URL_COL, published_url)
                print(f' -> {result_status} | URL: {published_url}')

            except Exception as e:
                error_img = f'error_publish_row_{row_idx}.png'
                try:
                    page.screenshot(path=error_img)
                except Exception:
                    pass
                worksheet.update_cell(row_idx, STATUS_COL, '게시오류')
                print(f' -> [오류] {e}')


if __name__ == '__main__':
    SHEET_URL = (
        'https://docs.google.com/spreadsheets/d/'
        '1QMmlggaUxIY8EE-aqqgMwCuvnPHZuP-Q14VltHtGVAQ/edit'
        '?gid=262350400#gid=262350400'
    )
    run_publish_only(SHEET_URL, sheet_name='시트1', skip_if_disabled=True)