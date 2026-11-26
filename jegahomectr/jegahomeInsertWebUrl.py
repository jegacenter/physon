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


def run_embed_automation(spreadsheet_url, sheet_name='시트1'):
    # 1. 구글 스프레드시트 데이터 불러오기
    creds = get_google_creds()
    gc = gspread.authorize(creds)
    worksheet = gc.open_by_url(spreadsheet_url).worksheet(sheet_name)

    rows = worksheet.get_all_records()

    # 2. 디버깅 모드로 실행된 크롬 브라우저에 연결 (포트 9222)
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp('http://localhost:9222')
        context = browser.contexts[0]
        page = context.new_page()

        for row_idx, row in enumerate(rows, start=2):
            if row.get('작업상태') == '완료':
                continue

            edit_url = row['사이트_편집_URL']
            # 대상 페이지명 (시트에 '대상_페이지명' 또는 '생성할_페이지명'이 있으면 해당 페이지로 이동, 비어있으면 기본 '홈'에 삽입)
            target_page_name = str(
                row.get('대상_페이지명') or row.get('생성할_페이지명') or '홈'
            ).strip()

            # 시트에서 파일1_링크 ~ 파일4_링크까지 존재하는 URL만 수집
            urls_to_embed = []
            for i in range(1, 5):
                f_url = str(row.get(f'파일{i}_링크', '')).strip()
                if f_url:
                    urls_to_embed.append(f_url)

            if not urls_to_embed:
                print(f'[{row_idx-1}/{len(rows)}] 삽입할 URL이 없어 건너뜁니다.')
                continue

            print(
                f'[{row_idx-1}/{len(rows)}] 접속 중:'
                f" {row.get('사이트명', edit_url)} (대상 페이지: {target_page_name})"
            )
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
                            print(" -> iframe 내부에서 편집 화면을 찾았습니다.")
                            break
                    except Exception:
                        continue

                if not found_in_frame:
                    try:
                        page_tab.wait_for(state='visible', timeout=55000)
                    except Exception as e:
                        page.screenshot(path=f'error_embed_row_{row_idx}.png')
                        print(f' -> [에러] 화면 로드 실패: error_embed_row_{row_idx}.png 저장됨')
                        raise e

            # [동작 A] 대상 페이지로 이동 (기본 '홈' 또는 지정된 페이지명 클릭)
            page_tab.click()
            page.wait_for_timeout(600)

            target_page_item = target_scope.get_by_text(target_page_name, exact=True).first
            if target_page_item.is_visible():
                target_page_item.click()
                page.wait_for_timeout(1500)

            # [동작 B] 우측 '삽입' 탭 선택 -> '<> 삽입' 클릭 -> '웹에서 삽입' URL 입력 반복
            insert_tab = target_scope.get_by_role('tab', name='삽입')
            insert_tab.click()
            page.wait_for_timeout(600)

            for idx, embed_url in enumerate(urls_to_embed, start=1):
                print(f'   - [{idx}/{len(urls_to_embed)}] URL 삽입 중: {embed_url}')

                # 우측 패널의 '<> 삽입' 버튼 클릭 (상단 '삽입' 탭과 구분하기 위해 exact=True 및 마지막 요소 선택)
                embed_menu_btn = target_scope.locator(
                    '[role="button"]:has-text("삽입"):visible, [aria-label="삽입"]:visible'
                ).last
                embed_menu_btn.wait_for(state='visible', timeout=10000)
                embed_menu_btn.click()
                page.wait_for_timeout(1000)

                # '웹에서 삽입' 팝업창(dialog) 대기
                dialog = target_scope.locator('div[role="dialog"]:visible').last
                dialog.wait_for(state='visible', timeout=10000)

                # 팝업 내부의 URL 입력창(input[type="text"] 또는 aria-label="URL 입력") 찾기
                url_input = dialog.locator('input[type="text"], input:not([type="hidden"])').first
                url_input.wait_for(state='visible', timeout=5000)
                url_input.click()
                url_input.fill(embed_url)

                # 구글 사이트가 입력된 URL의 미리보기를 불러오고 우측 하단 '삽입' 버튼이 활성화될 때까지 대기
                page.wait_for_timeout(1500)

                confirm_insert_btn = dialog.get_by_role('button', name='삽입', exact=True).first
                # 버튼의 aria-disabled="true" 가 풀릴 때까지 최대 15초 대기
                is_ready = False
                for _ in range(30):
                    if (
                        confirm_insert_btn.is_visible()
                        and confirm_insert_btn.get_attribute('aria-disabled') != 'true'
                    ):
                        is_ready = True
                        break
                    page.wait_for_timeout(500)

                if is_ready:
                    confirm_insert_btn.click()
                    # 본문에 임베드 카드가 자리 잡을 때까지 충분히 대기
                    page.wait_for_timeout(2500)
                else:
                    print(f'   -> [경고] URL 미리보기 로드 실패로 삽입 버튼이 활성화되지 않았습니다: {embed_url}')
                    page.keyboard.press('Escape')
                    page.wait_for_timeout(500)

            # [동작 C] 게시 버튼 클릭 (변경사항 반영)
            page.keyboard.press('Escape')
            page.wait_for_timeout(2000)

            publish_btn = target_scope.get_by_role('button', name='게시', exact=True).first
            publish_btn.wait_for(state='visible', timeout=15000)

            for _ in range(10):
                if publish_btn.get_attribute('aria-disabled') != 'true':
                    break
                page.wait_for_timeout(500)

            if publish_btn.get_attribute('aria-disabled') == 'true':
                print(' -> 변경된 내용이 없어 게시를 건너뜁니다.')
                continue

            publish_btn.click()
            page.wait_for_timeout(1500)

            # 게시 확인 팝업창 처리
            pub_dialog = target_scope.locator('div[role="dialog"]:visible')
            if pub_dialog.count() > 0:
                confirm_pub_btn = pub_dialog.get_by_role('button', name='게시', exact=True).first
                is_pub_enabled = False
                for _ in range(30):
                    if (
                        confirm_pub_btn.is_visible()
                        and confirm_pub_btn.get_attribute('aria-disabled') != 'true'
                    ):
                        is_pub_enabled = True
                        break
                    page.wait_for_timeout(500)

                if is_pub_enabled:
                    confirm_pub_btn.click()
                    page.wait_for_timeout(2500)
                else:
                    print(' -> 게시할 변경사항이 없어 팝업을 닫습니다.')
                    page.keyboard.press('Escape')
                    page.wait_for_timeout(500)

            # 시트의 '작업상태' 열(10번째 열인 J열)에 '완료' 기록
            worksheet.update_cell(row_idx, 10, '완료')
            print(f' -> 완료 처리됨 ({len(urls_to_embed)}개 웹 링크 삽입 및 게시 완료)')

        print('모든 작업이 종료되었습니다.')


if __name__ == '__main__':
    SHEET_URL = 'https://docs.google.com/spreadsheets/d/1QMmlggaUxIY8EE-aqqgMwCuvnPHZuP-Q14VltHtGVAQ/edit?gid=262350400#gid=262350400'
    run_embed_automation(SHEET_URL, sheet_name='시트1')