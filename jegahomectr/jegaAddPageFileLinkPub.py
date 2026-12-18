import os
import re
import subprocess
import time
import urllib.error
import urllib.request
from urllib.parse import unquote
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

CDP_HOST = '127.0.0.1'
CDP_PORT = 9222
CDP_URL = f'http://{CDP_HOST}:{CDP_PORT}'
CHROME_PATHS = [
    r'C:\Program Files\Google\Chrome\Application\chrome.exe',
    r'C:\Program Files (x86)\Google\Chrome\Application\chrome.exe',
]
PROFILE_DIR = r'C:\chrome-cdp-profile'

# 생략 정책 플래그
# - False(기본): 사이트/트리에 이미 존재할 때만 페이지 생성 생략(기존 페이지에 파일 링크 삽입은 진행)
# - True: 시트 칸에 값이 '있기만 해도' 해당 단계 생략
SKIP_IF_PAGE_TITLE_PRESENT = False
SKIP_IF_FILE_NAME_PRESENT = False

HOME_ALIASES = {'홈', 'home', '홈페이지', '홈 페이지', '메인'}

EXPECTED_HEADERS = [
    '사이트명',
    '사이트_편집_URL',
    '생성할_페이지명',
    '파일1_이름',
    '파일1_링크',
]
PROMPT_NOISE_PATTERN = re.compile(
    r'(PS [A-Z]:\\|jegaAddPageFileLinkPub\.py|^python$)', re.I
)


def _normalize_text(text) -> str:
    return re.sub(r'\s+', ' ', str(text or '')).strip()


def _norm_attr(text) -> str:
    return re.sub(r'\s+', ' ', unquote(str(text or ''))).strip().lower()


def _extract_slug(href: str) -> str:
    if not href:
        return ''
    clean = href.split('?')[0].split('#')[0].rstrip('/')
    return _norm_attr(clean.split('/')[-1]) if clean else ''


def is_home_title(page_title: str) -> bool:
    return _normalize_text(page_title).lower() in HOME_ALIASES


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
        with open('token.json', 'w', encoding='utf-8') as token:
            token.write(creds.to_json())
    return creds


def is_cdp_ready(cdp_url=CDP_URL, timeout=1.5):
    try:
        with urllib.request.urlopen(f'{cdp_url}/json/version', timeout=timeout) as resp:
            return resp.status == 200
    except (urllib.error.URLError, TimeoutError, OSError):
        return False


def ensure_chrome_cdp(port=CDP_PORT, profile_dir=PROFILE_DIR, wait_seconds=15.0):
    """9222 CDP가 열려 있으면 그대로 사용하고, 닫혀 있으면 전용 프로필로 Chrome 실행(종료 시 유지)."""
    if is_cdp_ready(f'http://{CDP_HOST}:{port}'):
        print(f'[CDP] 기존 Chrome 세션({CDP_HOST}:{port})에 연결합니다.')
        return

    chrome_exe = next((p for p in CHROME_PATHS if os.path.exists(p)), None)
    if not chrome_exe:
        raise RuntimeError('Chrome 실행 파일(chrome.exe)을 찾을 수 없습니다.')

    os.makedirs(profile_dir, exist_ok=True)
    print(f'[CDP] 포트 {port}가 닫혀 있어 전용 프로필로 Chrome을 실행합니다...')
    subprocess.Popen(
        [
            chrome_exe,
            f'--remote-debugging-port={port}',
            f'--user-data-dir={profile_dir}',
            '--no-first-run',
            '--no-default-browser-check',
            'https://sites.google.com',
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0),
    )

    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        if is_cdp_ready(f'http://{CDP_HOST}:{port}'):
            print(f'[CDP] Chrome 준비 완료 ({CDP_HOST}:{port})')
            return
        time.sleep(0.3)

    raise TimeoutError(f'포트 {port}에서 CDP 응답이 시간 초과되었습니다.')


def connect_cdp_with_retry(playwright, cdp_url=CDP_URL, retries=5):
    ensure_chrome_cdp()
    last_err = None
    for attempt in range(1, retries + 1):
        try:
            return playwright.chromium.connect_over_cdp(cdp_url, timeout=60000)
        except Exception as exc:
            last_err = exc
            time.sleep(0.7 * attempt)
    raise RuntimeError(f'CDP 연결 실패 ({retries}회 재시도): {last_err}')


