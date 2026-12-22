import os
import re
import gspread
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from playwright.sync_api import sync_playwright

SCOPES = [
    'https://www.googleapis.com/auth/spreadsheets',
    'https://www.googleapis.com/auth/drive.readonly',
]

VIEW_URL_PATTERN = re.compile(r'https://sites\.google\.com/view/[A-Za-z0-9._-]+')

import re

VIEW_URL_PATTERN = re.compile(r'https://sites\.google\.com/view/[A-Za-z0-9._-]+')


def copy_and_get_published_url(page, target_scope) -> str:
  """'게시된 사이트 링크 복사' 버튼을 클릭해 게시된 URL을 가져옵니다."""
  scopes = [target_scope]
  if target_scope != page:
    scopes.append(page)

  # 1) '게시된 사이트 링크 복사' 버튼 찾기
  copy_btn = None
  for sc in scopes:
    loc = sc.locator(
        '[role="button"][aria-label*="게시된 사이트 링크"], '
        '[role="button"][aria-label*="링크 복사"], '
        '[role="button"][aria-label*="사이트 링크"], '
        '[aria-label*="게시된 사이트 링크"]'
    )
    if loc.count() > 0:
      for i in range(loc.count()):
        if loc.nth(i).is_visible():
          copy_btn = loc.nth(i)
          break
    if copy_btn is not None:
      break

  if copy_btn is None:
    return ''

  # 2) 버튼 클릭
  copy_btn.click()
  page.wait_for_timeout(700)

  # 3) 클립보드에서 URL 읽기 (가장 직접적인 방법)
  try:
    clip_text = page.evaluate("""async () => {
            if (navigator.clipboard && navigator.clipboard.readText) {
                return await navigator.clipboard.readText();
            }
            return '';
        }""")
    if clip_text:
      m = VIEW_URL_PATTERN.search(clip_text.strip())
      if m:
        return m.group(0)
  except Exception:
    pass

  # 4) 클립보드 접근이 막힌 경우 화면/팝업의 input 또는 텍스트에서 URL 추출
  for sc in scopes:
    inputs = sc.locator('input')
    for i in range(inputs.count()):
      try:
        val = (inputs.nth(i).input_value() or '').strip()
        m = VIEW_URL_PATTERN.search(val)
        if m:
          return m.group(0)
      except Exception:
        continue

    try:
      body_text = sc.locator('body').inner_text()
      m = VIEW_URL_PATTERN.search(body_text)
      if m:
        return m.group(0)
    except Exception:
      continue

  return ''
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


def find_editor_scope(page, row_idx):
    """메인 페이지 또는 iframe 내부에서 Google Sites 편집 영역 스코프를 찾습니다."""
    page_tab = page.get_by_role('tab', name='페이지')
    try:
        page_tab.wait_for(state='visible', timeout=5000)
        return page
    except Exception:
        for frame in page.frames:
            try:
                frame_tab = frame.get_by_role('tab', name='페이지')
                if frame_tab.is_visible():
                    return frame
            except Exception:
                continue

        page_tab.wait_for(state='visible', timeout=55000)
        return page


def normalize_view_url(text: str) -> str:
    """문자열에서 https://sites.google.com/view/... 형태의 URL을 정규화해 추출합니다."""
    if not text:
        return ''
    text = text.strip()
    match = VIEW_URL_PATTERN.search(text)
    if match:
        return match.group(0)
    if text.startswith('sites.google.com/view/'):
        return f'https://{text}'
    return ''


def close_any_dialog(page, target_scope):
    """열려 있는 대화상자를 게시하지 않고 닫습니다."""
    dialog = target_scope.locator('div[role="dialog"]:visible')
    if dialog.count() > 0:
        cancel_btn = dialog.get_by_role('button', name='취소')
        if cancel_btn.count() > 0 and cancel_btn.first.is_visible():
            cancel_btn.first.click()
            page.wait_for_timeout(300)
            return
    page.keyboard.press('Escape')
    page.wait_for_timeout(300)


def extract_published_url_from_editor(page, target_scope) -> str:
  """이미 게시된 사이트 편집 화면에서 게시된 URL을 추출합니다."""
  page.keyboard.press('Escape')
  page.wait_for_timeout(500)
# 1순위: '게시된 사이트 링크 복사' 버튼으로 추출
  url = copy_and_get_published_url(page, target_scope)
  if url:
    page.keyboard.press('Escape')
    return url
  
  scopes = [target_scope]
  if target_scope != page:
    scopes.append(page)
