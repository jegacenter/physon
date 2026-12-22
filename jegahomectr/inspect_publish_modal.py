import sys
import traceback
import gspread
from playwright.sync_api import sync_playwright

from publishOnly import find_editor_scope, get_google_creds

SHEET_URL = (
    'https://docs.google.com/spreadsheets/d/'
    '1QMmlggaUxIY8EE-aqqgMwCuvnPHZuP-Q14VltHtGVAQ/edit'
    '?gid=262350400#gid=262350400'
)
SHEET_NAME = '시트1'
CDP_URL = 'http://127.0.0.1:9222'
MAX_TEST_COUNT = 2
VIEWPORT = {'width': 1440, 'height': 900}


def log(msg: str) -> None:
    print(msg, flush=True)


def iter_scopes(page, target_scope):
    """중복을 제거한 (스코프명, scope) 목록을 반환합니다."""
    scopes = [('target_scope', target_scope), ('main_page', page)]
    for idx, frame in enumerate(page.frames):
        scopes.append((f'frame[{idx}]:{frame.url[:60]}', frame))

    seen = set()
    unique = []
    for label, sc in scopes:
        key = id(sc)
        if key not in seen:
            seen.add(key)
            unique.append((label, sc))
    return unique


def dump_top_buttons(page, target_scope, row_idx: int) -> None:
    """상단 영역(y < 140)의 버튼/메뉴/아바타 좌표와 속성을 덤프합니다."""
    log(f' -> [좌표 덤프] 상단(y < 140) 버튼 목록 (row {row_idx}):')
    printed = 0
    for scope_name, sc in iter_scopes(page, target_scope):
        try:
            items = sc.locator('button, [role="button"], [role="menuitem"], a')
            count = items.count()
        except Exception:
            continue

        for i in range(count):
            el = items.nth(i)
            try:
                if not el.is_visible():
                    continue
                box = el.bounding_box()
                if not box or box['y'] > 140:
                    continue
                tag = el.evaluate('e => e.tagName.toLowerCase()')
                role = el.get_attribute('role') or ''
                aria = el.get_attribute('aria-label') or ''
                haspopup = el.get_attribute('aria-haspopup') or ''
                disabled = el.get_attribute('aria-disabled') or ''
                text = (el.inner_text() or '').strip().replace('\n', '/')
                log(
                    f'    [{scope_name} #{i}] <{tag}> '
                    f'x={box["x"]:.1f}, y={box["y"]:.1f}, '
                    f'w={box["width"]:.1f}, h={box["height"]:.1f} '
                    f'role="{role}" aria="{aria}" popup="{haspopup}" '
                    f'disabled="{disabled}" text="{text[:40]}"'
                )
                printed += 1
            except Exception:
                continue

    if printed == 0:
        log('    (상단 영역에서 보이는 버튼이 없습니다.)')


def find_publish_button(page, target_scope):
    """모든 스코프에서 실제 '게시' 버튼을 찾아 (스코프명, scope, locator)를 반환합니다."""
    for scope_name, sc in iter_scopes(page, target_scope):
        try:
            loc = sc.locator('[role="button"], button').filter(has_text='게시')
            for i in range(loc.count()):
                cand = loc.nth(i)
                if not cand.is_visible():
                    continue
                box = cand.bounding_box()
                if not box or box['y'] >= 140:
                    continue
                aria = cand.get_attribute('aria-label') or ''
                if '옵션' in aria or '설정' in aria:
                    continue
                text = (cand.inner_text() or '').strip()
                if text == '게시' or text.startswith('게시'):
                    return scope_name, sc, cand
        except Exception:
            continue
    return None, None, None


def find_publish_option_button(page, target_scope):
    """모든 스코프에서 '게시 옵션' 드롭다운 버튼을 찾습니다."""
    selectors = [
        '[role="button"][aria-label="게시 옵션"]',
        '[role="button"][aria-label*="게시 옵션"]',
        '[role="button"][aria-label*="Publish options"]',
    ]
    for scope_name, sc in iter_scopes(page, target_scope):
        for sel in selectors:
            try:
                loc = sc.locator(sel)
                for i in range(loc.count()):
                    cand = loc.nth(i)
                    if cand.is_visible():
                        box = cand.bounding_box()
                        if box and box['y'] < 140:
                            return scope_name, sc, cand
            except Exception:
                continue
    return None, None, None