def validate_and_get_headers(worksheet):
    """A1 헤더('사이트명')가 프롬프트 등으로 덮어써졌으면 자동 복구하고 열 매핑 반환."""
    row1 = worksheet.row_values(1)
    if not row1:
        raise ValueError('시트 1행(헤더)이 비어 있습니다.')

    a1 = row1[0].strip()
    if not a1 or PROMPT_NOISE_PATTERN.search(a1):
        print(f"[시트보호] A1 셀 오염 감지('{a1}') -> '사이트명'으로 복구합니다.")
        worksheet.update_cell(1, 1, '사이트명')
        row1[0] = '사이트명'

    header_map = {name.strip(): idx + 1 for idx, name in enumerate(row1) if name.strip()}
    missing = [h for h in EXPECTED_HEADERS if h not in header_map]
    if missing:
        raise ValueError(f'필수 헤더 누락: {missing} (현재 1행: {row1})')

    return header_map


def find_editor_scope(page, timeout_ms=60000):
    """Google Sites 편집기 '페이지' 탭이 있는 scope(메인 page 또는 iframe) 반환."""
    page_tab = page.get_by_role('tab', name='페이지')
    try:
        page_tab.wait_for(state='visible', timeout=5000)
        return page, page_tab
    except Exception:
        print(' -> 메인 화면에 없어 iframe 내부를 탐색합니다...')

    for frame in page.frames:
        try:
            frame_tab = frame.get_by_role('tab', name='페이지')
            if frame_tab.is_visible():
                print(" -> iframe 내부에서 '페이지' 탭을 찾았습니다.")
                return frame, frame_tab
        except Exception:
            continue

    page_tab.wait_for(state='visible', timeout=timeout_ms)
    return page, page_tab


def _iter_candidate_scopes(target_scope, page):
    scopes = [target_scope]
    if page is not None and page not in scopes:
        scopes.append(page)
        for frame in page.frames:
            if frame not in scopes:
                scopes.append(frame)
    return scopes


def expand_collapsed_page_tree(target_scope, page=None, max_clicks=15):
    """접힌 하위 페이지 트리 노드를 펼쳐 중첩된 페이지까지 노출."""
    clicked = 0
    for sc in _iter_candidate_scopes(target_scope, page):
        toggles = sc.locator(
            '[role="treeitem"][aria-expanded="false"], '
            'button[aria-expanded="false"][aria-label*="페이지"], '
            '[aria-label*="펼치기"], [aria-label*="Expand"]'
        )
        try:
            count = min(toggles.count(), 25)
        except Exception:
            continue

        for i in range(count):
            if clicked >= max_clicks:
                break
            btn = toggles.nth(i)
            try:
                if btn.is_visible():
                    btn.click(timeout=1500)
                    clicked += 1
                    if page is not None:
                        page.wait_for_timeout(200)
            except Exception:
                continue

    if clicked > 0 and page is not None:
        page.wait_for_timeout(500)


def page_exists_by_attr(target_scope, page_title, page=None):
    """
    페이지 속성 이름(aria-label, title, data-*, href 슬러그) 기준으로 동일 페이지 존재 여부 확인.
    반환: (exists: bool, matched_locator)
    """
    target = _norm_attr(page_title)
    if not target:
        return False, None

    attr_names = (
        'aria-label',
        'title',
        'data-page-title',
        'data-page-name',
        'data-name',
        'data-label',
        'name',
    )

    for sc in _iter_candidate_scopes(target_scope, page):
        for attr in ('aria-label', 'title', 'data-page-title', 'data-name'):
            try:
                loc = sc.locator(
                    f'[role="treeitem"][{attr}], [role="listitem"][{attr}], a[{attr}]'
                )
                count = min(loc.count(), 120)
                for i in range(count):
                    el = loc.nth(i)
                    if not el.is_visible():
                        continue
                    val = _norm_attr(el.get_attribute(attr))
                    if val == target or val.startswith(f'{target} '):
                        return True, el
            except Exception:
                continue

        containers = sc.locator(
            '[role="tree"], [role="tabpanel"], aside, [aria-label*="페이지"], '
            '[role="list"], [data-testid], div[class*="tree"], nav'
        )
        try:
            c_count = min(containers.count(), 16)
        except Exception:
            c_count = 0

        for c_idx in range(c_count):
            container = containers.nth(c_idx)
            try:
                if not container.is_visible():
                    continue
                nodes = container.locator(
                    '[role="treeitem"], [role="listitem"], li, a, button'
                )
                n_count = min(nodes.count(), 200)
                for i in range(n_count):
                    node = nodes.nth(i)
                    if not node.is_visible():
                        continue

                    candidates = {
                        _norm_attr(node.get_attribute(a)) for a in attr_names
                    }
                    href_slug = _extract_slug(node.get_attribute('href'))
                    if href_slug:
                        candidates.add(href_slug)
                    lines = [
                        _norm_attr(line)
                        for line in (node.inner_text() or '').splitlines()
                        if _norm_attr(line)
                    ]
                    if lines:
                        candidates.add(lines[0])

                    candidates.discard('')
                    if target in candidates:
                        return True, node
            except Exception:
                continue

    return False, None


