import os
import gspread
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from playwright.sync_api import sync_playwright

# 드라이브 및 스프레드시트 읽기/쓰기 권한
SCOPES = [
    'https://www.googleapis.com/auth/spreadsheets',
    'https://www.googleapis.com/auth/drive.readonly',
]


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


def page_exists(target_scope, page_title):
    """'페이지' 탭 패널 내에 동일한 이름의 페이지가 이미 존재하는지 확인"""
    candidates = [
        target_scope.get_by_role('treeitem', name=page_title, exact=True),
        target_scope.get_by_role('option', name=page_title, exact=True),
        target_scope.get_by_label(page_title, exact=True),
    ]
    for loc in candidates:
        try:
            if loc.count() > 0 and loc.first.is_visible():
                return True
        except Exception:
            continue

    text_loc = target_scope.get_by_text(page_title, exact=True)
    try:
        for i in range(text_loc.count()):
            if text_loc.nth(i).is_visible():
                return True
    except Exception:
        pass

    return False


def publish_site(target_scope, page):
    """새 페이지 추가 후 변경사항 게시"""
    page.keyboard.press('Escape')
    page.wait_for_timeout(1500)

    publish_btn = target_scope.get_by_role('button', name='게시', exact=True).first
    publish_btn.wait_for(state='visible', timeout=15000)

    target_scope.locator(
        '[role="button"][aria-label="게시"]:not([aria-disabled="true"]), '
        '[role="button"]:has-text("게시"):not([aria-disabled="true"])'
    ).first.wait_for(state='visible', timeout=15000)

    publish_btn.click()
    page.wait_for_timeout(2000)

    dialog = target_scope.locator('div[role="dialog"]:visible')
    if dialog.count() > 0:
        confirm_btn = dialog.get_by_role('button', name='게시', exact=True)
        if confirm_btn.count() > 0:
            confirm_btn.first.wait_for(state='visible', timeout=10000)
            confirm_btn.first.click()
            page.wait_for_timeout(2500)


def run_add_pages(spreadsheet_url, sheet_name='시트1'):
    creds = get_google_creds()
    gc = gspread.authorize(creds)
    worksheet = gc.open_by_url(spreadsheet_url).worksheet(sheet_name)

    rows = worksheet.get_all_records()

    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(
            'http://localhost:9222', timeout=60000
        )
        context = browser.contexts[0]
        page = context.new_page()

        for row_idx, row in enumerate(rows, start=2):
            if row.get('작업상태') == '완료':
                continue

            edit_url = row['사이트_편집_URL']
            page_title = str(row.get('생성할_페이지명', '')).strip()

            if not page_title:
                print(
                    f'[{row_idx-1}/{len(rows)}] 건너뜀:'
                    ' 생성할_페이지명이 비어 있습니다.'
                )
                continue

            print(
                f'[{row_idx-1}/{len(rows)}] 접속 중:'
                f" {row.get('사이트명', edit_url)} / 페이지: '{page_title}'"
            )
            page.goto(edit_url)

            target_scope = page
            page_tab = page.get_by_role('tab', name='페이지')

            try:
                page_tab.wait_for(state='visible', timeout=5000)
            except Exception:
                print(' -> 메인 화면에 없어 iframe 내부를 탐색합니다...')
                found_in_frame = False
                for frame in page.frames:
                    try:
                        frame_tab = frame.get_by_role('tab', name='페이지')
                        if frame_tab.is_visible():
                            target_scope = frame
                            page_tab = frame_tab
                            found_in_frame = True
                            print(" -> iframe 내부에서 '페이지' 탭을 찾았습니다.")
                            break
                    except Exception:
                        continue

                if not found_in_frame:
                    try:
                        page_tab.wait_for(state='visible', timeout=55000)
                    except Exception as e:
                        page.screenshot(path=f'error_row_{row_idx}.png')
                        print(
                            ' -> [에러] 요소를 찾지 못해'
                            f' error_row_{row_idx}.png 로 화면을 저장했습니다.'
                        )
                        raise e

            page_tab.click()
            page.wait_for_timeout(800)

            # 중복이면 게시하지 않고 바로 다음 행으로 이동
            if page_exists(target_scope, page_title):
                print(
                    f" -> [건너뜀/미게시] 이미 동일한 페이지('{page_title}')가"
                    ' 존재합니다.'
                )
                worksheet.update_cell(row_idx, 10, '완료(중복건너뜀)')
                continue

            # 새 페이지 생성
            new_page_btn = target_scope.get_by_label('새 페이지')
            new_page_btn.hover()
            new_page_btn.click()
            page.wait_for_timeout(500)

            page.keyboard.type(page_title)
            page.keyboard.press('Enter')
            page.wait_for_timeout(1500)

            # 새 페이지를 추가한 경우에만 게시 실행
            publish_site(target_scope, page)

            worksheet.update_cell(row_idx, 10, '완료')
            print(f" -> 완료 및 게시됨: '{page_title}'")

        print('모든 작업이 종료되었습니다.')


if __name__ == '__main__':
    SHEET_URL = (
        'https://docs.google.com/spreadsheets/d/1b_2NEOtFqvfVwTpu3zFEpxisYKLlInzw5rqtTw7ZSp8/edit?gid=0#gid=0'
    )
    run_add_pages(SHEET_URL, sheet_name='시트1')