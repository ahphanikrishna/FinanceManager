import hmac
import json
import secrets
import tempfile
from datetime import date, datetime
from pathlib import Path

from flask import (
    Blueprint,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    session as flask_session,
    url_for,
)
from flask_login import current_user, login_required
from sqlalchemy.exc import SQLAlchemyError

from app.models import Account, Category, Member, User
from app.repository import DatabaseRepository
from app.services import (
    backup_service,
    gmail_service,
    google_drive_service,
    statement_import,
)


settings_bp = Blueprint("settings", __name__)

_ENTITY_CONFIG = {
    "accounts": (Account, ("account_name", "account_type")),
    "categories": (Category, ("Category", "subcategory", "type")),
    "members": (Member, ("name",)),
}
_DRIVE_API_DISABLED_MESSAGE = (
    "Google Drive API is disabled for this Google Cloud project. Enable it in "
    "Google Cloud Console, wait a few minutes, then retry."
)


def _get_entities(session, model):
    return session.query(model).filter(model.user_id == current_user.id).order_by(model.id).all()


@settings_bp.route("/settings")
@login_required
def settings():
    repository = DatabaseRepository()
    session = repository.get_session()
    try:
        active_tab = request.args.get("tab", "members")
        if active_tab == "gmail":
            active_tab = "drive"
        if active_tab not in _ENTITY_CONFIG and active_tab not in ("drive", "profile"):
            active_tab = "members"
        categories = _get_entities(session, Category)
        category_types = ("Expenditure", "Income", "Investment", "Transfer")
        drive_state = (
            _drive_state(session)
            if active_tab == "drive"
            else {
                "oauth_configured": False,
                "oauth_reason": "",
                "account_email": None,
                "backups": [],
                "backup_error": None,
                "csrf_token": "",
            }
        )
        return render_template(
            "settings.html",
            accounts=_get_entities(session, Account),
            categories=categories,
            categories_by_type={
                category_type: sorted(
                    (category for category in categories if category.type == category_type),
                    key=lambda category: (
                        (category.Category or "").casefold(),
                        (category.subcategory or "").casefold(),
                    ),
                )
                for category_type in category_types
            },
            category_options=sorted(
                [
                    {
                        "name": category.Category,
                        "type": category.type,
                        "subcategory": category.subcategory,
                    }
                    for category in categories
                ],
                key=lambda option: (option["name"] or "", option["type"] or ""),
            ),
            members=_get_entities(session, Member),
            active_tab=active_tab,
            drive=drive_state,
            profile={"username": current_user.username, "email": current_user.email},
        )
    finally:
        session.close()


def _drive_state(session):
    oauth_configured, oauth_reason = google_drive_service.is_oauth_client_configured()
    oauth_user = session.get(User, current_user.id)
    backups = []
    backup_error = None
    if oauth_user and oauth_user.drive_oauth_credentials:
        from cryptography.fernet import InvalidToken
        from google.auth.exceptions import GoogleAuthError
        from googleapiclient.errors import HttpError
        from httplib2 import HttpLib2Error
        from requests.exceptions import RequestException

        try:
            backups = google_drive_service.list_database_backups(oauth_user, limit=100)
            session.commit()
        except HttpError as error:
            session.rollback()
            if google_drive_service.is_drive_api_disabled(error):
                backup_error = _DRIVE_API_DISABLED_MESSAGE
            elif getattr(error.resp, "status", None) == 403:
                backup_error = "Re-link Google Drive and approve access to app-created files."
            else:
                backup_error = f"Could not load restore points ({type(error).__name__})."
        except (
            GoogleAuthError,
            HttpLib2Error,
            RequestException,
            InvalidToken,
            OSError,
            ValueError,
            SQLAlchemyError,
        ) as error:
            session.rollback()
            backup_error = f"Could not load restore points ({type(error).__name__})."

    return {
        "oauth_configured": oauth_configured,
        "oauth_reason": oauth_reason,
        "account_email": oauth_user.drive_oauth_email if oauth_user else None,
        "backups": backups,
        "backup_error": backup_error,
        "redirect_uri": url_for("settings.drive_oauth_callback", _external=True),
        "csrf_token": _settings_csrf_token(),
    }


def _settings_csrf_token():
    token = flask_session.get("settings_csrf_token")
    if token is None:
        token = secrets.token_urlsafe(32)
        flask_session["settings_csrf_token"] = token
    return token


