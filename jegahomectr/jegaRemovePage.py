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


def ensure_columns(worksheet, column_names):
    """
    스프레드시트 1행(헤더)에 지정된 열 이름이 있는지 확인하고,
    없으면 맨 끝에 자동으로 추가한 뒤 {열이름: 열번호(1-based)} 딕셔너리를 반환합니다.
    """
    headers = worksheet.row_values(1)
    col_map = {}

    for name in column_names:
        if name in headers:
            col_map[name] = headers.index(name) + 1
        else:
            new_col_idx = len(headers) + 1
            worksheet.update_cell(1, new_col_idx, name)
            headers.append(name)
            col_map[name] = new_col_idx
            print(f" -> 시트에 '{name}' 열을 자동으로 추가했습니다. ({new_col_idx}열)")

    return col_map


def delete_site_pages(spreadsheet_url, sheet_name='시트1', target_pages=None):
    """
    Google Sites에서 지정한 페이지만 삭제하고 게시한 뒤,
    삭제된 페이지 이름과 완료 상태를 구글 스프레드시트에 기록합니다.
    """
    # 1. 구글 스프레드시트 데이터 불러오기
    creds = get_google_creds()
    gc = gspread.authorize(creds)
    worksheet = gc.open_by_url(spreadsheet_url).worksheet(sheet_name)

    # 기록용 열 확보 (없으면 자동 생성)
    col_map = ensure_columns(worksheet, ['삭제상태', '삭제된_페이지'])
    status_col = col_map['삭제상태']
    deleted_names_col = col_map['삭제된_페이지']

    rows = worksheet.get_all_records()

    # 2. 디버깅 모드로 실행된 크롬 브라우저에 연결 (포트 9222)
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp('http://localhost:9222')
        context = browser.contexts[0]
        page = context.new_page()

        for row_idx, row in enumerate(rows, start=2):
            if row.get('삭제상태') == '완료':
                continue

            edit_url = row['사이트_편집_URL']
            site_name = row.get('사이트명', edit_url)

            print(f'[{row_idx-1}/{len(rows)}] 접속 중: {site_name}')
            page.goto(edit_url)

            # 1. 편집 화면 로드 대기 (메인 또는 iframe 탐색)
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
                            print(' -> iframe 내부에서 편집 화면을 찾았습니다.')
                            break
                    except Exception:
                        continue

                if not found_in_frame:
                    try:
                        page_tab.wait_for(state='visible', timeout=55000)
                    except Exception as e:
                        page.screenshot(path=f'error_delete_page_row_{row_idx}.png')
                        worksheet.update_cell(row_idx, status_col, '에러(로드실패)')
                        print(f' -> [에러] 화면 로드 실패: error_delete_page_row_{row_idx}.png 저장됨')
                        raise e

            # 2. '페이지' 탭 클릭
            page_tab.click()
            page.wait_for_timeout(1000)

            # 삭제할 페이지 목록 결정 (시트에 '삭제할_페이지' 열이 있으면 우선 사용)
            pages_to_delete = target_pages
            if row.get('삭제할_페이지'):
                pages_to_delete = [
                    name.strip() for name in str(row['삭제할_페이지']).split(',') if name.strip()
                ]

            deleted_page_names = []

            # [동작 A] 페이지 삭제 루프
            if pages_to_delete:
                # 1) 지정된 이름의 페이지만 삭제
                for p_name in pages_to_delete:
                    if p_name == '홈':
                        print("   - '홈' 페이지는 삭제할 수 없어 건너뜁니다.")
                        continue

                    page_item = target_scope.get_by_text(p_name, exact=True).first
                    if page_item.count() > 0 and page_item.is_visible():
                        page_item.hover()
                        page.wait_for_timeout(400)

                        more_btn = page_item.locator(
                            'xpath=ancestor::*[self::div or self::li][@role="treeitem" or @role="listitem"][1]//button[@aria-label="옵션 더보기" or @aria-label="더보기" or @aria-haspopup="menu"] | '
                            'xpath=ancestor::div[1]/..//*[(@role="button" or self::button) and (@aria-haspopup="menu" or @aria-label="옵션 더보기" or @aria-label="더보기")]'
                        ).first

                        if more_btn.count() > 0 and more_btn.is_visible():
                            more_btn.click()
                            page.wait_for_timeout(400)

                            del_menu = target_scope.locator(
                                '[role="menuitem"]:has-text("삭제")'
                            ).first
                            if del_menu.count() > 0 and del_menu.is_visible():
                                del_menu.click()
                                deleted_page_names.append(p_name)
                                print(f"   - '{p_name}' 페이지 삭제 완료 ({len(deleted_page_names)}개째)")
                                page.wait_for_timeout(800)
                            else:
                                page.keyboard.press('Escape')
                    else:
                        print(f"   - '{p_name}' 페이지를 찾지 못했습니다.")
            else:
                # 2) target_pages가 없을 경우 '홈'을 제외한 모든 페이지 삭제
                while True:
                    tree_items = target_scope.locator('[role="treeitem"], [role="listitem"]')
                    found_target = False

                    for i in range(tree_items.count()):
                        item = tree_items.nth(i)
                        text = item.inner_text().strip()
                        if not text or text == '홈':
                            continue

                        item.hover()
                        page.wait_for_timeout(400)

                        more_btn = item.locator(
                            'button[aria-haspopup="menu"], [role="button"][aria-haspopup="menu"], [aria-label*="옵션"], [aria-label*="더보기"]'
                        ).first
                        if more_btn.count() > 0 and more_btn.is_visible():
                            more_btn.click()
                            page.wait_for_timeout(400)

                            del_menu = target_scope.locator(
                                '[role="menuitem"]:has-text("삭제")'
                            ).first
                            if del_menu.count() > 0 and del_menu.is_visible():
                                del_menu.click()
                                deleted_page_names.append(text)
                                found_target = True
                                print(f"   - '{text}' 페이지 삭제 완료 ({len(deleted_page_names)}개째)")
                                page.wait_for_timeout(800)
                                break
                            else:
                                page.keyboard.press('Escape')

                    if not found_target:
                        break

            # [동작 B] 게시 버튼 클릭 (변경사항 반영) 및 시트 기록
            page.keyboard.press('Escape')
            page.wait_for_timeout(1500)

            deleted_names_str = ', '.join(deleted_page_names)

            if not deleted_page_names:
                worksheet.update_cell(row_idx, status_col, '완료(삭제대상없음)')
                worksheet.update_cell(row_idx, deleted_names_col, '없음')
                print(' -> 삭제된 페이지가 없어 게시를 건너뛰고 시트에 기록했습니다.')
                continue

            publish_btn = target_scope.get_by_role('button', name='게시', exact=True).first
            publish_btn.wait_for(state='visible', timeout=15000)

            for _ in range(10):
                if publish_btn.get_attribute('aria-disabled') != 'true':
                    break
                page.wait_for_timeout(500)

            if publish_btn.get_attribute('aria-disabled') == 'true':
                worksheet.update_cell(row_idx, status_col, '완료(게시불필요)')
                worksheet.update_cell(row_idx, deleted_names_col, deleted_names_str)
                print(' -> 변경된 내용이 없어(게시 버튼 비활성화) 게시를 건너뜁니다.')
                continue

            publish_btn.click()
            page.wait_for_timeout(1500)

            # 게시 확인 팝업창 처리
            dialog = target_scope.locator('div[role="dialog"]:visible')
            if dialog.count() > 0:
                confirm_btn = dialog.get_by_role('button', name='게시', exact=True).first
                is_enabled = False
                for _ in range(30):
                    if confirm_btn.is_visible() and confirm_btn.get_attribute('aria-disabled') != 'true':
                        is_enabled = True
                        break
                    page.wait_for_timeout(500)

                if is_enabled:
                    confirm_btn.click()
                    page.wait_for_timeout(2500)
                else:
                    print(' -> 게시할 변경사항이 없어 팝업을 닫습니다.')
                    page.keyboard.press('Escape')
                    page.wait_for_timeout(500)

            # 시트에 완료 상태 및 삭제된 페이지명 기록
            worksheet.update_cell(row_idx, status_col, '완료')
            worksheet.update_cell(row_idx, deleted_names_col, deleted_names_str)
            print(f' -> 완료 및 시트 기록됨: [{deleted_names_str}]')

        print('모든 사이트의 페이지 삭제 작업이 종료되었습니다.')


if __name__ == '__main__':
    SHEET_URL = 'https://docs.google.com/spreadsheets/d/1NjAnSOXgsNAZAhkr9DytrioLbFmTuzzHIS2NJwlb0M0/edit?gid=0#gid=0'

    # 사용법 1: '홈'을 제외한 모든 페이지 삭제
    #delete_site_pages(SHEET_URL, sheet_name='시트1', target_pages=None)

    # 사용법 2: 특정 페이지들만 지정해서 삭제하고 싶을 때
    #delete_site_pages(SHEET_URL, sheet_name='시트1', target_pages=['공지사항', '자료실'])
    delete_site_pages(SHEET_URL, sheet_name='시트1', target_pages=['홈'])