def page_exists_by_attr_or_label(target_scope, page_title, page=None):
    """속성 기반 판별 후, 페이지 패널 내 실제 화면 텍스트(span/div/a)까지 직접 검사."""
    exists, loc = page_exists_by_attr(target_scope, page_title, page=page)
    if exists:
        return True, loc

    target = _normalize_text(page_title)
    if not target:
        return False, None

    for sc in _iter_candidate_scopes(target_scope, page):
        # 1) 가장 확실한 방법: 정확히 일치하는 텍스트 요소 탐색
        exact_loc = sc.get_by_text(target, exact=True)
        try:
            count = exact_loc.count()
        except Exception:
            count = 0

        for i in range(count):
            el = exact_loc.nth(i)
            try:
                if not el.is_visible():
                    continue
                # 상단 네비게이션이나 본문 제목이 아닌 우측 페이지 패널 내부인지 확인
                box = el.bounding_box()
                if box and box['x'] > 600:  # 우측 사이드바 영역(보통 화면 오른쪽)
                    print(f" -> [진단] 우측 패널에서 '{target}' 텍스트 직접 발견! (x={int(box['x'])})")
                    return True, el
            except Exception:
                continue

        # 2) 위치 조건 없이 보이는 텍스트만 다시 체크(최후의 보루)
        for i in range(count):
            el = exact_loc.nth(i)
            try:
                if el.is_visible():
                    print(f" -> [진단] 화면에서 '{target}' 텍스트 발견(위치 무관)")
                    return True, el
            except Exception:
                continue

    print(f" -> [진단] '{target}' 텍스트를 전혀 찾지 못함")
    return False, None


def select_existing_page(matched_locator, page):
    """기존 페이지를 클릭해 편집 대상으로 선택."""
    if matched_locator is None:
        return
    try:
        matched_locator.scroll_into_view_if_needed(timeout=3000)
        matched_locator.click(timeout=5000)
        page.wait_for_timeout(1200)
    except Exception as exc:
        print(f' -> [경고] 기존 페이지 선택 중 오류(계속 진행): {exc}')


def select_home_first_result(target_scope, page, page_title='홈'):
    """'홈'일 때 페이지 검색/목록의 첫 번째 결과를 선택해 편집 대상으로 맞춤."""
    scopes = _iter_candidate_scopes(target_scope, page)

    for sc in scopes:
        search_box = sc.locator(
            'input[type="search"], '
            'input[aria-label*="검색"], '
            'input[placeholder*="검색"], '
            'input[aria-label*="Search"]'
        ).first
        try:
            if search_box.count() > 0 and search_box.is_visible():
                search_box.click(timeout=2000)
                search_box.fill(page_title)
                page.wait_for_timeout(600)

                first_item = sc.locator(
                    '[role="treeitem"], [role="option"], [role="listitem"]'
                ).first
                if first_item.count() > 0 and first_item.is_visible():
                    first_item.click(timeout=4000)
                    page.wait_for_timeout(1000)
                    print(' -> [홈검색] 페이지 검색 첫 번째 결과를 선택했습니다.')
                    return True
        except Exception:
            continue

    for sc in scopes:
        candidates = sc.locator('[role="treeitem"], [role="listitem"]')
        try:
            for i in range(min(candidates.count(), 10)):
                item = candidates.nth(i)
                if not item.is_visible():
                    continue
                label = _norm_attr(item.get_attribute('aria-label'))
                lines = [
                    _norm_attr(line)
                    for line in (item.inner_text() or '').splitlines()
                    if _norm_attr(line)
                ]
                first_line = lines[0] if lines else ''
                if '홈' in (label, first_line) or 'home' in (label, first_line):
                    item.click(timeout=4000)
                    page.wait_for_timeout(1000)
                    print(" -> [홈목록] 페이지 목록 첫 번째 '홈' 항목을 선택했습니다.")
                    return True
        except Exception:
            continue

    print(' -> [홈유지] 별도 선택 없이 현재 열린 홈 화면에 바로 삽입합니다.')
    return False


