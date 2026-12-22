import os
import time
import gspread
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

# 드라이브 및 스프레드시트 읽기/쓰기 권한
SCOPES = [
    'https://www.googleapis.com/auth/spreadsheets',
    'https://www.googleapis.com/auth/drive.readonly',
]

CDP_URL = 'http://127.0.0.1:9222'
CDP_TIMEOUT_MS = 30000


class CdpSessionManager:
    """CDP 연결 유지 및 끊김 시 자동 재연결을 담당합니다."""

    def __init__(self, cdp_url: str = CDP_URL, timeout_ms: int = CDP_TIMEOUT_MS):
        self.cdp_url = cdp_url
        self.timeout_ms = timeout_ms
        self._playwright = None
        self._browser = None

    def connect(self, retries: int = 3) -> None:
        self.close()
        last_err = None
        for attempt in range(1, retries + 1):
            try:
                self._playwright = sync_playwright().start()
                self._browser = self._playwright.chromium.connect_over_cdp(
                    self.cdp_url, timeout=self.timeout_ms
                )
                return
            except Exception as exc:
                last_err = exc
                print(f' -> [CDP 재연결 대기] 시도 {attempt}/{retries}: {exc}')
                self.close()
                time.sleep(1.5 * attempt)
        raise RuntimeError(f'CDP 재연결 실패 ({retries}회): {last_err}') from last_err

    def ensure_connected(self) -> None:
        if self._browser is None or not self._browser.is_connected():
            print(' -> [CDP] 연결 끊김 감지, 재연결을 시도합니다...')
            self.connect(retries=3)

    def open_page(self):
        self.ensure_connected()
        context = (
            self._browser.contexts[0]
            if self._browser.contexts
            else self._browser.new_context()
        )
        return context.new_page()

    def close(self) -> None:
        if self._browser is not None:
            try:
                self._browser.close()
            except Exception:
                pass
            self._browser = None
        if self._playwright is not None:
            try:
                self._playwright.stop()
            except Exception:
                pass
            self._playwright = None


def is_cdp_disconnect_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    disconnect_markers = (
        'target page, context or browser has been closed',
        'browser has been closed',
        'connection closed',
        'websocket',
        'cdp',
        'econnreset',
        'econnrefused',
        'broken pipe',
    )
    return isinstance(exc, (PlaywrightError, ConnectionError, OSError)) and any(
        marker in msg for marker in disconnect_markers
    )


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


def get_pages_panel_bounds(target_scope, page_tab):
    """'페이지' 탭의 실제 열(x)과 아래쪽(y)을 기준으로 패널 영역을 동적으로 구합니다."""
    tab_box = None
    try:
        tab_box = page_tab.bounding_box()
    except Exception:
        tab_box = None

    if tab_box:
        x_min = max(0.0, tab_box['x'] - 140.0)
        x_max = tab_box['x'] + tab_box['width'] + 160.0
        y_min = tab_box['y'] + tab_box['height']
        return x_min, y_min, x_max

    return 0.0, 90.0, 600.0


def _in_panel_x_y(box, bounds, max_w=460.0, max_h=100.0) -> bool:
    if not box:
        return False
    x_min, y_min, x_max = bounds
    if box['width'] < 24 or box['height'] < 16:
        return False
    if box['y'] < y_min:
        return False
    if (box['x'] + box['width']) < x_min or box['x'] > x_max:
        return False
    if box['width'] > max_w or box['height'] > max_h:
        return False
    return True


def resolve_row_container(page_item, bounds=None):
    """텍스트 노드(span/div)가 잡힌 경우 패널 범위 안의 실제 페이지 행 컨테이너로 올립니다."""
    candidates = [
        'xpath=ancestor-or-self::*[@role="treeitem" or @role="listitem"][1]',
        'xpath=ancestor-or-self::*[contains(@class,"row") or contains(@data-page-id,"")][1]',
    ]
    for xp in candidates:
        try:
            loc = page_item.locator(xp)
            if loc.count() > 0 and loc.first.is_visible():
                cand = loc.first
                if bounds is None or _in_panel_x_y(
                    cand.bounding_box(), bounds, max_w=520.0, max_h=120.0
                ):
                    return cand
        except Exception:
            continue

    try:
        parent = page_item.locator('xpath=..')
        if parent.count() > 0 and parent.first.is_visible():
            if bounds is None or _in_panel_x_y(
                parent.first.bounding_box(), bounds, max_w=520.0, max_h=120.0
            ):
                return parent.first
    except Exception:
        pass
    return page_item


