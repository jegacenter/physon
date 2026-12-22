import time
import pyautogui
import pygetwindow as gw

windows = [w for w in gw.getWindowsWithTitle('카카오톡') if w.title == '카카오톡']
if not windows:
    windows = gw.getWindowsWithTitle('카카오톡')

win = windows[0]
print("5초 안에 마우스 커서를 카카오톡 '돋보기 아이콘' 정중앙에 올려두세요...")
time.sleep(5)

mouse_x, mouse_y = pyautogui.position()
offset_x = mouse_x - win.left
offset_y = mouse_y - win.top

print(f"\n[측정 완료] 아래 숫자를 메인 코드에 입력하세요:")
print(f"SEARCH_OFFSET_X = {offset_x}")
print(f"SEARCH_OFFSET_Y = {offset_y}")