def file_exists_in_scope(target_scope, file_name):
    """현재 페이지/편집 영역에 동일한 파일명 텍스트나 임베드 제목이 이미 있는지 확인."""
    name = _normalize_text(file_name)
    if not name:
        return False

    try:
        frame_loc = target_scope.locator(
            f'iframe[title*="{name}"], [aria-label*="{name}"]'
        )
        if frame_loc.count() > 0 and frame_loc.first.is_visible():
            return True
    except Exception:
        pass

    try:
        loc = target_scope.get_by_text(name, exact=False)
        for i in range(min(loc.count(), 10)):
            if loc.nth(i).is_visible():
                return True
    except Exception:
        pass

    return False


def create_new_page(target_scope, page, page_title, timeout_ms=10000):
    """'페이지' 탭 패널에서 새 페이지를 생성하고 이름 입력/확정."""
    new_page_btn = target_scope.locator(
        '[aria-label="새 페이지"], '
        '[aria-label*="페이지 추가"], '
        '[data-tooltip*="새 페이지"], '
        'button:has-text("새 페이지")'
    ).first
    new_page_btn.wait_for(state='visible', timeout=timeout_ms)
    new_page_btn.hover()
    new_page_btn.click()
    page.wait_for_timeout(800)

    dialog = target_scope.locator('div[role="dialog"]:visible').last
    if dialog.count() > 0:
        name_input = dialog.locator(
            'input[type="text"], input:not([type="hidden"])'
        ).first
        name_input.wait_for(state='visible', timeout=5000)
        name_input.fill(page_title)
        confirm_btn = dialog.get_by_role(
            'button', name=re.compile(r'완료|만들기|추가|확인|저장')
        ).last
        if confirm_btn.count() > 0:
            confirm_btn.click()
        else:
            page.keyboard.press('Enter')
    else:
        page.keyboard.type(page_title, delay=50)
        page.keyboard.press('Enter')

    page.wait_for_timeout(1800)