def find_pages_panel_item_by_div(target_scope, page_title: str, bounds=None):
    """div 속성(aria-label, title, data-page-title)과 텍스트로 패널 내 항목을 찾습니다."""
    bounds = bounds or (0.0, 90.0, 600.0)

    for sel in (
        f'div[data-page-title="{page_title}"]',
        f'div[aria-label="{page_title}"]',
        f'div[aria-label*="{page_title}"]',
        f'div[title="{page_title}"]',
        f'div[data-tooltip="{page_title}"]',
    ):
        try:
            loc = target_scope.locator(sel)
            best = None
            best_area = None
            for i in range(loc.count()):
                el = loc.nth(i)
                if not el.is_visible():
                    continue
                box = el.bounding_box()
                if not _in_panel_x_y(box, bounds, max_w=560.0, max_h=140.0):
                    continue
                area = box['width'] * box['height']
                if best_area is None or area < best_area:
                    best_area = area
                    best = el
            if best is not None:
                return best
        except Exception:
            continue

    try:
        divs = target_scope.locator('div').filter(has_text=page_title)
        best = None
        best_area = None
        for i in range(divs.count()):
            el = divs.nth(i)
            if not el.is_visible():
                continue
            box = el.bounding_box()
            if not _in_panel_x_y(box, bounds, max_w=520.0, max_h=120.0):
                continue

            raw_txt = (el.inner_text() or '').strip()
            lines = [ln.strip() for ln in raw_txt.splitlines() if ln.strip()]
            if page_title not in lines and raw_txt != page_title:
                continue

            area = box['width'] * box['height']
            if best_area is None or area < best_area:
                best_area = area
                best = el
        return best
    except Exception:
        return None


def find_pages_panel_item_combined(target_scope, page_title: str, bounds=None):
    """div 속성/텍스트 탐색을 우선 사용하고, 실패 시 역할/텍스트 폴백으로 찾습니다."""
    bounds = bounds or (0.0, 90.0, 600.0)
    item = find_pages_panel_item_by_div(target_scope, page_title, bounds=bounds)
    if item is not None:
        return item

    best = None
    best_area = None
    for sel in ('[role="treeitem"]', '[role="listitem"]', 'div', 'span'):
        try:
            loc = target_scope.locator(sel).filter(has_text=page_title)
            for i in range(loc.count()):
                el = loc.nth(i)
                if not el.is_visible():
                    continue
                box = el.bounding_box()
                if not _in_panel_x_y(box, bounds, max_w=460.0, max_h=80.0):
                    continue
                lines = [
                    ln.strip()
                    for ln in (el.inner_text() or '').splitlines()
                    if ln.strip()
                ]
                if page_title not in lines:
                    continue
                area = box['width'] * box['height']
                if best_area is None or area < best_area:
                    best_area = area
                    best = el
        except Exception:
            continue
        if best is not None:
            return best

    return None


def find_more_button_in_container(row_el, bounds=None):
    """행 컨테이너 내부에서 점 세 개(더보기) 버튼을 찾습니다."""
    selectors = (
        'button[aria-label*="옵션"]',
        '[role="button"][aria-label*="옵션"]',
        'button[aria-label*="더보기"]',
        '[role="button"][aria-label*="더보기"]',
        'button[aria-label*="More"]',
        '[role="button"][aria-label*="More"]',
        'button[data-tooltip*="옵션"]',
        '[role="button"][data-tooltip*="옵션"]',
        'button[aria-haspopup="menu"]',
        '[role="button"][aria-haspopup="menu"]',
    )
    for sel in selectors:
        try:
            loc = row_el.locator(sel)
            for i in range(loc.count() - 1, -1, -1):
                cand = loc.nth(i)
                if not cand.is_visible():
                    continue
                if bounds is not None:
                    box = cand.bounding_box()
                    if not box or (box['x'] + box['width']) < bounds[0] or box['x'] > bounds[2]:
                        continue
                return cand
        except Exception:
            continue

    try:
        btns = row_el.locator('button, [role="button"]')
        for i in range(btns.count() - 1, -1, -1):
            cand = btns.nth(i)
            if not cand.is_visible():
                continue
            txt = (cand.inner_text() or '').strip()
            box = cand.bounding_box()
            if not txt and box and box['width'] <= 48:
                if bounds is None or (
                    (box['x'] + box['width']) >= bounds[0] and box['x'] <= bounds[2]
                ):
                    return cand
    except Exception:
        pass

    fallback_btn = row_el.locator(
        'xpath=ancestor::div[1]/..//*[(self::button or @role="button") '
        'and (@aria-haspopup="menu" or @aria-label="옵션 더보기" or @aria-label="더보기")]'
    ).first
    if fallback_btn.count() > 0:
        try:
            if fallback_btn.is_visible():
                return fallback_btn
        except Exception:
            pass

    return None