def _valid_settings_csrf_token():
    expected = flask_session.get("settings_csrf_token")
    submitted = request.form.get("csrf_token")
    return bool(expected and submitted and hmac.compare_digest(expected, submitted))


@settings_bp.route("/settings/profile", methods=["POST"])
@login_required
def save_profile_email():
    email = request.form.get("email", "").strip().lower() or None
    if email and not gmail_service.VALID_EMAIL_RE.match(email):
        flash("That does not look like a valid email address.", "error")
        return redirect(url_for("settings.settings", tab="profile"))

    session = DatabaseRepository().get_session()
    try:
        conflict = (
            session.query(User).filter(User.id != current_user.id, User.email == email).first()
            if email
            else None
        )
        if conflict is not None:
            flash("That email is already in use by another account.", "error")
        else:
            user = session.get(User, current_user.id)
            user.email = email
            session.commit()
            flash("Profile saved. You can now log in with that email.", "success")
    except SQLAlchemyError:
        session.rollback()
        flash("Could not save the profile.", "error")
    finally:
        session.close()
    return redirect(url_for("settings.settings", tab="profile"))


@settings_bp.route("/settings/gmail", methods=["POST"])
@login_required
def save_gmail_address():
    address = request.form.get("gmail_address", "").strip().lower() or None
    if address and not gmail_service.VALID_EMAIL_RE.match(address):
        flash("That does not look like a valid email address.", "error")
        return redirect(url_for("settings.settings", tab="gmail"))

    session = DatabaseRepository().get_session()
    try:
        user = session.get(User, current_user.id)
        if user.gmail_oauth_email and address != user.gmail_oauth_email:
            flash(
                "Disconnect the linked Gmail account before changing its address.",
                "error",
            )
            return redirect(url_for("settings.settings", tab="gmail"))
        user.gmail_address = address
        session.commit()
    except SQLAlchemyError:
        session.rollback()
        flash("Could not save the Gmail address.", "error")
    finally:
        session.close()
    return redirect(url_for("settings.settings", tab="gmail"))


@settings_bp.route("/settings/drive/oauth/connect", methods=["POST"])
@login_required
def connect_drive_oauth():
    if not _valid_settings_csrf_token():
        flash("Google Drive connection could not be verified. Reload and try again.", "error")
        return redirect(url_for("settings.settings", tab="drive"))

    configured, reason = google_drive_service.is_oauth_client_configured()
    if not configured:
        flash(f"Cannot connect Google Drive: {reason}", "error")
        return redirect(url_for("settings.settings", tab="drive"))

    redirect_uri = url_for("settings.drive_oauth_callback", _external=True)
    try:
        flow = google_drive_service.create_google_drive_oauth_flow(redirect_uri)
        authorization_url, state = flow.authorization_url(
            access_type="offline",
            prompt="consent",
            include_granted_scopes="false",
        )
        if not flow.code_verifier:
            raise ValueError("Google OAuth did not create a PKCE code verifier.")
    except (OSError, ValueError):
        current_app.logger.exception("Could not start Google Drive OAuth")
        flash("Could not start Google Drive authorization. Check the OAuth client file.", "error")
        return redirect(url_for("settings.settings", tab="drive"))

    flask_session["drive_oauth_state"] = state
    flask_session["drive_oauth_redirect_uri"] = redirect_uri
    flask_session["drive_oauth_user_id"] = current_user.id
    flask_session["drive_oauth_code_verifier"] = (
        google_drive_service.encrypt_drive_oauth_code_verifier(flow.code_verifier)
    )
    return redirect(authorization_url)