def insert_file_link_via_embed(target_scope, page, file_name, file_url, timeout_ms=15000):
    """
    Google Sites 편집기에서:
    우측 '삽입' 탭 -> '<> 삽입' -> 'URL 사용' 탭 -> 'URL 입력' -> '삽입'
    """
    file_url = str(file_url or '').strip()
    if not file_url.startswith('http'):
        print(f' -> [건너뜀] 유효한 파일 링크가 없습니다: {file_url}')
        return False

    if SKIP_IF_FILE_NAME_PRESENT and _normalize_text(file_name):
        print(f" -> [생략] 파일1_이름('{file_name}')이 존재하므로 삽입을 생략합니다.")
        return False

    if file_exists_in_scope(target_scope, file_name):
        print(f" -> [생략] 이미 페이지에 '{file_name}' 항목이 있어 삽입을 생략합니다.")
        return False

    print(f" -> 파일 링크 Embed 삽입 시도: '{file_name}' ({file_url})")
    scopes = _iter_candidate_scopes(target_scope, page)

    for sc in scopes:
        try:
            tab = sc.get_by_role('tab', name=re.compile(r'^삽입$|^Insert$', re.I)).first
            if tab.count() > 0 and tab.is_visible():
                tab.click(timeout=5000)
                page.wait_for_timeout(500)
                break
        except Exception:
            continue

    embed_clicked = False
    embed_selectors = [
        '[role="button"]:has-text("삽입")',
        'button:has-text("삽입")',
        '[aria-label*="삽입"]',
        '[aria-label*="포함"]',
        '[aria-label*="Embed"]',
    ]
    for sc in scopes:
        for sel in embed_selectors:
            loc = sc.locator(sel)
            for i in range(min(loc.count(), 15)):
                el = loc.nth(i)
                try:
                    if not el.is_visible():
                        continue
                    if el.get_attribute('role') == 'tab':
                        continue
                    txt = _normalize_text(el.inner_text())
                    aria = _normalize_text(el.get_attribute('aria-label'))
                    if '텍스트' in txt or '콘텐츠' in txt:
                        continue
                    if '삽입' in txt or '삽입' in aria or '포함' in aria or 'Embed' in aria:
                        el.scroll_into_view_if_needed(timeout=3000)
                        el.click(timeout=5000)
                        embed_clicked = True
                        break
                except Exception:
                    continue
            if embed_clicked:
                break
        if embed_clicked:
            break

    if not embed_clicked:
        raise RuntimeError("우측 삽입 패널에서 '<> 삽입' 버튼을 찾지 못했습니다.")

    page.wait_for_timeout(800)

    dialog = None
    dialog_scope = target_scope
    for sc in scopes:
        dlg = sc.locator('div[role="dialog"]:visible')
        if dlg.count() > 0:
            dialog = dlg.last
            dialog_scope = sc
            break
    if dialog is None:
        raise RuntimeError("'웹에서 삽입' 모달이 열리지 않았습니다.")

    url_tab = dialog.get_by_role(
        'tab', name=re.compile(r'URL 사용|웹주소|URL', re.I)
    ).first
    if url_tab.count() > 0 and url_tab.is_visible():
        url_tab.click(timeout=5000)
        page.wait_for_timeout(400)

    url_input = dialog.get_by_label(re.compile(r'URL 입력', re.I)).first
    if url_input.count() == 0:
        url_input = dialog.locator(
            'input[type="url"], input[type="text"], textarea, [contenteditable="true"]'
        ).first
    url_input.wait_for(state='visible', timeout=timeout_ms)
    url_input.click(timeout=5000)
    if (url_input.get_attribute('contenteditable') or '').lower() == 'true':
        page.keyboard.press('Control+A')
        page.keyboard.type(file_url, delay=15)
    else:
        url_input.fill(file_url, timeout=timeout_ms)
    url_input.dispatch_event('input')
    url_input.dispatch_event('change')

    confirm_btn = dialog.get_by_role(
        'button', name=re.compile(r'^삽입$|^Insert$', re.I)
    ).last
    confirm_btn.wait_for(state='visible', timeout=timeout_ms)

    deadline = time.monotonic() + (timeout_ms / 1000.0)
    while time.monotonic() < deadline:
        disabled = (confirm_btn.get_attribute('aria-disabled') or '').lower()
        if confirm_btn.is_enabled() and disabled != 'true':
            break
        page.wait_for_timeout(300)
    else:
        target_page = (
            dialog_scope.page if hasattr(dialog_scope, 'page') else page
        )
        target_page.screenshot(path='debug_embed_disabled.png')
        raise RuntimeError(
            "'삽입' 버튼이 활성화되지 않았습니다 (URL 공유 권한 또는 형식 확인 필요)."
        )

    confirm_btn.click(timeout=timeout_ms)
    page.wait_for_timeout(1800)
    print(f" -> Embed 삽입 완료: '{file_name}'")
    return True