def hover_page_item_and_open_menu(
    page, target_scope, page_item, p_name: str, row_idx: int, bounds=None
) -> bool:
    """'게시판' 행에 커서를 올린 뒤 행 우측의 점 세 개 버튼을 찾아 클릭합니다."""
    row_el = resolve_row_container(page_item, bounds=bounds)
    try:
        row_el.scroll_into_view_if_needed(timeout=3000)
    except Exception:
        pass
    page.wait_for_timeout(150)

    row_box = row_el.bounding_box()
    item_box = page_item.bounding_box()
    if bounds is not None and not _in_panel_x_y(row_box, bounds, max_w=520.0, max_h=120.0):
        box = item_box
    else:
        box = row_box or item_box

    if not box:
        page.screenshot(path=f'debug_no_box_{p_name}_row_{row_idx}.png')
        return False

    mid_y = box['y'] + box['height'] / 2
    for ratio in (0.5, 0.85, 0.95):
        hx = box['x'] + box['width'] * ratio
        if bounds is not None:
            hx = min(max(hx, bounds[0] + 4), bounds[2] - 4)
        page.mouse.move(hx, mid_y, steps=4)
        page.wait_for_timeout(150)
        more_btn = find_more_button_in_container(row_el, bounds=bounds)
        if more_btn is not None and more_btn.is_visible():
            more_btn.click(force=True)
            return True

    click_x = box['x'] + box['width'] - 16
    if bounds is not None:
        click_x = min(max(click_x, bounds[0] + 8), bounds[2] - 8)
    page.mouse.move(click_x, mid_y, steps=3)
    page.mouse.click(click_x, mid_y)
    return True


def _process_single_site_row(
    cdp_mgr: CdpSessionManager,
    worksheet,
    row_idx: int,
    row: dict,
    total_rows: int,
    target_pages,
    status_col: int,
    hidden_names_col: int,
) -> None:
    edit_url = row['사이트_편집_URL']
    site_name = row.get('사이트명', edit_url)

    print(f'[{row_idx-1}/{total_rows}] 접속 중: {site_name}')
    page = cdp_mgr.open_page()

    try:
        page.goto(edit_url, wait_until='domcontentloaded', timeout=60000)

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
                    try:
                        page.screenshot(path=f'error_hide_page_row_{row_idx}.png')
                    except Exception:
                        pass
                    worksheet.update_cell(row_idx, status_col, '에러(로드실패)')
                    print(
                        f' -> [에러] 화면 로드 실패: '
                        f'error_hide_page_row_{row_idx}.png 저장됨'
                    )
                    raise e

        page_tab.click()
        try:
            target_scope.get_by_text('홈', exact=True).first.wait_for(
                state='visible', timeout=8000
            )
        except Exception:
            page.wait_for_timeout(1200)

        panel_bounds = get_pages_panel_bounds(target_scope, page_tab)
        print(
            f"   - 페이지 패널 범위: x=[{panel_bounds[0]:.1f}, {panel_bounds[2]:.1f}], "
            f"y>={panel_bounds[1]:.1f}"
        )

        pages_to_hide = target_pages
        if row.get('숨길_페이지'):
            pages_to_hide = [
                name.strip()
                for name in str(row['숨길_페이지']).split(',')
                if name.strip()
            ]

        hidden_page_names = []
        already_hidden_names = []

        if pages_to_hide:
            for p_name in pages_to_hide:
                page_item = find_pages_panel_item_combined(
                    target_scope, p_name, bounds=panel_bounds
                )
                if page_item is not None:
                    opened = hover_page_item_and_open_menu(
                        page,
                        target_scope,
                        page_item,
                        p_name,
                        row_idx,
                        bounds=panel_bounds,
                    )
                    if opened:
                        page.wait_for_timeout(450)

                        hide_menu = target_scope.locator(
                            '[role="menuitem"]:has-text("탐색 메뉴에서 숨기기"), '
                            '[role="menuitem"]:has-text("Hide from navigation")'
                        ).first
                        show_menu = target_scope.locator(
                            '[role="menuitem"]:has-text("탐색 메뉴에 표시"), '
                            '[role="menuitem"]:has-text("Show in navigation")'
                        ).first

                        if hide_menu.count() > 0 and hide_menu.is_visible():
                            hide_menu.click()
                            hidden_page_names.append(p_name)
                            print(
                                f"   - '{p_name}' 탐색 메뉴에서 숨기기 완료 "
                                f"({len(hidden_page_names)}개째)"
                            )
                            page.wait_for_timeout(800)
                        elif show_menu.count() > 0 and show_menu.is_visible():
                            already_hidden_names.append(p_name)
                            print(f"   - '{p_name}' 이미 숨겨진 상태입니다.")
                            page.keyboard.press('Escape')
                            page.wait_for_timeout(300)
                        else:
                            print(
                                f"   - '{p_name}' 메뉴에서 숨기기 항목을 찾지 못했습니다."
                            )
                            page.keyboard.press('Escape')
                            page.wait_for_timeout(300)
                else:
                    print(f"   - '{p_name}' 페이지를 찾지 못했습니다.")
        else:
            print(' -> 숨길 페이지(target_pages)가 지정되지 않아 건너뜁니다.')

        page.keyboard.press('Escape')
        page.wait_for_timeout(1500)

        hidden_names_str = ', '.join(hidden_page_names)

        if not hidden_page_names:
            if already_hidden_names:
                worksheet.update_cell(row_idx, status_col, '완료(이미숨김)')
                worksheet.update_cell(
                    row_idx, hidden_names_col, ', '.join(already_hidden_names)
                )
                print(' -> 이미 숨겨진 상태라 게시를 건너뛰고 시트에 기록했습니다.')
            else:
                worksheet.update_cell(row_idx, status_col, '완료(숨김대상없음)')
                worksheet.update_cell(row_idx, hidden_names_col, '없음')
                print(' -> 숨김 처리된 페이지가 없어 게시를 건너뛰고 시트에 기록했습니다.')
            return

        publish_btn = target_scope.get_by_role('button', name='게시', exact=True).first
        publish_btn.wait_for(state='visible', timeout=15000)

        for _ in range(10):
            if publish_btn.get_attribute('aria-disabled') != 'true':
                break
            page.wait_for_timeout(500)

        if publish_btn.get_attribute('aria-disabled') == 'true':
            worksheet.update_cell(row_idx, status_col, '완료(게시불필요)')
            worksheet.update_cell(row_idx, hidden_names_col, hidden_names_str)
            print(' -> 변경된 내용이 없어(게시 버튼 비활성화) 게시를 건너뜁니다.')
            return

        publish_btn.click()
        page.wait_for_timeout(1500)

        dialog = target_scope.locator('div[role="dialog"]:visible')
        if dialog.count() > 0:
            confirm_btn = dialog.get_by_role('button', name='게시', exact=True).first
            is_enabled = False
            for _ in range(30):
                if (
                    confirm_btn.is_visible()
                    and confirm_btn.get_attribute('aria-disabled') != 'true'
                ):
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

        worksheet.update_cell(row_idx, status_col, '완료')
        worksheet.update_cell(row_idx, hidden_names_col, hidden_names_str)
        print(f' -> 완료 및 시트 기록됨: [{hidden_names_str}]')
    finally:
        try:
            if not page.is_closed():
                page.close()
                print(' -> 탭 닫기 완료 (page.close)')
        except Exception:
            pass