@settings_bp.route("/settings/drive/oauth/callback")
@login_required
def drive_oauth_callback():
    state = flask_session.pop("drive_oauth_state", None)
    redirect_uri = flask_session.pop("drive_oauth_redirect_uri", None)
    oauth_user_id = flask_session.pop("drive_oauth_user_id", None)
    encrypted_code_verifier = flask_session.pop("drive_oauth_code_verifier", None)
    if (
        not state
        or request.args.get("state") != state
        or oauth_user_id != current_user.id
        or not redirect_uri
        or not encrypted_code_verifier
    ):
        flash("Google Drive authorization could not be verified. Please try again.", "error")
        return redirect(url_for("settings.settings", tab="drive"))
    if request.args.get("error"):
        flash("Google Drive authorization was not completed.", "error")
        return redirect(url_for("settings.settings", tab="drive"))

    from cryptography.fernet import InvalidToken
    from google.auth.exceptions import GoogleAuthError
    from oauthlib.oauth2 import OAuth2Error
    from requests.exceptions import RequestException

    try:
        flow = google_drive_service.create_google_drive_oauth_flow(
            redirect_uri,
            state=state,
            code_verifier=google_drive_service.decrypt_drive_oauth_code_verifier(
                encrypted_code_verifier
            ),
        )
        flow.fetch_token(authorization_response=request.url)
        credentials = flow.credentials
        if not credentials.refresh_token:
            flash(
                "Google did not provide offline access. Reconnect and approve access.",
                "error",
            )
            return redirect(url_for("settings.settings", tab="drive"))
        email = google_drive_service.verify_google_account_email(
            credentials, flow.client_config["client_id"]
        )

        db_session = DatabaseRepository().get_session()
        try:
            user = db_session.get(User, current_user.id)
            if user is None:
                flash("Your Finance Manager account could not be found.", "error")
                return redirect(url_for("settings.settings", tab="drive"))
            user.drive_oauth_email = email
            user.drive_oauth_credentials = (
                google_drive_service.encrypt_drive_oauth_credentials(credentials)
            )
            user.gmail_oauth_email = None
            user.gmail_oauth_credentials = None
            db_session.commit()
        except SQLAlchemyError:
            db_session.rollback()
            raise
        finally:
            db_session.close()
    except (
        GoogleAuthError,
        OAuth2Error,
        RequestException,
        InvalidToken,
        OSError,
        ValueError,
        SQLAlchemyError,
    ) as error:
        current_app.logger.exception("Google Drive OAuth callback failed")
        flash(
            f"Google Drive could not be connected ({type(error).__name__}). Check the "
            "OAuth client and redirect URI, then try again.",
            "error",
        )
        return redirect(url_for("settings.settings", tab="drive"))

    flash(f"Google Drive connected as {email}.", "success")
    return redirect(url_for("settings.settings", tab="drive"))


@settings_bp.route("/settings/backup", methods=["POST"])
@login_required
def backup_to_gmail():
    """Email the user's full data snapshot to their own Gmail address."""
    address = current_user.gmail_address
    if not address:
        flash("Save your Gmail address above before backing up.", "error")
        return redirect(url_for("settings.settings", tab="gmail"))
    configured, reason = gmail_service.is_configured()
    if not configured:
        flash(f"Backup not sent: {reason}", "error")
        return redirect(url_for("settings.settings", tab="gmail"))

    session = DatabaseRepository().get_session()
    try:
        payload = backup_service.export_backup(session, current_user.id)
        content = json.dumps(payload, indent=2).encode("utf-8")
        filename = f"finance-tracker-backup-{datetime.now():%Y%m%d-%H%M%S}.json"
        subject = f"{backup_service.BACKUP_SUBJECT_PREFIX} - {date.today().isoformat()}"
        body = (
            "This is your Finance Tracker backup. Keep this email: on any other "
            "device use Settings > Gmail Sync > Restore latest backup to bring "
            "this data with you."
        )
        gmail_service.send_email_with_attachment(
            address, subject, body, filename, content
        )
        flash(
            "Backup emailed to "
            f"{address} ({len(payload['transactions'])} transactions, "
            f"{len(payload['categories'])} categories, "
            f"{len(payload['accounts'])} accounts, "
            f"{len(payload['members'])} members).",
            "success",
        )
    except Exception as error:  # Gmail/network failures are reported, not raised
        session.rollback()
        flash(f"Backup email failed: {error}", "error")
    finally:
        session.close()
    return redirect(url_for("settings.settings", tab="gmail"))


