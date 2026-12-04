"""User-authorized Google Drive backups using the restricted drive.file scope."""
import base64
import hashlib
import hmac
import io
import json
import os
import re
from datetime import datetime

from app.config import settings

DRIVE_OAUTH_SCOPES = (
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/drive.file",
)
BACKUP_FOLDER_NAME = "FinanceManager Backups"
MAX_DATABASE_BACKUP_BYTES = 100 * 1024 * 1024
DATABASE_BACKUP_FILENAME_RE = re.compile(
    r"finance-manager-user-backup-\d{8}-\d{6}(?:-\d{6})?\.db",
    re.IGNORECASE,
)


def is_token_encryption_configured():
    if (
        settings.SECRET_KEY in {"", "change-me", "your-secret-key-here"}
        or len(settings.SECRET_KEY) < 32
    ):
        return False, "Set a unique SECRET_KEY of at least 32 characters before connecting Drive."
    return True, "Google Drive token encryption is ready."


def is_oauth_client_configured():
    """Return whether per-user Google Drive OAuth can be started safely."""
    try:
        from google_auth_oauthlib.flow import Flow  # noqa: F401
    except ImportError:
        return False, "Google OAuth libraries are not installed."

    client_secret_path = settings.GOOGLE_OAUTH_CLIENT_SECRET_FILE
    if not client_secret_path or not os.path.isfile(client_secret_path):
        return False, (
            "Set GOOGLE_OAUTH_CLIENT_SECRET_FILE to a Google OAuth client JSON file."
        )
    return is_token_encryption_configured()


def is_drive_api_disabled(error):
    try:
        payload = json.loads(error.content.decode("utf-8"))
    except (AttributeError, UnicodeDecodeError, json.JSONDecodeError):
        return False

    error_payload = payload.get("error", {}) if isinstance(payload, dict) else {}
    if not isinstance(error_payload, dict):
        return False

    reasons = {
        detail.get("reason")
        for detail in error_payload.get("errors", [])
        if isinstance(detail, dict)
    }
    return bool(reasons.intersection({"accessNotConfigured", "SERVICE_DISABLED"}))


def create_google_drive_oauth_flow(redirect_uri, state=None, code_verifier=None):
    from google_auth_oauthlib.flow import Flow

    return Flow.from_client_secrets_file(
        settings.GOOGLE_OAUTH_CLIENT_SECRET_FILE,
        scopes=DRIVE_OAUTH_SCOPES,
        state=state,
        redirect_uri=redirect_uri,
        code_verifier=code_verifier,
    )


def verify_google_account_email(credentials, client_id):
    from google.auth.transport.requests import Request
    from google.oauth2 import id_token

    if not credentials.id_token:
        raise ValueError("Google did not return an identity token.")
    claims = id_token.verify_oauth2_token(credentials.id_token, Request(), client_id)
    email = claims.get("email")
    if not email or not claims.get("email_verified"):
        raise ValueError("Google did not verify an email address for this account.")
    return email.lower()


def _token_cipher():
    from cryptography.fernet import Fernet

    key_material = hmac.new(
        settings.SECRET_KEY.encode("utf-8"),
        b"FinanceManager Google Drive OAuth token encryption v1",
        hashlib.sha256,
    ).digest()
    return Fernet(base64.urlsafe_b64encode(key_material))


def _code_verifier_cipher():
    from cryptography.fernet import Fernet

    key_material = hmac.new(
        settings.SECRET_KEY.encode("utf-8"),
        b"FinanceManager Google Drive OAuth PKCE verifier encryption v1",
        hashlib.sha256,
    ).digest()
    return Fernet(base64.urlsafe_b64encode(key_material))


def encrypt_drive_oauth_code_verifier(code_verifier):
    return _code_verifier_cipher().encrypt(code_verifier.encode("utf-8")).decode(
        "ascii"
    )


def decrypt_drive_oauth_code_verifier(encrypted_code_verifier):
    return _code_verifier_cipher().decrypt(
        encrypted_code_verifier.encode("ascii")
    ).decode("utf-8")


def encrypt_drive_oauth_credentials(credentials):
    return _token_cipher().encrypt(credentials.to_json().encode("utf-8")).decode(
        "ascii"
    )


def decrypt_drive_oauth_credentials(encrypted_credentials):
    from google.oauth2.credentials import Credentials

    payload = _token_cipher().decrypt(
        encrypted_credentials.encode("ascii")
    ).decode("utf-8")
    return Credentials.from_authorized_user_info(
        json.loads(payload), scopes=DRIVE_OAUTH_SCOPES
    )


def _get_drive_service(user):
    from google.auth.transport.requests import Request
    from googleapiclient.discovery import build

    if not user.drive_oauth_credentials:
        raise ValueError("Link Google Drive before using database backups.")
    credentials = decrypt_drive_oauth_credentials(user.drive_oauth_credentials)
    if credentials.expired:
        if not credentials.refresh_token:
            raise ValueError("The Google Drive connection expired. Reconnect the account.")
        credentials.refresh(Request())
        user.drive_oauth_credentials = encrypt_drive_oauth_credentials(credentials)
    return build("drive", "v3", credentials=credentials, cache_discovery=False)