def dump_menu_items(page, target_scope):
    """열려 있는 메뉴 항목 텍스트를 모든 스코프에서 수집합니다."""
    texts = []
    for scope_name, sc in iter_scopes(page, target_scope):
        try:
            items = sc.locator('[role="menuitem"], [role="option"], [role="menu"] [role="button"]')
            for i in range(items.count()):
                el = items.nth(i)
                if el.is_visible():
                    t = (el.inner_text() or '').strip().replace('\n', ' ')
                    if t:
                        texts.append(f'{scope_name}:{t}')
        except Exception:
            continue
    return texts


def dump_dialog_elements(page, target_scope, row_idx: int) -> None:
    """열린 모달(dialog)의 스크린샷과 내부 제어 요소를 출력합니다."""
    dialog_scope = None
    dialog = None
    for scope_name, sc in iter_scopes(page, target_scope):
        try:
            cand = sc.locator('div[role="dialog"]:visible').first
            if cand.count() > 0:
                dialog_scope = scope_name
                dialog = cand
                break
        except Exception:
            continue

    if not dialog:
        shot = f'debug_no_dialog_row_{row_idx}.png'
        page.screenshot(path=shot)
        log(f' -> [확인 필요] 모달 창을 찾지 못했습니다. ({shot})')
        return

    shot_path = f'modal_row_{row_idx}.png'
    dialog.screenshot(path=shot_path)
    log(f' -> 모달 스크린샷 저장 완료 ({dialog_scope}): {shot_path}')

    items = dialog.locator('button, [role="button"], [role="radio"], [role="checkbox"], input, a')
    count = items.count()
    log(f' -> 모달 내부 요소 ({count}개):')
    for i in range(count):
        el = items.nth(i)
        try:
            tag = el.evaluate('e => e.tagName.toLowerCase()')
            role = el.get_attribute('role') or ''
            aria = el.get_attribute('aria-label') or ''
            checked = el.get_attribute('aria-checked') or ''
            disabled = el.get_attribute('aria-disabled') or ''
            text = (el.inner_text() or '').strip().replace('\n', ' ')
            if aria or text or role in ('radio', 'checkbox'):
                log(
                    f'    [{i}] <{tag}> role="{role}" aria="{aria}" '
                    f'checked="{checked}" disabled="{disabled}" text="{text[:60]}"'
                )
        except Exception:
            continue


