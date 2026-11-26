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


def delete_home_embedded_docs(spreadsheet_url, sheet_name='시트1'):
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
            # 시트에 '삭제상태' 열이 있다면 중복 실행 방지 (없으면 무시하고 진행)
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
                            print(" -> iframe 내부에서 편집 화면을 찾았습니다.")
                            break
                    except Exception:
                        continue

                if not found_in_frame:
                    try:
                        page_tab.wait_for(state='visible', timeout=55000)
                    except Exception as e:
                        page.screenshot(path=f'error_delete_row_{row_idx}.png')
                        print(f' -> [에러] 화면 로드 실패: error_delete_row_{row_idx}.png 저장됨')
                        raise e

            # 기본으로 '홈' 페이지가 열리지만, 확실히 하기 위해 '홈' 페이지로 이동
            page_tab.click()
            page.wait_for_timeout(500)
            home_item = target_scope.get_by_text('홈', exact=True).first
            if home_item.is_visible():
                home_item.click()
                page.wait_for_timeout(1500)

            # [동작 A] 홈 본문에 삽입된 문서(타일 및 섹션) 삭제
            deleted_count = 0
            
            # 1단계: 본문 내 모든 임베드/드라이브/플레이스홀더 타일 탐색
            # Google Sites 편집기에서 삽입된 위젯/문서는 보통 role="listitem" 또는 data-type 속성을 가짐
            while True:
                # 본문 영역(헤더 제외) 내의 삽입된 콘텐츠 블록(타일) 찾기
                # 구글 드라이브/문서 위젯은 내부에 'drive' 또는 'docs' 아이콘/링크 또는 embed 컨테이너를 포함
                doc_blocks = target_scope.locator(
                    '[data-embed-type], [data-widget-type], div[jsaction*="select"]:has(iframe), div[role="region"] div[tabindex="0"]'
                )

                # 만약 위 선택자로 안 잡히면, 본문 첫 번째 섹션(헤더 다음 섹션)을 직접 타겟팅
                if doc_blocks.count() == 0:
                    # 페이지 본문의 섹션 목록 (보통 0번은 상단 헤더 배너, 1번부터 본문 섹션)
                    sections = target_scope.locator('section, div[data-section-id]')
                    if sections.count() > 1:
                        # 1번째 본문 섹션에 마우스를 올려 왼쪽 '섹션 삭제' 버튼 노출
                        first_body_section = sections.nth(1)
                        first_body_section.scroll_into_view_if_needed()
                        first_body_section.hover()
                        page.wait_for_timeout(500)

                        sec_del_btn = target_scope.locator(
                            '[aria-label="섹션 삭제"]:visible, [data-tooltip="섹션 삭제"]:visible'
                        ).first
                        if sec_del_btn.count() > 0:
                            sec_del_btn.click()
                            deleted_count += 1
                            print(f'   - 본문 섹션 통째로 삭제 ({deleted_count}개째)')
                            page.wait_for_timeout(1000)
                            continue
                    break

                # 타일이 잡힌 경우 클릭 후 상단 툴바의 휴지통('삭제' 또는 '타일 삭제') 클릭
                target_block = doc_blocks.first
                target_block.scroll_into_view_if_needed()
                target_block.click(force=True)
                page.wait_for_timeout(600)

                delete_btn = target_scope.locator(
                    '[aria-label="삭제"]:visible, [aria-label="타일 삭제"]:visible, [data-tooltip="삭제"]:visible, [data-tooltip="타일 삭제"]:visible'
                ).last

                if delete_btn.count() > 0:
                    delete_btn.click()
                    deleted_count += 1
                    print(f'   - 삽입된 블록 삭제 ({deleted_count}개째)')
                    page.wait_for_timeout(800)
                else:
                    break

                if deleted_count >= 10:
                    break

            """             # [동작 B] 게시 버튼 클릭 (변경사항 반영)
            page.keyboard.press('Escape')
            page.wait_for_timeout(2000)

            publish_btn = target_scope.get_by_role('button', name='게시', exact=True).first
            publish_btn.wait_for(state='visible', timeout=15000)

            # 비활성화 상태 해제 대기
            target_scope.locator(
                '[role="button"][aria-label="게시"]:not([aria-disabled="true"]), [role="button"]:has-text("게시"):not([aria-disabled="true"])'
            ).first.wait_for(state='visible', timeout=15000)

            publish_btn.click()
            page.wait_for_timeout(2000)

            # 게시 확인 팝업창 처리
            dialog = target_scope.locator('div[role="dialog"]:visible')
            if dialog.count() > 0:
                confirm_btn = dialog.get_by_role('button', name='게시', exact=True)
                if confirm_btn.count() > 0:
                    confirm_btn.first.wait_for(state='visible', timeout=10000)
                    confirm_btn.first.click()
                    page.wait_for_timeout(2500) """
            # [동작 B] 게시 버튼 클릭 (변경사항 반영)
            page.keyboard.press('Escape')
            page.wait_for_timeout(2000)

            publish_btn = target_scope.get_by_role('button', name='게시', exact=True).first
            publish_btn.wait_for(state='visible', timeout=15000)

            # 최대 5초간 버튼이 활성화될 때까지 대기하며 상태 확인
            for _ in range(10):
                if publish_btn.get_attribute('aria-disabled') != 'true':
                    break
                page.wait_for_timeout(500)

            # 여전히 비활성화('true') 상태라면 실제로 삭제/변경된 내용이 없는 것이므로 건너뜀
            if publish_btn.get_attribute('aria-disabled') == 'true':
                print(' -> 변경된 내용이 없어(게시 버튼 비활성화) 게시를 건너뜁니다.')
                continue

            publish_btn.click()
            page.wait_for_timeout(1500)

            # 게시 확인 팝업창 처리
            dialog = target_scope.locator('div[role="dialog"]:visible')
            if dialog.count() > 0:
                confirm_btn = dialog.get_by_role('button', name='게시', exact=True).first
                # 팝업 내부 버튼이 활성화될 때까지 최대 15초 대기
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

            # 시트에 결과 기록 (필요 시 주석 해제 후 열 번호 확인)
            # worksheet.update_cell(row_idx, 11, '삭제완료')
            print(f' -> 완료: 총 {deleted_count}개의 삽입 문서 삭제 및 게시 완료')


        print('모든 사이트의 홈 문서 삭제 작업이 종료되었습니다.')


if __name__ == '__main__':
    SHEET_URL = 'https://docs.google.com/spreadsheets/d/1QMmlggaUxIY8EE-aqqgMwCuvnPHZuP-Q14VltHtGVAQ/edit?gid=262350400#gid=262350400'
    delete_home_embedded_docs(SHEET_URL, sheet_name='시트1')