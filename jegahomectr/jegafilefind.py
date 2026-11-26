import io
import os
import win32com.client as win32
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload

SCOPES = ["https://www.googleapis.com/auth/drive"]

# ▼▼▼ 1. 여기에 '수급 개인파일' 폴더의 ID를 붙여넣으세요 ▼▼▼
TARGET_ROOT_FOLDER_ID = "1fAv-0jpKphy66Tw4SQog6a0INtpYKdMu"


def get_drive_service():
  """구글 드라이브 API 인증 및 서비스 객체 반환"""
  creds = None
  if os.path.exists("token.json"):
    creds = Credentials.from_authorized_user_file("token.json", SCOPES)
  if not creds or not creds.valid:
    if creds and creds.expired and creds.refresh_token:
      creds.refresh(Request())
    else:
      flow = InstalledAppFlow.from_client_secrets_file(
          "credentials.json", SCOPES
      )
      creds = flow.run_local_server(port=0)
    with open("token.json", "w") as token:
      token.write(creds.to_json())
  return build("drive", "v3", credentials=creds)


def find_legacy_in_tree(
    service, current_folder_id, parent_name, legacy_folders
):
  """지정한 최상위 폴더(TARGET_ROOT_FOLDER_ID) 하위만 내려가며 모든 'legacy' 폴더 수집"""
  page_token = None
  query = (
      f"'{current_folder_id}' in parents and mimeType ="
      " 'application/vnd.google-apps.folder' and trashed = false"
  )

  while True:
    results = (
        service.files()
        .list(
            q=query,
            fields="nextPageToken, files(id, name)",
            pageToken=page_token,
        )
        .execute()
    )

    for folder in results.get("files", []):
      folder_name = folder["name"]
      folder_id = folder["id"]

      # 폴더 이름에 'legacy'(대소문자 무관)가 포함되어 있으면 목록에 추가
      if "legacy" in folder_name.lower():
        legacy_folders.append(
            {"id": folder_id, "name": folder_name, "recipient": parent_name}
        )
      else:
        # legacy가 아니면 한 단계 더 안쪽(수급자 폴더 등)으로 들어가서 계속 탐색
        find_legacy_in_tree(service, folder_id, folder_name, legacy_folders)

    page_token = results.get("nextPageToken")
    if not page_token:
      break


def search_hwp_in_folder_recursive(
    service, folder_id, recipient_name, found_list
):
  """legacy 폴더 내부에서 '낙상' 또는 '욕창' 한글 파일 수집"""
  page_token = None
  query = f"'{folder_id}' in parents and trashed = false"

  while True:
    results = (
        service.files()
        .list(
            q=query,
            fields="nextPageToken, files(id, name, mimeType)",
            pageToken=page_token,
        )
        .execute()
    )

    for item in results.get("files", []):
      name = item["name"]
      mime_type = item["mimeType"]

      if mime_type == "application/vnd.google-apps.folder":
        search_hwp_in_folder_recursive(
            service, item["id"], recipient_name, found_list
        )
      else:
        if ("낙상" in name or "욕창" in name) and name.lower().endswith(
            (".hwp", ".hwpx")
        ):
          found_list.append(
              {"id": item["id"], "name": name, "recipient": recipient_name}
          )

    page_token = results.get("nextPageToken")
    if not page_token:
      break


def download_file(service, file_id, save_path):
  """구글 드라이브 파일 다운로드"""
  request = service.files().get_media(fileId=file_id)
  with io.FileIO(save_path, "wb") as fh:
    downloader = MediaIoBaseDownload(fh, request)
    done = False
    while not done:
      _, done = downloader.next_chunk()


def main():
  service = get_drive_service()

  local_collect_dir = os.path.abspath("./취합_낙상욕창")
  os.makedirs(local_collect_dir, exist_ok=True)

  print("지정한 폴더 내부에서 모든 'legacy' 폴더를 검색하는 중...")
  legacy_folders = []
  # ▼▼▼ 2. 위에서 설정한 TARGET_ROOT_FOLDER_ID가 여기서 사용됩니다 ▼▼▼
  find_legacy_in_tree(
      service, TARGET_ROOT_FOLDER_ID, "미분류", legacy_folders
  )
  print(f"총 {len(legacy_folders)}개의 'legacy' 관련 폴더를 찾았습니다.\n")

  target_files = []
  for folder in legacy_folders:
    search_hwp_in_folder_recursive(
        service, folder["id"], folder["recipient"], target_files
    )

  unique_files = {f["id"]: f for f in target_files}.values()
  downloaded_paths = []

  for idx, f in enumerate(unique_files, 1):
    safe_recipient = "".join(
        c for c in f["recipient"] if c not in r'\/:*?"<>|'
    )
    new_filename = f"{safe_recipient}_{f['name']}"
    save_path = os.path.join(local_collect_dir, new_filename)

    if os.path.exists(save_path):
      base, ext = os.path.splitext(new_filename)
      save_path = os.path.join(local_collect_dir, f"{base}_{idx}{ext}")

    print(f"다운로드 중 [{idx}]: {os.path.basename(save_path)}")
    download_file(service, f["id"], save_path)
    downloaded_paths.append(save_path)

  downloaded_paths.sort()
  print(f"\n총 {len(downloaded_paths)}개의 파일을 로컬로 다운로드했습니다.")

  if downloaded_paths:
    print("한컴오피스로 파일 병합 및 PDF 변환을 시작합니다...")
    hwp = win32.gencache.EnsureDispatch("HWPFrame.HwpObject")
    hwp.RegisterModule("FilePathCheckDLL", "FilePathCheckerModule")

    hwp.Open(downloaded_paths[0], "HWP", "forceopen:true")

    for file_path in downloaded_paths[1:]:
      hwp.HAction.Run("MoveDocEnd")
      hwp.HAction.Run("BreakPage")

      hwp.HAction.GetDefault("InsertFile", hwp.HParameterSet.HInsertFile.HSet)
      hwp.HParameterSet.HInsertFile.filename = file_path
      hwp.HParameterSet.HInsertFile.KeepSection = 1
      hwp.HParameterSet.HInsertFile.KeepCharshape = 1
      hwp.HParameterSet.HInsertFile.KeepParashape = 1
      hwp.HParameterSet.HInsertFile.KeepStyle = 1
      hwp.HAction.Execute("InsertFile", hwp.HParameterSet.HInsertFile.HSet)

    merged_hwp = os.path.join(local_collect_dir, "전체_낙상욕창_통합본.hwp")
    merged_pdf = os.path.join(local_collect_dir, "전체_낙상욕창_통합본.pdf")

    hwp.SaveAs(merged_hwp, "HWP")
    hwp.SaveAs(merged_pdf, "PDF")
    hwp.Quit()
    print(f"병합 완료! 저장 위치: {local_collect_dir}")


if __name__ == "__main__":
  main()