def inspect_publish_settings_modal(page, target_scope, row_idx: int, site_label: str) -> None:
    page.set_viewport_size(VIEWPORT)
    page.wait_for_timeout(400)
    log(f' -> 뷰포트 설정 완료: {VIEWPORT["width"]}x{VIEWPORT["height"]}')

    # 열린 팝업/계정 메뉴 닫기
    for _ in range(2):
        page.keyboard.press('Escape')
        page.wait_for_timeout(250)

    # '이름 로드 중' 대기
    for scope_name, sc in iter_scopes(page, target_scope):
        try:
            loading = sc.get_by_text('이름 로드 중', exact=False)
            if loading.count() > 0 and loading.first.is_visible():
                log(f' -> [{scope_name}] "이름 로드 중" 해제 대기 중...')
                loading.first.wait_for(state='detached', timeout=15000)
                break
        except Exception:
            pass

    dump_top_buttons(page, target_scope, row_idx)

    # 1) '게시 옵션' 드롭다운 직접 클릭 (폴백: '게시' 버튼 우측 12.5px)
    opt_scope, _, option_btn = find_publish_option_button(page, target_scope)
    if option_btn:
        box = option_btn.bounding_box()
        log(f' -> 게시 옵션 버튼 발견 ({opt_scope}): {box}')
        option_btn.click()
    else:
        pub_scope, _, publish_btn = find_publish_button(page, target_scope)
        if not publish_btn:
            shot = f'debug_no_publish_row_{row_idx}.png'
            page.screenshot(path=shot)
            log(f' -> [확인 필요] 상단 게시/게시 옵션 버튼을 찾지 못했습니다. ({shot})')
            return
        box = publish_btn.bounding_box()
        log(f' -> 게시 버튼 발견 ({pub_scope}): {box}')
        if not box:
            return
        click_x = box['x'] + box['width'] + 12.5
        click_y = box['y'] + box['height'] / 2
        log(f' -> 폴백 좌표 클릭: ({click_x:.1f}, {click_y:.1f})')
        page.mouse.click(click_x, click_y)

    page.wait_for_timeout(700)

    # 2) '게시 설정...' 메뉴 클릭 (말줄임표 포함 매칭)
    settings_item = None
    settings_scope = None
    for scope_name, sc in iter_scopes(page, target_scope):
        try:
            cand = sc.locator('[role="menuitem"], [role="option"]').filter(has_text='게시 설정').first
            if cand.count() > 0 and cand.is_visible():
                settings_item = cand
                settings_scope = scope_name
                break
        except Exception:
            continue

    if not settings_item:
        menu_texts = dump_menu_items(page, target_scope)
        log(f' -> 열린 메뉴 항목: {menu_texts}')
        shot = f'debug_no_menu_row_{row_idx}.png'
        page.screenshot(path=shot)
        log(f' -> [확인 필요] "게시 설정" 메뉴를 찾지 못했습니다. ({shot})')
        return

    item_text = (settings_item.inner_text() or '').strip().replace('\n', ' ')
    log(f' -> 메뉴 클릭 ({settings_scope}): {item_text}')
    settings_item.click()
    page.wait_for_timeout(1200)

    dump_dialog_elements(page, target_scope, row_idx)

    input(' -> 화면을 확인한 뒤 Enter를 누르면 다음 사이트로 넘어갑니다...')
    page.keyboard.press('Escape')
    page.wait_for_timeout(400)


def run_modal_inspect() -> None:
    log('Google 인증 및 시트 로드 시작...')
    creds = get_google_creds()
    gc = gspread.authorize(creds)
    worksheet = gc.open_by_url(SHEET_URL).worksheet(SHEET_NAME)
    rows = worksheet.get_all_records()
    log(f'총 {len(rows)}행 로드 완료 (최대 {MAX_TEST_COUNT}개 검증)')

    tested = 0
    with sync_playwright() as p:
        log(f'CDP 연결 시도: {CDP_URL}')
        browser = p.chromium.connect_over_cdp(CDP_URL)
        context = browser.contexts[0]
        page = context.new_page()

        for row_idx, row in enumerate(rows, start=2):
            if tested >= MAX_TEST_COUNT:
                break

            edit_url = str(row.get('사이트_편집_URL', '')).strip()
            if not edit_url:
                log(f'[행 {row_idx}] 사이트_편집_URL 비어 있음 - 건너뜀')
                continue

            site_label = str(row.get('사이트명', '')).strip() or edit_url
            log(f'\n[{tested + 1}/{MAX_TEST_COUNT}] 검증 중 (시트 {row_idx}행): {site_label}')
            log(f' -> 이동 URL: {edit_url}')

            try:
                page.goto(edit_url, wait_until='domcontentloaded', timeout=60000)
                target_scope = find_editor_scope(page, row_idx)
                inspect_publish_settings_modal(page, target_scope, row_idx, site_label)
                tested += 1
            except Exception:
                shot = f'error_inspect_row_{row_idx}.png'
                try:
                    page.screenshot(path=shot)
                    log(f' -> 예외 스크린샷 저장: {shot}')
                except Exception:
                    pass
                log(f' -> [예외 발생] 시트 {row_idx}행:')
                traceback.print_exc()
                sys.stdout.flush()


if __name__ == '__main__':
    try:
        run_modal_inspect()
    except Exception:
        traceback.print_exc()
        sys.stdout.flush()