@settings_bp.route("/settings/backup/database", methods=["POST"])
@login_required
def backup_database_to_drive():
    """Save a SQLite archive containing only the signed-in user's data to Drive."""
    if not _valid_settings_csrf_token():
        flash("Backup request could not be verified. Reload and try again.", "error")
        return redirect(url_for("settings.settings", tab="drive"))

    configured, reason = google_drive_service.is_token_encryption_configured()
    if not configured:
        flash(f"Database backup unavailable: {reason}", "error")
        return redirect(url_for("settings.settings", tab="drive"))
    if (
        not current_user.drive_oauth_credentials
        or not current_user.drive_oauth_email
    ):
        flash("Link Google Drive before creating a database backup.", "error")
        return redirect(url_for("settings.settings", tab="drive"))

    backup_time = datetime.now()
    filename = f"finance-manager-user-backup-{backup_time:%Y%m%d-%H%M%S-%f}.db"
    session = DatabaseRepository().get_session()
    try:
        with tempfile.TemporaryDirectory(prefix="finance-tracker-db-backup-") as directory:
            backup_path = Path(directory) / filename
            counts = backup_service.export_user_sqlite_backup(
                session, current_user.id, backup_path
            )
            size = backup_path.stat().st_size
            if size > google_drive_service.MAX_DATABASE_BACKUP_BYTES:
                max_size_mib = google_drive_service.MAX_DATABASE_BACKUP_BYTES / (1024 * 1024)
                flash(
                    f"Database backup exceeds the {max_size_mib:g} MiB Drive upload "
                    "limit. No backup was uploaded.",
                    "error",
                )
                return redirect(url_for("settings.settings", tab="drive"))
            content = backup_path.read_bytes()
    except (OSError, SQLAlchemyError, ValueError) as error:
        session.rollback()
        flash(f"Could not create the database backup: {error}", "error")
        return redirect(url_for("settings.settings", tab="drive"))
    finally:
        session.close()

    from cryptography.fernet import InvalidToken
    from google.auth.exceptions import GoogleAuthError
    from googleapiclient.errors import HttpError
    from httplib2 import HttpLib2Error
    from requests.exceptions import RequestException

    oauth_session = DatabaseRepository().get_session()
    try:
        drive_user = oauth_session.get(User, current_user.id)
        if (
            drive_user is None
            or not drive_user.drive_oauth_credentials
            or not drive_user.drive_oauth_email
        ):
            flash("Link Google Drive before creating a database backup.", "error")
            return redirect(url_for("settings.settings", tab="drive"))
        google_drive_service.upload_database_backup(
            drive_user, filename, content
        )
        oauth_session.commit()
    except InvalidToken:
        oauth_session.rollback()
        flash("The saved Google Drive token cannot be decrypted. Reconnect Drive.", "error")
    except HttpError as error:
        oauth_session.rollback()
        if google_drive_service.is_drive_api_disabled(error):
            flash(_DRIVE_API_DISABLED_MESSAGE, "error")
        elif getattr(error.resp, "status", None) == 403:
            flash("Google Drive denied access. Re-link Drive and approve app-created files.", "error")
        else:
            flash(f"Database backup upload failed ({type(error).__name__}).", "error")
    except (
        GoogleAuthError,
        HttpLib2Error,
        RequestException,
        OSError,
        ValueError,
        SQLAlchemyError,
    ) as error:
        oauth_session.rollback()
        flash(f"Database backup upload failed: {error}", "error")
    else:
        flash(
            "Per-user database backup saved to Google Drive "
            f"({counts.get('transactions', 0)} transactions).",
            "success",
        )
    finally:
        oauth_session.close()
    return redirect(url_for("settings.settings", tab="drive"))