# 2순위: 기존 화면/팝업 탐색 로직
  # 1) 화면(메인 및 iframe) 내 a 태그 또는 input 값에서 직접 추출
  for sc in scopes:
    links = sc.locator('a[href*="sites.google.com/view/"]')
    for i in range(links.count()):
      found = normalize_view_url(links.nth(i).get_attribute('href') or '')
      if found:
        return found

    inputs = sc.locator('input')
    for i in range(inputs.count()):
      try:
        found = normalize_view_url(inputs.nth(i).input_value() or '')
        if found:
          return found
      except Exception:
        continue

  # 2) '게시된 사이트 링크 복사' 버튼 클릭 후 팝업/텍스트/클립보드에서 추출
  for sc in scopes:
    link_btn = sc.locator(
        '[role="button"][aria-label*="게시된 사이트 링크"], '
        '[role="button"][aria-label*="링크 복사"], '
        '[role="button"][aria-label*="사이트 링크"], '
        '[aria-label*="게시된 사이트 링크"]'
    ).first
    if link_btn.count() > 0 and link_btn.is_visible():
      link_btn.click()
      page.wait_for_timeout(700)

      for p_sc in scopes:
        p_inputs = p_sc.locator('input')
        for i in range(p_inputs.count()):
          try:
            found = normalize_view_url(p_inputs.nth(i).input_value() or '')
            if found:
              close_any_dialog(page, target_scope)
              return found
          except Exception:
            continue

        try:
          found = normalize_view_url(p_sc.locator('body').inner_text())
          if found:
            close_any_dialog(page, target_scope)
            return found
        except Exception:
          pass

      try:
        clip_text = page.evaluate(
            'async () => navigator.clipboard ? await'
            ' navigator.clipboard.readText() : ""'
        )
        found = normalize_view_url(clip_text)
        if found:
          close_any_dialog(page, target_scope)
          return found
      except Exception:
        pass

      close_any_dialog(page, target_scope)
      break

  # 3) '게시' 버튼으로 대화상자를 열어 기존 설정 주소/URL 확인
  for sc in scopes:
    publish_btn = sc.locator(
        '[role="button"][aria-label="게시"], [role="button"]:has-text("게시")'
    ).first
    if publish_btn.count() > 0 and publish_btn.is_visible():
      try:
        publish_btn.click(force=True)
        page.wait_for_timeout(1200)

        for d_sc in scopes:
          dialogs = d_sc.locator('div[role="dialog"]:visible')
          if dialogs.count() > 0:
            d_text = dialogs.first.inner_text()
            found = normalize_view_url(d_text)
            if found:
              close_any_dialog(page, target_scope)
              return found

            url_input = dialogs.first.locator("input[type='text']").first
            if url_input.count() > 0:
              slug_val = (
                  (url_input.input_value() or '').strip().strip('/')
              )
              if slug_val:
                close_any_dialog(page, target_scope)
                return f'https://sites.google.com/view/{slug_val}'

        close_any_dialog(page, target_scope)
        break
      except Exception:
        close_any_dialog(page, target_scope)

  return ''


def run_extract_published_urls(
    spreadsheet_url,
    sheet_name='시트1',
    url_col=11,
    status_col=12,
    overwrite=False,
):
    creds = get_google_creds()
    gc = gspread.authorize(creds)
    worksheet = gc.open_by_url(spreadsheet_url).worksheet(sheet_name)
    rows = worksheet.get_all_records()

    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp('http://127.0.0.1:9222')
        context = browser.contexts[0]
        page = context.new_page()

        for row_idx, row in enumerate(rows, start=2):
            existing_view_url = str(row.get('게시_URL', '')).strip()
            if existing_view_url and not overwrite:
                continue

            edit_url = str(row.get('사이트_편집_URL', '')).strip()
            if not edit_url:
                print(f'[{row_idx-1}/{len(rows)}] 사이트_편집_URL 없음 -> 건너뜀')
                continue

            site_label = str(row.get('사이트명', '')).strip() or edit_url
            print(f'[{row_idx-1}/{len(rows)}] 게시 URL 추출 중: {site_label}')

            try:
                page.goto(edit_url, wait_until='domcontentloaded')
                target_scope = find_editor_scope(page, row_idx)
                published_url = extract_published_url_from_editor(
                    page, target_scope
                )

                if published_url:
                    worksheet.update_cell(row_idx, url_col, published_url)
                    worksheet.update_cell(row_idx, status_col, 'URL추출완료')
                    print(f' -> 추출 성공: {published_url}')
                else:
                    worksheet.update_cell(row_idx, status_col, '미게시또는추출실패')
                    print(' -> 게시된 URL을 찾지 못했습니다 (미게시 사이트일 수 있음).')
            except Exception as e:
                worksheet.update_cell(row_idx, status_col, '추출오류')
                print(f' -> [오류] {e}')


if __name__ == '__main__':
    SHEET_URL = 'https://docs.google.com/spreadsheets/d/1QMmlggaUxIY8EE-aqqgMwCuvnPHZuP-Q14VltHtGVAQ/edit?gid=262350400#gid=262350400'
    # L열(12)에 게시_URL 기록, M열(13)에 추출 상태 기록
    run_extract_published_urls(
        SHEET_URL, sheet_name='시트1', url_col=12, status_col=13, overwrite=False
    )