def _find_backup_folder(service):
    result = service.files().list(
        q=(
            f"name = '{BACKUP_FOLDER_NAME}' and "
            "mimeType = 'application/vnd.google-apps.folder' and trashed = false"
        ),
        spaces="drive",
        pageSize=10,
        fields="files(id,name)",
    ).execute()
    folders = result.get("files", [])
    return folders[0]["id"] if folders else None


def _get_or_create_backup_folder(service):
    folder_id = _find_backup_folder(service)
    if folder_id:
        return folder_id
    result = service.files().create(
        body={
            "name": BACKUP_FOLDER_NAME,
            "mimeType": "application/vnd.google-apps.folder",
        },
        fields="id",
    ).execute()
    folder_id = result.get("id")
    if not folder_id:
        raise ValueError("Google Drive did not return an ID for the backup folder.")
    return folder_id


def _backup_datetime(filename):
    match = re.fullmatch(
        r"finance-manager-user-backup-(\d{8})-(\d{6})(?:-(\d{6}))?\.db",
        filename,
        re.IGNORECASE,
    )
    if match is None:
        raise ValueError("The selected file is not a FinanceManager database backup.")
    date_part, time_part, fraction = match.groups()
    value = f"{date_part}-{time_part}"
    parsed = datetime.strptime(value, "%Y%m%d-%H%M%S")
    if fraction:
        parsed = parsed.replace(microsecond=int(fraction))
    return parsed


def list_database_backups(user, limit=100):
    """Return the newest app-created database backups in the user's Drive."""
    if not isinstance(limit, int) or limit < 1:
        raise ValueError("Backup list limit must be a positive integer.")
    limit = min(limit, 100)
    service = _get_drive_service(user)
    folder_id = _find_backup_folder(service)
    if not folder_id:
        return []

    result = service.files().list(
        q=f"'{folder_id}' in parents and trashed = false",
        spaces="drive",
        pageSize=limit,
        orderBy="modifiedTime desc",
        fields="files(id,name,mimeType,modifiedTime,size)",
    ).execute()
    backups = []
    for item in result.get("files", []):
        filename = item.get("name", "")
        if not DATABASE_BACKUP_FILENAME_RE.fullmatch(filename):
            continue
        backup_time = _backup_datetime(filename)
        backups.append(
            {
                "id": item["id"],
                "name": filename,
                "timestamp": backup_time.timestamp(),
                "date": backup_time.strftime("%Y-%m-%d %H:%M:%S.%f").rstrip("0").rstrip("."),
            }
        )
    return sorted(backups, key=lambda backup: backup["timestamp"], reverse=True)[:limit]


def upload_database_backup(user, filename, content):
    """Upload a timestamped per-user SQLite archive to the app's Drive folder."""
    if not DATABASE_BACKUP_FILENAME_RE.fullmatch(os.path.basename(filename)):
        raise ValueError("The database backup filename is not valid.")
    if not isinstance(content, bytes) or not content:
        raise ValueError("The database backup is empty or invalid.")
    if len(content) > MAX_DATABASE_BACKUP_BYTES:
        raise ValueError("The database backup exceeds the 100 MiB Drive upload limit.")

    from googleapiclient.http import MediaIoBaseUpload

    service = _get_drive_service(user)
    folder_id = _get_or_create_backup_folder(service)
    media = MediaIoBaseUpload(
        io.BytesIO(content), mimetype="application/vnd.sqlite3", resumable=True
    )
    result = service.files().create(
        body={"name": os.path.basename(filename), "parents": [folder_id]},
        media_body=media,
        fields="id,name,modifiedTime,size",
    ).execute()
    if not result.get("id"):
        raise ValueError("Google Drive did not confirm the database backup upload.")
    return result


def download_database_backup(user, file_id):
    """Download one validated app-created SQLite snapshot from Google Drive."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", file_id or ""):
        raise ValueError("Select a valid database restore point.")

    from googleapiclient.http import MediaIoBaseDownload

    service = _get_drive_service(user)
    folder_id = _find_backup_folder(service)
    if not folder_id:
        raise ValueError("The selected backup folder no longer exists.")
    metadata = service.files().get(
        fileId=file_id,
        fields="id,name,mimeType,size,parents,trashed",
    ).execute()
    filename = metadata.get("name", "")
    if (
        metadata.get("trashed")
        or folder_id not in metadata.get("parents", [])
        or not DATABASE_BACKUP_FILENAME_RE.fullmatch(filename)
    ):
        raise ValueError("The selected file is not a FinanceManager database backup.")
    size = int(metadata.get("size", "0"))
    if size < 1 or size > MAX_DATABASE_BACKUP_BYTES:
        raise ValueError("The selected database backup has an invalid size.")
    if metadata.get("mimeType") != "application/vnd.sqlite3":
        raise ValueError("The selected file is not a SQLite database backup.")

    output = io.BytesIO()
    downloader = MediaIoBaseDownload(
        output, service.files().get_media(fileId=file_id)
    )
    done = False
    while not done:
        _, done = downloader.next_chunk()
    content = output.getvalue()
    if len(content) != size:
        raise ValueError("The downloaded database backup is incomplete.")
    return filename, content