@settings_bp.route("/settings/backup/database/restore", methods=["POST"])
@login_required
def restore_database_from_drive():
    """Replace the signed-in user's finance data with a selected Drive snapshot."""
    if not _valid_settings_csrf_token():
        flash("Restore request could not be verified. Reload and try again.", "error")
        return redirect(url_for("settings.settings", tab="drive"))

    configured, reason = google_drive_service.is_token_encryption_configured()
    if not configured:
        flash(f"Restore unavailable: {reason}", "error")
        return redirect(url_for("settings.settings", tab="drive"))

    from cryptography.fernet import InvalidToken
    from google.auth.exceptions import GoogleAuthError
    from googleapiclient.errors import HttpError
    from httplib2 import HttpLib2Error
    from requests.exceptions import RequestException

    session = DatabaseRepository().get_session()
    try:
        user = session.get(User, current_user.id)
        if (
            user is None
            or not user.drive_oauth_credentials
            or not user.drive_oauth_email
        ):
            flash("Link Google Drive before restoring a database backup.", "error")
            return redirect(url_for("settings.settings", tab="drive"))

        file_id = request.form.get("file_id", "")
        filename, content = google_drive_service.download_database_backup(user, file_id)
        with tempfile.TemporaryDirectory(prefix="finance-tracker-db-restore-") as directory:
            backup_path = Path(directory) / filename
            backup_path.write_bytes(content)
            counts = backup_service.import_user_sqlite_backup(
                session, current_user.id, backup_path
            )
        session.commit()
    except HttpError as error:
        session.rollback()
        if google_drive_service.is_drive_api_disabled(error):
            flash(_DRIVE_API_DISABLED_MESSAGE, "error")
        elif getattr(error.resp, "status", None) == 403:
            flash("Re-link Google Drive and approve access to app-created files.", "error")
        else:
            flash(f"Could not download the selected backup ({type(error).__name__}).", "error")
    except InvalidToken:
        session.rollback()
        flash("The saved Google Drive token cannot be decrypted. Link Drive again.", "error")
    except (
        GoogleAuthError,
        HttpLib2Error,
        RequestException,
        OSError,
        ValueError,
        SQLAlchemyError,
    ) as error:
        session.rollback()
        flash(f"Database restore failed: {error}", "error")
    else:
        flash(
            f"Database restored from {filename}: {counts['transactions']} transactions, "
            f"{counts['accounts']} accounts, and {counts['categories']} categories.",
            "success",
        )
    finally:
        session.close()
    return redirect(url_for("settings.settings", tab="drive"))


@settings_bp.route("/settings/restore", methods=["POST"])
@login_required
def restore_from_gmail():
    """Fetch the newest backup email and replace this device's data with it."""
    configured, reason = gmail_service.is_configured()
    if not configured:
        flash(f"Restore not possible: {reason}", "error")
        return redirect(url_for("settings.settings", tab="gmail"))

    try:
        backups = gmail_service.download_backups(current_user.id)
    except Exception as error:
        flash(f"Could not reach Gmail: {error}", "error")
        return redirect(url_for("settings.settings", tab="gmail"))
    if not backups.get("files"):
        flash(
            "No Finance Tracker backup emails found in your mailbox (last 60 days). "
            "Send a backup from another device first."
        )
        return redirect(url_for("settings.settings", tab="gmail"))

    backup_path = backups["files"][0]
    session = DatabaseRepository().get_session()
    try:
        with open(backup_path, "rb") as handle:
            payload = json.loads(handle.read().decode("utf-8"))
        counts = backup_service.import_backup(session, current_user.id, payload)
        session.commit()
        flash(
            f"Backup restored: {counts['transactions']} transactions, "
            f"{counts['categories']} categories, {counts['accounts']} accounts, "
            f"{counts['members']} members. Previous data on this device was replaced.",
            "success",
        )
    except (ValueError, json.JSONDecodeError) as error:
        session.rollback()
        flash(f"That backup file could not be imported: {error}", "error")
    except SQLAlchemyError:
        session.rollback()
        flash("Restore failed while saving data.", "error")
    finally:
        session.close()
    return redirect(url_for("settings.settings", tab="gmail"))


@settings_bp.route("/settings/gmail/test", methods=["POST"])
@login_required
def test_gmail_email():
    address = current_user.gmail_address
    if not address:
        flash("Save your Gmail address before sending a test email.", "error")
        return redirect(url_for("settings.settings", tab="gmail"))
    configured, reason = gmail_service.is_configured()
    if not configured:
        flash(f"Gmail is not configured: {reason}", "error")
    else:
        try:
            gmail_service.send_email(
                address,
                "Finance Tracker test email",
                "This test email confirms your Finance Tracker Gmail connection works.",
            )
            flash(f"Test email sent to {address}.", "success")
        except Exception as error:
            flash(f"Could not send the test email: {error}", "error")
    return redirect(url_for("settings.settings", tab="gmail"))