def hide_site_pages(spreadsheet_url, sheet_name='시트1', target_pages=None):
    """
    Google Sites에서 지정한 페이지를 '탐색 메뉴에서 숨기기' 처리하고 게시한 뒤,
    숨김 처리된 페이지 이름과 완료 상태를 구글 스프레드시트에 기록합니다.
    """
    creds = get_google_creds()
    gc = gspread.authorize(creds)
    worksheet = gc.open_by_url(spreadsheet_url).worksheet(sheet_name)

    col_map = ensure_columns(worksheet, ['숨김상태', '숨김된_페이지'])
    status_col = col_map['숨김상태']
    hidden_names_col = col_map['숨김된_페이지']

    rows = worksheet.get_all_records()
    cdp_mgr = CdpSessionManager(cdp_url=CDP_URL, timeout_ms=CDP_TIMEOUT_MS)
    cdp_mgr.connect(retries=3)

    try:
        for row_idx, row in enumerate(rows, start=2):
            if row.get('숨김상태') == '완료':
                continue

            try:
                _process_single_site_row(
                    cdp_mgr=cdp_mgr,
                    worksheet=worksheet,
                    row_idx=row_idx,
                    row=row,
                    total_rows=len(rows),
                    target_pages=target_pages,
                    status_col=status_col,
                    hidden_names_col=hidden_names_col,
                )
            except Exception as exc:
                if is_cdp_disconnect_error(exc):
                    print(' -> [CDP 재시도] 연결 끊김으로 재연결 후 현재 행을 다시 실행합니다.')
                    cdp_mgr.connect(retries=3)
                    _process_single_site_row(
                        cdp_mgr=cdp_mgr,
                        worksheet=worksheet,
                        row_idx=row_idx,
                        row=row,
                        total_rows=len(rows),
                        target_pages=target_pages,
                        status_col=status_col,
                        hidden_names_col=hidden_names_col,
                    )
                else:
                    raise

        print('모든 사이트의 페이지 숨기기 작업이 종료되었습니다.')
    finally:
        cdp_mgr.close()


if __name__ == '__main__':
    SHEET_URL = (
        'https://docs.google.com/spreadsheets/d/'
        '1QMmlggaUxIY8EE-aqqgMwCuvnPHZuP-Q14VltHtGVAQ/edit?gid=262350400#gid=262350400'
    )
    hide_site_pages(SHEET_URL, sheet_name='시트1', target_pages=['게시판'])