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


def run_automation(spreadsheet_url, sheet_name='시트1'):
    # 1. 구글 스프레드시트 데이터 불러오기
    creds = get_google_creds()
    gc = gspread.authorize(creds)
    worksheet = gc.open_by_url(spreadsheet_url).worksheet(sheet_name)

    # 시트의 모든 데이터를 딕셔너리 리스트로 가져오기
    rows = worksheet.get_all_records()

    # 2. 디버깅 모드로 실행된 크롬 브라우저에 연결 (포트 9222)
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp('http://localhost:9222')
        context = browser.contexts[0]
        page = context.new_page()

        # 2행부터 실제 데이터 시작 (1행은 헤더)
        for row_idx, row in enumerate(rows, start=2):
            if row.get('작업상태') == '완료':
                continue

            edit_url = row['사이트_편집_URL']
            page_title = row['생성할_페이지명']

            # 시트에서 파일1 ~ 파일4까지 존재하는 항목만 리스트로 수집
            files_to_link = []
            for i in range(1, 5):
                f_name = str(row.get(f'파일{i}_이름', '')).strip()
                f_url = str(row.get(f'파일{i}_링크', '')).strip()
                if f_name and f_url:
                    files_to_link.append((f_name, f_url))

            print(
                f'[{row_idx-1}/{len(rows)}] 접속 중:'
                f" {row.get('사이트명', edit_url)}"
            )
            page.goto(edit_url)

            # 최신 Locator API (get_by_role) 및 iframe 내부 탐색 로직
            target_scope = page
            page_tab = page.get_by_role('tab', name='페이지')

            # 1. 메인 페이지에서 먼저 확인 (최대 5초 대기)
            try:
                page_tab.wait_for(state='visible', timeout=5000)
            except Exception:
                # 2. 메인에 없다면 모든 iframe 내부를 순회하며 탐색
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

                # iframe에서도 못 찾았다면 최종적으로 최대 55초 더 대기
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

            # [동작 A] '페이지' 탭 클릭 -> 새 페이지 생성
            page_tab.click()
            page.wait_for_timeout(500)

            new_page_btn = target_scope.get_by_label('새 페이지')
            new_page_btn.hover()
            new_page_btn.click()
            page.wait_for_timeout(500)

            page.keyboard.type(page_title)
            page.keyboard.press('Enter')
            page.wait_for_timeout(2000)

            # [동작 B] 본문에 텍스트 상자 추가 후 파일 링크 순차 삽입
            target_scope.get_by_role('tab', name='삽입').click()
            page.wait_for_timeout(500)
            target_scope.get_by_label('텍스트 상자').click()
            page.wait_for_timeout(800)

            for f_name, f_url in files_to_link:
                # 1. 파일 이름 입력
                page.keyboard.type(f_name, delay=30)
                page.wait_for_timeout(300)

                # 2. 한글 IME 조합 완료 후 한 줄 전체 선택
                page.keyboard.press('ArrowRight')
                page.keyboard.press('Shift+Home')
                page.wait_for_timeout(500)

                # 3. 화면에 실제로 보이는 '링크' 버튼 찾기 (가려진 요소 제외)
                link_btns = target_scope.locator(
                    '[aria-label="링크"]:visible, [aria-label="링크 삽입"]:visible, [data-tooltip*="링크"]:visible'
                )
                # 플로팅 툴바의 마지막(가장 최근 활성화된) 링크 버튼 클릭
                link_btn = link_btns.last
                link_btn.wait_for(state='visible', timeout=5000)
                link_btn.click()

                # 링크 입력창이 뜰 때까지 대기
                page.wait_for_timeout(800)

                # 4. URL 입력 및 '적용' 버튼 클릭 (모달 레이어 깔끔히 닫기)
                page.keyboard.type(f_url, delay=10)
                page.wait_for_timeout(400)

                apply_btn = target_scope.locator('button:has-text("적용"):visible')
                if apply_btn.count() > 0:
                    apply_btn.last.click()
                else:
                    page.keyboard.press('Enter')

                # 모달 레이어(llhEMd)가 완전히 사라질 때까지 충분히 대기
                page.wait_for_timeout(1000)

                # 5. 선택 해제 후 다음 줄로 이동
                #page.keyboard.press('ArrowRight')
                #page.keyboard.press('End')
                #page.keyboard.press('Enter')
                #page.wait_for_timeout(400)

                # 5. 링크 툴팁을 닫고 본문 텍스트 상자로 커서 복귀 후 줄바꿈
                page.keyboard.press('Escape')  # 열려 있는 링크 수정 팝업 닫기
                page.wait_for_timeout(200)

                # 현재 편집 중인 텍스트 상자(contenteditable) 내부를 클릭해 커서 포커스 확보
                editor = target_scope.locator('[contenteditable="true"]:visible').last
                editor.click()
                page.wait_for_timeout(200)

                page.keyboard.press('End')
                page.keyboard.press('Enter')
                page.wait_for_timeout(400)

                # [동작 C] 게시 버튼 클릭 (편집 포커스 해제 후 role="button" 탐색)
            page.keyboard.press('Escape')
            page.wait_for_timeout(2000)

            # 구글 사이트의 버튼은 <div role="button"> 구조이므로 get_by_role 사용
            publish_btn = target_scope.get_by_role('button', name='게시', exact=True).first
            publish_btn.wait_for(state='visible', timeout=15000)

            # 비활성화(aria-disabled="true") 상태가 풀릴 때까지 최대 15초 대기
            target_scope.locator(
                '[role="button"][aria-label="게시"]:not([aria-disabled="true"]), [role="button"]:has-text("게시"):not([aria-disabled="true"])'
            ).first.wait_for(state='visible', timeout=15000)

            publish_btn.click()
            page.wait_for_timeout(2000)

            # 게시 확인 팝업창 내부의 '게시' 버튼 처리
            dialog = target_scope.locator('div[role="dialog"]:visible')
            if dialog.count() > 0:
                confirm_btn = dialog.get_by_role('button', name='게시', exact=True)
                if confirm_btn.count() > 0:
                    confirm_btn.first.wait_for(state='visible', timeout=10000)
                    confirm_btn.first.click()
                    page.wait_for_timeout(2500)

            # 시트의 '작업상태' 열(10번째 열인 J열)에 '완료' 기록
            worksheet.update_cell(row_idx, 10, '완료')
            print(f' -> 완료 처리됨 ({len(files_to_link)}개 링크 삽입)')

        print('모든 작업이 종료되었습니다.')


if __name__ == '__main__':
    SHEET_URL = 'https://docs.google.com/spreadsheets/d/1QMmlggaUxIY8EE-aqqgMwCuvnPHZuP-Q14VltHtGVAQ/edit?gid=262350400#gid=262350400'
    run_automation(SHEET_URL, sheet_name='시트1')