def publish_site(target_scope, page):
    """페이지 생성 및 삽입 후 변경사항 게시."""
    page.keyboard.press('Escape')
    page.wait_for_timeout(1200)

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

    header_map = validate_and_get_headers(worksheet)
    status_col = header_map.get('작업상태', 10)

    rows = worksheet.get_all_values()
    if len(rows) < 2:
        print('처리할 데이터 행이 없습니다.')
        return

    with sync_playwright() as p:
        browser = connect_cdp_with_retry(p, cdp_url=CDP_URL)
        context = browser.contexts[0] if browser.contexts else browser.new_context()
        page = context.new_page()

        try:
            total = len(rows) - 1
            for row_idx in range(2, len(rows) + 1):
                raw = rows[row_idx - 1]
                record = {
                    col_name: (raw[col_num - 1].strip() if col_num - 1 < len(raw) else '')
                    for col_name, col_num in header_map.items()
                }

                if record.get('작업상태') == '완료':
                    continue

                site_name = record.get('사이트명', '')
                edit_url = record.get('사이트_편집_URL', '')
                page_title = record.get('생성할_페이지명', '')
                file_name = record.get('파일1_이름', '')
                file_link = record.get('파일1_링크', '')

                if not any(record.values()):
                    continue
                if PROMPT_NOISE_PATTERN.search(site_name):
                    print(f'[{row_idx-1}/{total}] 건너뜀(프롬프트 오염 행): {site_name}')
                    continue
                if 'Example' in edit_url or 'Example' in file_link:
                    print(f'[{row_idx-1}/{total}] 건너뜀(예시 URL 행): {edit_url}')
                    continue
                if not page_title or not edit_url.startswith('https://sites.google.com/'):
                    print(
                        f'[{row_idx-1}/{total}] 건너뜀(필수값 누락): '
                        f'사이트명={site_name}, 페이지={page_title}'
                    )
                    continue

                print(f"[{row_idx-1}/{total}] 접속 중: {site_name} / 페이지: '{page_title}'")
                page.goto(edit_url)

                try:
                    target_scope, page_tab = find_editor_scope(page)
                except Exception as e:
                    page.screenshot(path=f'error_row_{row_idx}.png')
                    print(f' -> [에러] 요소를 찾지 못해 error_row_{row_idx}.png 저장')
                    raise e

                page_tab.click()
                page.wait_for_timeout(1200)

                skip_page_create = False
                if is_home_title(page_title):
                    print(
                        f" -> [홈고정] '{page_title}'은(는) 기본 홈 페이지로 간주해 "
                        '새 페이지 생성을 생략하고 검색 첫 결과로 이동합니다.'
                    )
                    skip_page_create = True
                    select_home_first_result(target_scope, page, page_title=page_title)
                else:
                    expand_collapsed_page_tree(target_scope, page=page)
                    exists, matched_page = page_exists_by_attr_or_label(
                        target_scope, page_title, page=page
                    )
                    if SKIP_IF_PAGE_TITLE_PRESENT and page_title:
                        print(
                            f" -> [생략] 생성할_페이지명('{page_title}')이 존재하므로 "
                            '페이지 생성을 생략하고 파일 삽입으로 진행합니다.'
                        )
                        skip_page_create = True
                    elif exists:
                        print(
                            f" -> [기존페이지/일치] '{page_title}' 페이지가 이미 있어 "
                            '생성을 생략하고 파일 삽입으로 진행합니다.'
                        )
                        skip_page_create = True
                        select_existing_page(matched_page, page)

                if not skip_page_create:
                    try:
                        create_new_page(target_scope, page, page_title)
                    except Exception as e:
                        page.screenshot(path=f'error_page_row_{row_idx}.png')
                        print(
                            f' -> [에러] 페이지 생성 실패(error_page_row_{row_idx}.png 저장): {e}'
                        )
                        raise e

                inserted = False
                if file_link:
                    try:
                        inserted = insert_file_link_via_embed(
                            target_scope, page, file_name, file_link
                        )
                    except Exception as e:
                        page.screenshot(path=f'error_embed_row_{row_idx}.png')
                        print(
                            f' -> [경고] Embed 삽입 실패(error_embed_row_{row_idx}.png 저장): {e}'
                        )

                if not skip_page_create or inserted:
                    publish_site(target_scope, page)
                    worksheet.update_cell(row_idx, status_col, '완료')
                    print(f" -> 완료 및 게시됨: '{page_title}'")
                else:
                    worksheet.update_cell(row_idx, status_col, '완료(기존페이지_삽입생략)')
                    print(
                        f" -> [미게시] 기존 '{page_title}'에 추가 삽입할 항목이 없어 "
                        '게시를 생략했습니다.'
                    )

            print('모든 작업이 종료되었습니다.')
        finally:
            try:
                page.close()
            except Exception:
                pass


if __name__ == '__main__':
    SHEET_URL = (
        'https://docs.google.com/spreadsheets/d/1b_2NEOtFqvfVwTpu3zFEpxisYKLlInzw5rqtTw7ZSp8/edit?gid=0#gid=0'
    )
    run_add_pages(SHEET_URL, sheet_name='시트1')