@settings_bp.route("/settings/gmail/fetch", methods=["POST"])
@login_required
def fetch_gmail_statements():
    month = request.form.get("month", "")
    try:
        month = datetime.strptime(month, "%Y-%m").strftime("%Y-%m")
    except ValueError:
        month = date.today().strftime("%Y-%m")

    session = DatabaseRepository().get_session()
    try:
        account = session.query(Account).filter_by(
            id=request.form.get("account_id", type=int), user_id=current_user.id
        ).first()
        member = session.query(Member).filter_by(
            id=request.form.get("member_id", type=int), user_id=current_user.id
        ).first()
        if account is None or member is None:
            flash("Pick an account and member for the imported statements.", "error")
            return redirect(url_for("settings.settings", tab="gmail"))

        sync = gmail_service.run_sync(current_user.id, month)
        if not sync.get("ok"):
            flash(f"Gmail sync stopped: {sync.get('reason', 'unknown reason')}", "error")
            return redirect(url_for("settings.settings", tab="gmail"))

        reports = statement_import.import_statements_for_month(
            session, current_user.id, sync.get("files", []), account, member
        )
        total_imported = sum(report.get("imported", 0) for report in reports)
        total_skipped = sum(report.get("skipped", 0) for report in reports)
        user = session.get(User, current_user.id)
        user.last_gmail_sync_at = datetime.now()
        session.commit()

        if sync.get("count", 0) == 0:
            flash(f"No statement attachments found for {month}.", "info")
        else:
            flash(
                f"Downloaded {sync['count']} statement file(s); imported {total_imported} "
                f"transaction(s) and skipped {total_skipped} duplicate(s).",
                "success",
            )
    except SQLAlchemyError:
        session.rollback()
        flash("Gmail sync failed while saving transactions.", "error")
    finally:
        session.close()
    return redirect(url_for("settings.settings", tab="gmail"))


@settings_bp.route("/settings/<entity>", methods=["POST"])
@login_required
def create_entity(entity):
    config = _ENTITY_CONFIG.get(entity)
    if config is None:
        return "Not found", 404

    model, fields = config
    values = {field: request.form.get(field, "").strip() for field in fields}
    if entity == "categories" and values["Category"] == "__new__":
        values["Category"] = request.form.get("Category_new", "").strip()
    if entity == "categories" and values["type"] not in ("Expenditure", "Transfer"):
        values["subcategory"] = values["Category"]
    if any(not value for value in values.values()):
        flash("All fields are required.", "error")
        return redirect(url_for("settings.settings", tab=entity))

    session = DatabaseRepository().get_session()
    try:
        session.add(model(user_id=current_user.id, **values))
        session.commit()
        flash(f"{entity.title()[:-1]} created.", "success")
    except SQLAlchemyError:
        session.rollback()
        flash(f"Could not create {entity[:-1]}.", "error")
    finally:
        session.close()
    return redirect(url_for("settings.settings", tab=entity))


@settings_bp.route("/settings/<entity>/<int:entity_id>", methods=["POST"])
@login_required
def update_entity(entity, entity_id):
    config = _ENTITY_CONFIG.get(entity)
    if config is None:
        return "Not found", 404

    model, fields = config
    values = {field: request.form.get(field, "").strip() for field in fields}
    if any(not value for value in values.values()):
        flash("All fields are required.", "error")
        return redirect(url_for("settings.settings", tab=entity))

    session = DatabaseRepository().get_session()
    try:
        record = session.query(model).filter_by(id=entity_id, user_id=current_user.id).first()
        if record is None:
            flash(f"{entity.title()[:-1]} not found.", "error")
        else:
            for field, value in values.items():
                setattr(record, field, value)
            session.commit()
            flash(f"{entity.title()[:-1]} updated.", "success")
    except SQLAlchemyError:
        session.rollback()
        flash(f"Could not update {entity[:-1]}.", "error")
    finally:
        session.close()
    return redirect(url_for("settings.settings", tab=entity))


@settings_bp.route("/settings/<entity>/<int:entity_id>/delete", methods=["POST"])
@login_required
def delete_entity(entity, entity_id):
    config = _ENTITY_CONFIG.get(entity)
    if config is None:
        return "Not found", 404

    model, _ = config
    session = DatabaseRepository().get_session()
    try:
        record = session.query(model).filter_by(id=entity_id, user_id=current_user.id).first()
        if record is None:
            flash(f"{entity.title()[:-1]} not found.", "error")
        else:
            session.delete(record)
            session.commit()
            flash(f"{entity.title()[:-1]} deleted.", "success")
    except SQLAlchemyError:
        session.rollback()
        flash(f"Could not delete {entity[:-1]}.", "error")
    finally:
        session.close()
    return redirect(url_for("settings.settings", tab=entity))
