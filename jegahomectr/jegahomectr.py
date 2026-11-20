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

            # =========================================================================
            # [수정된 부분] 최신 Locator API (get_by_role) 및 iframe 내부 탐색 로직
            # =========================================================================
            target_scope = page  # 기본 탐색 영역은 메인 page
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

                # iframe에서도 못 찾았다면 최종적으로 최대 55초 더 대기 (에러 발생 시 스크린샷 저장)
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

            # [동작 A] '페이지' 탭 클릭 -> 새 페이지 생성 (target_scope 기준으로 실행)
            page_tab.click()
            page.wait_for_timeout(500)

            new_page_btn = target_scope.get_by_label('새 페이지')
            new_page_btn.hover()
            new_page_btn.click()
            page.wait_for_timeout(500)

            page.keyboard.type(page_title)
            page.keyboard.press('Enter')
            page.wait_for_timeout(1500)

            # [동작 B] 본문에 텍스트 상자 추가 후 3~4개 파일 링크 순차 삽입
            target_scope.get_by_role('tab', name='삽입').click()
            page.wait_for_timeout(500)
            target_scope.get_by_label('텍스트 상자').click()
            page.wait_for_timeout(800)
            # =========================================================================

            for f_name, f_url in files_to_link:
                # 파일 이름 입력
                page.keyboard.type(f_name)
                # 방금 입력한 한 줄만 선택 (Shift + Home)
                page.keyboard.press('Shift+Home')
                # 링크 삽입 단축키 (Ctrl + K)
                page.keyboard.press('Control+K')
                page.wait_for_timeout(400)

                page.keyboard.type(f_url)
                page.keyboard.press('Enter')
                page.wait_for_timeout(400)

                # 줄 끝으로 이동 후 엔터 쳐서 다음 파일 입력 준비
                page.keyboard.press('End')
                page.keyboard.press('Enter')

            # [동작 C] 게시 버튼 클릭
            target_scope.get_by_role('button', name='게시').first.click()
            page.wait_for_timeout(1500)

            confirm_btns = target_scope.locator('div[role="dialog"]').get_by_role(
                'button', name='게시'
            )
            if confirm_btns.count() > 0:
                confirm_btns.first.click()
                page.wait_for_timeout(2000)

            # 시트의 '작업상태' 열(예: 10번째 열인 J열)에 '완료' 기록
            # 실제 시트 열 위치에 맞게 숫자(10) 조정 필요
            worksheet.update_cell(row_idx, 10, '완료')
            print(f' -> 완료 처리됨 ({len(files_to_link)}개 링크 삽입)')

        print('모든 작업이 종료되었습니다.')


if __name__ == '__main__':
    # 60개 URL이 정리된 구글 스프레드시트 주소 입력
    SHEET_URL = 'https://docs.google.com/spreadsheets/d/1QMmlggaUxIY8EE-aqqgMwCuvnPHZuP-Q14VltHtGVAQ/edit?gid=262350400#gid=262350400'
    run_automation(SHEET_URL, sheet_name='시트1')