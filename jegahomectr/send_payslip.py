import os
import time
import subprocess
from datetime import datetime
import pandas as pd
import pyperclip
import pyautogui
from pywinauto import Application, Desktop
from pywinauto.keyboard import send_keys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
EXCEL_PATH = os.path.join(BASE_DIR, "직원명단.xlsx")
PAYSLIP_FOLDER = os.path.join(BASE_DIR, "급여명세서")

pyautogui.FAILSAFE = True

def get_kakao_main():
    """KakaoTalk.exe 프로세스로 연결해 메인 창을 맨 앞으로 활성화"""
    try:
        app = Application(backend="uia").connect(path="KakaoTalk.exe")
    except Exception:
        raise Exception("카카오톡이 실행 중이지 않거나 VS Code를 관리자 권한으로 실행해야 합니다.")

    windows = app.windows(title="카카오톡")
    if not windows:
        windows = app.windows(class_name="EVA_Window_Dblclk")

    if not windows:
        raise Exception("카카오톡 메인 창이 화면에 없습니다. 트레이 아이콘을 더블클릭해 창을 띄워주세요.")

    win = max(windows, key=lambda w: w.rectangle().width() * w.rectangle().height())
    if win.is_minimized():
        win.restore()
    win.set_focus()
    time.sleep(0.6)
    return app, win

def safe_save_excel(df, path, retries=5, delay=1.0):
    for attempt in range(retries):
        try:
            df.to_excel(path, index=False)
            return True
        except PermissionError:
            if attempt < retries - 1:
                time.sleep(delay)
            else:
                raise

def send_kakao_file(kakao_name, keyword, file_path):
    app, main_win = get_kakao_main()
    rect = main_win.rectangle()

    # 1. 왼쪽 메뉴 맨 위 '친구 탭' 아이콘 클릭 (창 왼쪽 끝에서 +32px, 위에서 +45px)
    friend_tab_x = rect.left + 32
    friend_tab_y = rect.top + 45
    pyautogui.click(friend_tab_x, friend_tab_y)
    time.sleep(0.5)

    # 2. 상단 우측 '돋보기(검색)' 아이콘 클릭 (창 오른쪽 끝에서 -85px, 위에서 +32px)
    search_btn_x = rect.right - 120
    search_btn_y = rect.top + 35
    pyautogui.click(search_btn_x, search_btn_y)
    time.sleep(0.8)

    # 3. 기존 검색어 삭제 후 카톡 표시 이름 입력
    send_keys("^a{BACKSPACE}", pause=0.1)
    pyperclip.copy(kakao_name)
    send_keys("^v", pause=0.1)
    time.sleep(1.3)

    # 4. 검색된 첫 번째 친구 채팅방 열기
    send_keys("{ENTER}")
    time.sleep(1.3)

    # 5. 열린 채팅방 창이 실제로 존재하는지 검증
    chat_win = Desktop(backend="uia").window(title=kakao_name, found_index=0)
    if not chat_win.exists(timeout=3):
        raise Exception(f"'{kakao_name}' 채팅방이 열리지 않았습니다. 카톡 친구 이름을 확인하세요.")

    chat_win.set_focus()
    time.sleep(0.5)

    # 6. 파일 전송 단축키 (Ctrl + T)
    send_keys("^t")
    time.sleep(1.0)

    # 7. 파일 '열기' 대화상자 제어
    file_dlg = chat_win.child_window(title="열기", control_type="Window")
    if not file_dlg.exists(timeout=4):
        file_dlg = Desktop(backend="uia").window(title="열기", found_index=0)

    if not file_dlg.exists(timeout=2):
        raise Exception("파일 선택('열기') 창이 열리지 않았습니다.")

    edit_box = file_dlg.child_window(title="파일 이름(N):", control_type="Edit")
    edit_box.set_edit_text(file_path)
    time.sleep(0.5)
    file_dlg.child_window(title="열기(O)", control_type="Button").click()
    time.sleep(1.5)

    # 8. 안내 메시지 전송
    chat_win.set_focus()
    msg = f"{keyword} 선생님, 이번 달 급여명세서입니다. 확인 부탁드립니다."
    pyperclip.copy(msg)
    send_keys("^v", pause=0.1)
    time.sleep(0.4)
    send_keys("{ENTER}")
    time.sleep(0.8)

    # 9. 열린 채팅방 창만 정확히 닫기 (메인 톡 창 유지)
    chat_win.close()
    time.sleep(0.5)

def main():
    try:
        df = pd.read_excel(EXCEL_PATH, sheet_name=0)
    except PermissionError:
        print("[오류] '직원명단.xlsx' 파일이 열려 있습니다. 닫고 다시 실행해 주세요.")
        return

    if '발송결과' not in df.columns:
        df['발송결과'] = ""
    df['발송결과'] = df['발송결과'].astype(str).replace('nan', '')

    files = os.listdir(PAYSLIP_FOLDER)
    print("2초 후 발송을 시작합니다...")
    time.sleep(2)

    for idx, row in df.iterrows():
        if str(row.get('발송여부', '')).strip().upper() != 'Y':
            continue

        keyword = str(row['파일키워드']).strip()
        kakao_name = str(row['카톡표시이름']).strip()

        matched_files = [
            f for f in files
            if keyword in f and f.lower().endswith(('.pdf', '.jpg', '.png', '.xlsx'))
        ]

        if not matched_files:
            df.at[idx, '발송결과'] = "실패 (파일 없음)"
            safe_save_excel(df, EXCEL_PATH)
            continue

        target_file = os.path.join(PAYSLIP_FOLDER, matched_files[0])

        try:
            print(f"[전송중] {kakao_name} -> {matched_files[0]}")
            send_kakao_file(kakao_name, keyword, target_file)

            now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            df.at[idx, '발송결과'] = f"발송완료 ({now_str})"
            df.at[idx, '발송여부'] = "N"
            print(f"[성공] {kakao_name}")

        except Exception as e:
            df.at[idx, '발송결과'] = f"실패 ({e})"
            print(f"[실패] {kakao_name}: {e}")

        safe_save_excel(df, EXCEL_PATH)

    print("작업이 종료되었습니다.")

if __name__ == "__main__":
    main()