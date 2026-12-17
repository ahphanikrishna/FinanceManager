import json
import re
import uuid

import unittest
from run import app

from app.database import Base, engine, ensure_user_columns
from app.config import settings
from app.models import Account, Category, Member, Onboarding, Transaction, User
from app.repository import DatabaseRepository

# Mocking the DatabaseRepository and app context is necessary for isolated unit tests.


def register_test_user(client, prefix="smoke_user"):
    """Register a fresh user through the real registration flow."""
    username = f"{prefix}_{uuid.uuid4().hex[:10]}"
    response = client.post(
        "/register",
        data={
            "username": username,
            "email": f"{username}@example.com",
            "password": "SmokeTest123!",
        },
    )
    assert response.status_code == 302, response.get_data(as_text=True)
    session = DatabaseRepository().get_session()
    try:
        user = session.query(User).filter_by(username=username).first()
    finally:
        session.close()
    assert user is not None
    return username, user.id


def cleanup_test_user(user_id):
    session = DatabaseRepository().get_session()
    try:
        for model in (Transaction, Category, Account, Member, Onboarding):
            for row in session.query(model).filter(model.user_id == user_id).all():
                session.delete(row)
        user = session.get(User, user_id)
        if user is not None:
            session.delete(user)
        session.commit()
    finally:
        session.close()


class BaseTestCase(unittest.TestCase):
    """Shared harness: make sure the schema exists for the test database."""

    @classmethod
    def setUpClass(cls):
        Base.metadata.create_all(engine)
        ensure_user_columns(engine)


class LoggedInTestCase(BaseTestCase):
    """Base class for tests that need an authenticated smoke user."""

    def setUp(self):
        self.app = app
        self.app.config['TESTING'] = True
        self.client = self.app.test_client()
        self.username, self.user_id = register_test_user(self.client)

    def tearDown(self):
        cleanup_test_user(self.user_id)
        self.app.config['TESTING'] = False


class TestRunApp(BaseTestCase):

    def setUp(self):
        self.app = app
        self.app.config['TESTING'] = True
        self.client = self.app.test_client()

    def tearDown(self):
        self.app.config['TESTING'] = False

    def test_flask_uses_configured_secret_key(self):
        self.assertEqual(self.app.config["SECRET_KEY"], settings.SECRET_KEY)

    def test_existing_users_table_gets_drive_oauth_columns(self):
        from sqlalchemy import create_engine, text

        target_engine = create_engine("sqlite://")
        try:
            with target_engine.begin() as connection:
                connection.execute(
                    text("CREATE TABLE users (id INTEGER PRIMARY KEY)")
                )
            ensure_user_columns(target_engine)
            with target_engine.connect() as connection:
                columns = {
                    row[1]
                    for row in connection.execute(text("PRAGMA table_info(users)"))
                }
            self.assertIn("gmail_oauth_email", columns)
            self.assertIn("gmail_oauth_credentials", columns)
            self.assertIn("drive_oauth_email", columns)
            self.assertIn("drive_oauth_credentials", columns)
        finally:
            target_engine.dispose()

    def test_index_route(self):
        response = self.client.get('/')
        self.assertEqual(response.status_code, 200)
        self.assertIn('Balance Management', response.get_data(as_text=True))

    def test_login_page_renders(self):
        response = self.client.get('/login')
        body = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn('name="username"', body)
        self.assertIn('action="/login"', body)


class TestPageRendering(LoggedInTestCase):
    """Core pages must render for an authenticated user."""

    def test_core_pages_render(self):
        for path in ("/dashboard", "/transactions", "/settings", "/onboarding"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200, response.get_data(as_text=True))

    def test_accounts_redirects_to_settings(self):
        response = self.client.get("/accounts")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/settings", response.headers.get("Location", ""))

    def test_category_types_render_as_filtered_two_column_tables_sorted_by_category(self):
        session = DatabaseRepository().get_session()
        try:
            session.add_all([
                Category(Category="Zulu", subcategory="Last", type="Expenditure", user_id=self.user_id),
                Category(Category="Alpha", subcategory="First", type="Expenditure", user_id=self.user_id),
                Category(Category="Salary", subcategory="Monthly", type="Income", user_id=self.user_id),
                Category(Category="Funds", subcategory="Index", type="Investment", user_id=self.user_id),
                Category(Category="Transfer", subcategory="Between accounts", type="Transfer", user_id=self.user_id),
            ])
            session.commit()
        finally:
            session.close()

        body = self.client.get("/settings?tab=categories").get_data(as_text=True)
        table_types = re.findall(
            r'<table class="settings-category-table" data-category-table="([^"]+)"',
            body,
        )
        self.assertEqual(table_types, ["Expenditure", "Income", "Investment", "Transfer"])
        expenditure_table = re.search(
            r'<table class="settings-category-table" data-category-table="Expenditure".*?</table>',
            body,
            re.DOTALL,
        ).group(0)
        self.assertEqual(expenditure_table.count('scope="col"'), 2)
        self.assertEqual(expenditure_table.count("data-category-filter="), 2)
        self.assertLess(
            expenditure_table.index('data-category="Alpha"'),
            expenditure_table.index('data-category="Zulu"'),
        )
        self.assertIn('data-category-filter="category"', expenditure_table)
        self.assertIn('data-category-filter="subcategory"', expenditure_table)
        self.assertIn('class="btn btn-danger btn-sm" type="submit">Delete</button>', expenditure_table)
        self.assertIn("row.hidden = !filters.every((filter) => {", body)
        self.assertIn("filter.addEventListener('input', filterRows)", body)
        self.assertIn('role="tablist" aria-label="Category types"', body)
        category_tabs = re.findall(r'data-category-type-tab="([^"]+)"', body)
        category_panels = re.findall(r'data-category-type-panel="([^"]+)"', body)
        self.assertEqual(category_tabs, ["Expenditure", "Income", "Investment", "Transfer"])
        self.assertEqual(category_panels, category_tabs)
        self.assertEqual(body.count('class="category-type-panel active"'), 1)
        self.assertIn('data-category-type-tab="Expenditure">Expenditures</button>', body)
        self.assertIn('data-category-type-tab="Investment">Investments</button>', body)
        self.assertIn('data-category-type-tab="Transfer">Transfers</button>', body)
        self.assertIn("const categoryTypeTabs = Array.from", body)

    def test_transactions_pagination_controls_render_at_both_ends(self):
        body = self.client.get("/transactions").get_data(as_text=True)
        self.assertIn('<header class="transactions-page-header">', body)
        self.assertIn('data-table-pagination="top"', body)
        self.assertIn('data-table-pagination="bottom"', body)
        self.assertIn('id="transactions-page-size-top"', body)
        self.assertIn('id="transactions-page-size-bottom"', body)

    def test_subcategory_suggestions_include_all_categories_and_require_three_characters(self):
        from datetime import date

        session = DatabaseRepository().get_session()
        try:
            transaction = Transaction(
                date=date.today(),
                member="SMOKE MEMBER",
                account="Smoke SBI",
                account_type="Savings",
                description="Test transaction",
                type="Expenditure",
                amount=-10,
                category="Groceries",
                subcategory="Food",
                fill_type="Manual",
                comments="",
                user_id=self.user_id,
            )
            session.add_all([
                Category(Category="Groceries", subcategory="Food", type="Expenditure", user_id=self.user_id),
                Category(Category="Transport", subcategory="Fuel", type="Expenditure", user_id=self.user_id),
                Category(Category="Dining", subcategory="Food", type="Expenditure", user_id=self.user_id),
                Category(Category="Salary", subcategory="Bonus", type="Income", user_id=self.user_id),
                transaction,
            ])
            session.commit()
            transaction_id = transaction.id
        finally:
            session.close()

        month = date.today().strftime("%Y-%m")
        body = self.client.get(f"/transactions?month={month}").get_data(as_text=True)

        self.assertIn('role="listbox" data-subcategory-suggestions', body)
        self.assertIn(
            '<input id="transaction-edit-subcategory" name="subcategory" data-subcategory-input required',
            body,
        )
        self.assertIn('"category": "Dining", "subcategory": "Food"', body)
        self.assertIn('"category": "Groceries", "subcategory": "Food"', body)
        self.assertIn('"category": "Salary", "type": "Income"', body)
        self.assertIn('"category": "Salary", "subcategory": "Bonus", "type": "Income"', body)
        self.assertIn('data-transaction-type', body)
        self.assertIn('data-category-select', body)
        self.assertIn('choice.type === transactionType', body)
        self.assertIn(
            "const availableChoices = allSubcategoryChoices.filter(\n            (choice) => allowAnyType || choice.type === transactionType\n        );",
            body,
        )
        self.assertIn("transactionEditSubcategory.dataset.allowAnyType = 'true'", body)
        self.assertIn("typeSelect.value = choice.type", body)
        self.assertIn("updateCategoryOptions(categorySelect, choice.category)", body)
        self.assertIn("typeSelect.addEventListener('change'", body)
        self.assertIn("input.addEventListener('focus', () => updateSubcategorySuggestions(input, true))", body)
        self.assertIn("input.addEventListener('click', () => updateSubcategorySuggestions(input, true))", body)
        self.assertIn("`${choice.subcategory} — ${choice.category} (${choice.type})`", body)
        self.assertIn("`${choice.subcategory} — ${choice.category}`", body)
        self.assertIn("query.length >= 3", body)
        self.assertIn("transactionEditDialog.showModal()", body)
        self.assertIn("transactionEditComments.value = row.dataset.comments || ''", body)
        self.assertIn("categorySelect.value = choice.category", body)
        self.assertIn("transactionEditForm.addEventListener('submit'", body)
        self.assertIn("sessionStorage.setItem(key, input.value)", body)
        self.assertIn("input.value = savedValue", body)
        row = re.search(
            r'<tr data-transaction-id=".*?</tr>',
            body,
            re.DOTALL,
        ).group(0)
        self.assertIn('<td data-label="Category">Groceries</td>', row)
        self.assertIn('<td data-label="Subcategory">Food</td>', row)
        self.assertNotIn('data-subcategory-input', row)
        self.assertNotIn('data-category-select', row)
        self.assertNotIn('name="comments"', row)
        dialog = body.split('<dialog id="transaction-edit-dialog"', 1)[1].split("</dialog>", 1)[0]
        for field in ('name="type"', 'name="category"', 'name="subcategory"', 'name="comments"'):
            self.assertIn(field, dialog)
        for detail in ('date', 'member', 'account', 'account-type', 'description', 'fill-type', 'amount'):
            self.assertIn(f'data-edit-detail="{detail}"', dialog)

        response = self.client.post(
            f"/transactions/{transaction_id}/edit",
            data={"month": month, "subcategory": "Bonus", "type": "Income"},
        )
        self.assertEqual(response.status_code, 302)
        session = DatabaseRepository().get_session()
        try:
            updated = session.get(Transaction, transaction_id)
            self.assertEqual(updated.category, "Salary")
            self.assertEqual(updated.subcategory, "Bonus")
            self.assertEqual(updated.type, "Income")
        finally:
            session.close()

        response = self.client.post(
            f"/transactions/{transaction_id}/edit",
            data={"month": month, "category": "Dining", "subcategory": "Food"},
        )
        self.assertEqual(response.status_code, 302)
        session = DatabaseRepository().get_session()
        try:
            updated = session.get(Transaction, transaction_id)
            self.assertEqual(updated.category, "Dining")
            self.assertEqual(updated.subcategory, "Food")
            self.assertEqual(updated.type, "Income")
        finally:
            session.close()

        response = self.client.post(
            f"/transactions/{transaction_id}/edit",
            data={"month": month, "type": "Not a transaction type"},
            follow_redirects=True,
        )
        self.assertIn("Select a valid transaction type.", response.get_data(as_text=True))
        session = DatabaseRepository().get_session()
        try:
            updated = session.get(Transaction, transaction_id)
            self.assertEqual(updated.type, "Income")
        finally:
            session.close()

    def test_manual_transaction_infers_unique_subcategory_category(self):
        from datetime import date

        session = DatabaseRepository().get_session()
        try:
            account = Account(account_name="Smoke Account", account_type="Savings", user_id=self.user_id)
            member = Member(name="Smoke Member", user_id=self.user_id)
            session.add_all([
                Category(Category="Transport", subcategory="Fuel", type="Expenditure", user_id=self.user_id),
                account,
                member,
            ])
            session.commit()
            account_id = account.id
            member_id = member.id
        finally:
            session.close()

        response = self.client.post(
            "/transactions/manual",
            data={
                "date": date.today().isoformat(),
                "amount": "10",
                "description": "Manual fuel expense",
                "type": "Expenditure",
                "account_id": str(account_id),
                "member_id": str(member_id),
                "category": "Uncategorized",
                "subcategory": "fuel",
            },
        )
        self.assertEqual(response.status_code, 302)

        session = DatabaseRepository().get_session()
        try:
            transaction = session.query(Transaction).filter_by(
                user_id=self.user_id, description="Manual fuel expense"
            ).one()
            self.assertEqual(transaction.category, "Transport")
            self.assertEqual(transaction.subcategory, "fuel")
        finally:
            session.close()

    def test_dashboard_and_transactions_tabs_are_scoped_to_current_user(self):
        dashboard_body = self.client.get("/dashboard").get_data(as_text=True)
        transactions_body = self.client.get("/transactions").get_data(as_text=True)

        self.assertIn(f'data-tab-user="{self.user_id}"', dashboard_body)
        self.assertIn(f'data-tab-user="{self.user_id}"', transactions_body)
        self.assertIn('data-dash-tab="insights"', dashboard_body)
        self.assertIn('data-transaction-tab="view"', transactions_body)


class TestProfileSettings(LoggedInTestCase):
    """Profile email is the login identifier (besides username)."""

    def test_profile_tab_renders(self):
        response = self.client.get("/settings?tab=profile")
        body = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn('data-settings-tab="profile"', body)
        self.assertIn('id="profile-email"', body)

    def test_save_profile_email_enables_email_login(self):
        email = f"profile_{uuid.uuid4().hex[:8]}@example.com"
        response = self.client.post("/settings/profile", data={"email": email}, follow_redirects=False)
        self.assertEqual(response.status_code, 302)
        session = DatabaseRepository().get_session()
        try:
            user = session.get(User, self.user_id)
            self.assertEqual(user.email, email)
        finally:
            session.close()
        self.client.get("/logout")
        response = self.client.post(
            "/login",
            data={"username": email, "password": "SmokeTest123!"},
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 302, "login by saved profile email should succeed")


class TestInsights(LoggedInTestCase):
    """Smoke tests for monthly spend insights (service -> API + dashboard)."""

    def _seed(self, day: int, tx_type: str, amount: float, category: str, month_date):
        session = DatabaseRepository().get_session()
        try:
            session.add(Transaction(
                date=month_date.replace(day=day),
                member="SMOKE MEMBER",
                account="Smoke SBI",
                account_type="Savings",
                description=f"{category} test entry",
                type=tx_type,
                amount=-abs(amount) if tx_type in ("Expenditure", "Investment") else abs(amount),
                category=category,
                subcategory=category,
                fill_type="Manual",
                comments="",
                user_id=self.user_id,
            ))
            session.commit()
        finally:
            session.close()

    def setUp(self):
        super().setUp()
        from datetime import date, timedelta

        today = date.today()
        self.cur_month = today.strftime("%Y-%m")
        prev_day = today.replace(day=1) - timedelta(days=1)
        prev2_day = prev_day.replace(day=1) - timedelta(days=1)
        self.prev_month = prev_day.strftime("%Y-%m")

        self._seed(5, "Expenditure", 100, "Groceries", today)
        self._seed(6, "Expenditure", 500, "Rent", today)
        self._seed(1, "Income", 2000, "Salary", today)
        self._seed(5, "Expenditure", 300, "Food", prev_day)
        self._seed(5, "Expenditure", 250, "Food", prev2_day)

    def test_summary_api(self):
        response = self.client.get(f"/api/v1/insights/summary?month={self.cur_month}&user_id={self.user_id}")
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertAlmostEqual(data["totals"]["expenses"], 600.0)
        self.assertAlmostEqual(data["totals"]["income"], 2000.0)
        self.assertEqual(data["by_category"][0]["category"], "Rent")
        self.assertAlmostEqual(data["month_over_month"]["delta_pct"], 100.0)
        self.assertIn("top category", data["summary_text"])

    def test_trends_api(self):
        response = self.client.get(f"/api/v1/insights/trends?user_id={self.user_id}&month={self.cur_month}")
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(len(data["series"]), 6)
        total = sum(point["expenses"] for point in data["series"])
        self.assertAlmostEqual(total, 1150.0)

    def test_dashboard_renders_insights(self):
        body = self.client.get(f"/dashboard?month={self.cur_month}").get_data(as_text=True)
        self.assertIn("Insights", body)
        self.assertIn("top category", body)
        self.assertIn("Spending is up", body)


class TestCategorization(LoggedInTestCase):
    """Smoke tests for historical auto-classification of transactions."""

    def _seed_tx(self, day, tx_type, amount, category, subcategory, description):
        from datetime import date

        session = DatabaseRepository().get_session()
        today = date.today()
        try:
            session.add(Transaction(
                date=today.replace(day=day),
                member="SMOKE MEMBER",
                account="Smoke SBI",
                account_type="Savings",
                description=description,
                type=tx_type,
                amount=-abs(amount),
                category=category,
                subcategory=subcategory,
                fill_type="Manual",
                comments="",
                user_id=self.user_id,
            ))
            session.commit()
        finally:
            session.close()

    def setUp(self):
        super().setUp()
        self._seed_tx(3, "Expenditure", 111, "Groceries", "Online", "BigBasket order")
        self._seed_tx(4, "Expenditure", 112, "Groceries", "Online", "BigBasket order")
        self._seed_tx(5, "Expenditure", 113, "Groceries", "Online", "BigBasket order")
        self._seed_tx(6, "Expenditure", 114, "Groceries", "Online", "BigBasket order")
        self._seed_tx(10, "Expenditure", 31, "Software", "SaaS", "Office 365 subscription")
        self._seed_tx(11, "Expenditure", 32, "Software", "SaaS", "Office 365 subscription")
        self._seed_tx(12, "Expenditure", 33, "Software", "SaaS", "Office 365 subscription")
        self._seed_tx(14, "Expenditure", 45, "Uncategorized", "Uncategorized", "BigBasket monthly order")

    def test_suggestion_api(self):
        payload = {
            "user_id": self.user_id,
            "description": "BigBasket monthly order",
            "member": "SMOKE MEMBER",
            "account": "Smoke SBI",
            "type": "Expenditure",
        }
        response = self.client.post("/api/v1/suggestions/categorize", json=payload)
        self.assertEqual(response.status_code, 200)
        top = response.get_json()["suggestions"][0]
        self.assertEqual(top["category"], "Groceries")
        self.assertEqual(top["subcategory"], "Online")
        self.assertEqual(top["support"], 4)
        self.assertEqual(top["confidence"], 1.0)

    def test_auto_categorize_fills_uncategorized(self):
        session = DatabaseRepository().get_session()
        try:
            pending = session.query(Transaction).filter(
                Transaction.user_id == self.user_id,
                Transaction.category == "Uncategorized",
            ).first()
            pending_id = pending.id
        finally:
            session.close()

        response = self.client.post("/api/v1/suggestions/apply", json={"user_id": self.user_id})
        self.assertEqual(response.status_code, 200)
        report = response.get_json()
        self.assertEqual(report["considered"], 1)
        self.assertEqual(report["updated"], 1)

        session = DatabaseRepository().get_session()
        try:
            updated = session.get(Transaction, pending_id)
            self.assertEqual(updated.category, "Groceries")
            self.assertEqual(updated.subcategory, "Online")
        finally:
            session.close()

    def test_transactions_page_has_suggestion_ui(self):
        body = self.client.get("/transactions").get_data(as_text=True)
        self.assertIn("category-suggestion-hint", body)
        self.assertIn("Auto-categorize uncategorized", body)


class TestGmailSync(LoggedInTestCase):
    """Smoke tests for Drive backups and separate legacy Gmail integration."""

    def setUp(self):
        super().setUp()
        session = DatabaseRepository().get_session()
        try:
            self.member = Member(name="SMOKE MEMBER", user_id=self.user_id)
            self.account = Account(account_name="Smoke SBI", account_type="Savings", user_id=self.user_id)
            session.add(self.member)
            session.add(self.account)
            session.commit()
            self.account_id = self.account.id
            self.member_id = self.member.id
        finally:
            session.close()

    def test_service_account_includes_gmail_send_scope(self):
        from unittest.mock import patch

        from app.services import gmail_service

        with patch.object(
            gmail_service,
            "_load_creds_file",
            return_value=("GOOGLE_SERVICE_ACCOUNT_FILE", "unused.json"),
        ), patch(
            "google.oauth2.service_account.Credentials.from_service_account_file"
        ) as load_credentials, patch(
            "googleapiclient.discovery.build"
        ):
            gmail_service._get_service()

        scopes = load_credentials.call_args.kwargs["scopes"]
        self.assertIn("https://www.googleapis.com/auth/gmail.readonly", scopes)
        self.assertIn("https://www.googleapis.com/auth/gmail.send", scopes)

    def test_lists_newest_dated_drive_database_backups(self):
        from unittest.mock import MagicMock, patch

        from app.services import google_drive_service

        service = MagicMock()
        files = service.files.return_value
        files.list.return_value.execute.return_value = {
            "files": [
                {
                    "id": "older",
                    "name": "finance-manager-user-backup-20261202-120000.db",
                    "mimeType": "application/vnd.sqlite3",
                },
                {
                    "id": "newer",
                    "name": "finance-manager-user-backup-20261203-120000-123456.db",
                    "mimeType": "application/vnd.sqlite3",
                },
            ]
        }
        with patch.object(
            google_drive_service, "_get_drive_service", return_value=service
        ), patch.object(
            google_drive_service, "_find_backup_folder", return_value="folder-id"
        ):
            backups = google_drive_service.list_database_backups(object(), limit=100)

        self.assertEqual([backup["id"] for backup in backups], ["newer", "older"])
        self.assertEqual(files.list.call_args.kwargs["pageSize"], 100)

    def test_downloads_selected_drive_database_backup(self):
        from unittest.mock import MagicMock, patch

        from app.services import google_drive_service

        filename = "finance-manager-user-backup-20261203-120000-123456.db"
        expected_content = b"SQLite snapshot contents"
        service = MagicMock()
        service.files.return_value.get.return_value.execute.return_value = {
            "name": filename,
            "mimeType": "application/vnd.sqlite3",
            "size": str(len(expected_content)),
            "parents": ["folder-id"],
            "trashed": False,
        }
        downloader = MagicMock()
        downloader.next_chunk.side_effect = [(None, True)]

        with patch.object(
            google_drive_service, "_get_drive_service", return_value=service
        ), patch.object(
            google_drive_service, "_find_backup_folder", return_value="folder-id"
        ), patch(
            "googleapiclient.http.MediaIoBaseDownload"
        ) as create_downloader:
            def write_download(output, _request):
                output.write(expected_content)
                return downloader

            create_downloader.side_effect = write_download
            downloaded_filename, content = google_drive_service.download_database_backup(
                object(), "valid-file-id"
            )

        self.assertEqual(downloaded_filename, filename)
        self.assertEqual(content, expected_content)

    def test_drive_download_rejects_non_backup_file_ids(self):
        from unittest.mock import patch

        from app.services import google_drive_service

        with patch.object(
            google_drive_service, "_get_drive_service"
        ) as get_service:
            with self.assertRaises(ValueError):
                google_drive_service.download_database_backup(object(), "../not-an-id")
        get_service.assert_not_called()

    def test_drive_oauth_requests_only_drive_file_scope(self):
        from app.services.google_drive_service import DRIVE_OAUTH_SCOPES

        self.assertEqual(
            DRIVE_OAUTH_SCOPES,
            (
                "openid",
                "https://www.googleapis.com/auth/userinfo.email",
                "https://www.googleapis.com/auth/drive.file",
            ),
        )

    def test_drive_oauth_flow_receives_saved_pkce_verifier(self):
        from unittest.mock import MagicMock, patch

        from app.services import google_drive_service

        with patch(
            "google_auth_oauthlib.flow.Flow.from_client_secrets_file",
            return_value=MagicMock(),
        ) as create_flow:
            google_drive_service.create_google_drive_oauth_flow(
                "http://127.0.0.1:5000/settings/drive/oauth/callback",
                state="saved-state",
                code_verifier="saved-code-verifier",
            )

        self.assertEqual(
            create_flow.call_args.kwargs["code_verifier"], "saved-code-verifier"
        )

    def test_drive_api_disabled_error_is_recognized(self):
        import json
        from types import SimpleNamespace

        from app.services import google_drive_service

        error = SimpleNamespace(
            content=json.dumps(
                {
                    "error": {
                        "errors": [{"reason": "accessNotConfigured"}],
                    }
                }
            ).encode("utf-8")
        )
        other_error = SimpleNamespace(content=b'{"error":{"errors":[]}}')

        self.assertTrue(google_drive_service.is_drive_api_disabled(error))
        self.assertFalse(google_drive_service.is_drive_api_disabled(other_error))

    def test_uploads_database_archive_to_app_backup_folder(self):
        from unittest.mock import MagicMock, patch

        from app.services import google_drive_service

        service = MagicMock()
        service.files.return_value.create.return_value.execute.return_value = {
            "id": "uploaded-file"
        }
        filename = "finance-manager-user-backup-20261203-120000-123456.db"
        content = b"SQLite snapshot"
        with patch.object(
            google_drive_service, "_get_drive_service", return_value=service
        ), patch.object(
            google_drive_service, "_get_or_create_backup_folder", return_value="folder-id"
        ), patch("googleapiclient.http.MediaIoBaseUpload") as create_upload:
            result = google_drive_service.upload_database_backup(
                object(), filename, content
            )

        self.assertEqual(result["id"], "uploaded-file")
        create_upload.assert_called_once()
        self.assertEqual(
            service.files.return_value.create.call_args.kwargs["body"]["parents"],
            ["folder-id"],
        )

    def test_oauth_client_secret_alone_does_not_enable_legacy_gmail_sync(self):
        from unittest.mock import patch

        from app.services import gmail_service

        with patch.object(
            gmail_service,
            "_load_creds_file",
            return_value=("GOOGLE_OAUTH_CLIENT_SECRET_FILE", "client-secret.json"),
        ), patch("app.services.gmail_service.os.path.isfile", return_value=False):
            configured, reason = gmail_service.is_configured()

        self.assertFalse(configured)
        self.assertIn("data/gmail_token.json", reason)

    def test_drive_oauth_connect_requests_only_explicit_drive_scopes(self):
        from unittest.mock import MagicMock, patch

        self.client.get("/settings?tab=drive")
        with self.client.session_transaction() as browser_session:
            csrf_token = browser_session["settings_csrf_token"]

        flow = MagicMock()
        flow.authorization_url.return_value = (
            "https://accounts.google.com/o/oauth2/auth",
            "state-for-test",
        )
        flow.code_verifier = "test-pkce-code-verifier"
        with patch(
            "views.settings_view.google_drive_service.is_oauth_client_configured",
            return_value=(True, "ready"),
        ), patch(
            "views.settings_view.google_drive_service.create_google_drive_oauth_flow",
            return_value=flow,
        ) as create_flow:
            response = self.client.post(
                "/settings/drive/oauth/connect",
                data={"csrf_token": csrf_token},
            )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response.headers["Location"],
            "https://accounts.google.com/o/oauth2/auth",
        )
        self.assertTrue(
            create_flow.call_args.args[0].endswith("/settings/drive/oauth/callback")
        )
        flow.authorization_url.assert_called_once_with(
            access_type="offline",
            prompt="consent",
            include_granted_scopes="false",
        )
        with self.client.session_transaction() as browser_session:
            self.assertEqual(browser_session["drive_oauth_state"], "state-for-test")
            self.assertEqual(browser_session["drive_oauth_user_id"], self.user_id)
            encrypted_verifier = browser_session["drive_oauth_code_verifier"]
            self.assertNotEqual(encrypted_verifier, flow.code_verifier)

        from app.services import google_drive_service

        self.assertEqual(
            google_drive_service.decrypt_drive_oauth_code_verifier(encrypted_verifier),
            flow.code_verifier,
        )

    def test_drive_oauth_connect_requires_csrf_token(self):
        from unittest.mock import patch

        with patch(
            "views.settings_view.google_drive_service.is_oauth_client_configured",
            return_value=(True, "ready"),
        ), patch(
            "views.settings_view.google_drive_service.create_google_drive_oauth_flow"
        ) as create_flow:
            response = self.client.post(
                "/settings/drive/oauth/connect",
                follow_redirects=True,
            )

        self.assertIn(
            "Google Drive connection could not be verified",
            response.get_data(as_text=True),
        )
        create_flow.assert_not_called()

    def test_drive_oauth_callback_rejects_state_mismatch(self):
        body = self.client.get(
            "/settings/drive/oauth/callback?state=unexpected",
            follow_redirects=True,
        )
        self.assertIn(
            "Google Drive authorization could not be verified",
            body.get_data(as_text=True),
        )

    def test_drive_oauth_callback_saves_credentials_and_clears_old_gmail_token(self):
        from unittest.mock import MagicMock, patch

        credentials = MagicMock()
        credentials.refresh_token = "test-refresh-token"
        flow = MagicMock()
        flow.credentials = credentials
        flow.client_config = {"client_id": "test-client"}
        redirect_uri = "http://localhost/settings/drive/oauth/callback"
        session = DatabaseRepository().get_session()
        try:
            user = session.get(User, self.user_id)
            user.gmail_oauth_email = "old-gmail@example.com"
            user.gmail_oauth_credentials = "old-encrypted-token"
            session.commit()
        finally:
            session.close()
        with self.client.session_transaction() as browser_session:
            browser_session["drive_oauth_state"] = "valid-state"
            browser_session["drive_oauth_redirect_uri"] = redirect_uri
            browser_session["drive_oauth_user_id"] = self.user_id
            from app.services import google_drive_service

            browser_session["drive_oauth_code_verifier"] = (
                google_drive_service.encrypt_drive_oauth_code_verifier(
                    "test-pkce-code-verifier"
                )
            )

        with patch(
            "views.settings_view.google_drive_service.create_google_drive_oauth_flow",
            return_value=flow,
        ) as create_flow, patch(
            "views.settings_view.google_drive_service.verify_google_account_email",
            return_value="drive-user@example.com",
        ), patch(
            "views.settings_view.google_drive_service.encrypt_drive_oauth_credentials",
            return_value="encrypted-drive-token",
        ):
            response = self.client.get(
                "/settings/drive/oauth/callback?state=valid-state&code=sample"
            )

        self.assertEqual(response.status_code, 302)
        session = DatabaseRepository().get_session()
        try:
            user = session.get(User, self.user_id)
            self.assertEqual(user.drive_oauth_email, "drive-user@example.com")
            self.assertEqual(user.drive_oauth_credentials, "encrypted-drive-token")
            self.assertIsNone(user.gmail_oauth_email)
            self.assertIsNone(user.gmail_oauth_credentials)
        finally:
            session.close()
        flow.fetch_token.assert_called_once()
        self.assertEqual(
            create_flow.call_args.kwargs["code_verifier"],
            "test-pkce-code-verifier",
        )

    def test_drive_tab_renders(self):
        body = self.client.get("/settings?tab=drive").get_data(as_text=True)
        self.assertIn("Google Drive backups", body)
        self.assertIn("1. Link Google Drive", body)
        self.assertIn("2. Back up current user's database", body)
        self.assertIn("3. Restore current user's database", body)
        self.assertIn("Gmail is not accessed", body)
        self.assertNotIn("Download &amp; import statements", body)
        self.assertNotIn("Send test email", body)

    def test_save_gmail_address(self):
        address = f"{self.username}@example.com"
        response = self.client.post("/settings/gmail", data={"gmail_address": address})
        self.assertEqual(response.status_code, 302)
        session = DatabaseRepository().get_session()
        try:
            user = session.get(User, self.user_id)
            self.assertEqual(user.gmail_address, address)
        finally:
            session.close()

    def test_gmail_address_cannot_change_while_oauth_account_is_connected(self):
        session = DatabaseRepository().get_session()
        try:
            user = session.get(User, self.user_id)
            user.gmail_address = "connected@example.com"
            user.gmail_oauth_email = "connected@example.com"
            user.gmail_oauth_credentials = "encrypted-token"
            session.commit()
        finally:
            session.close()

        response = self.client.post(
            "/settings/gmail",
            data={"gmail_address": "different@example.com"},
            follow_redirects=True,
        )
        self.assertIn(
            "Disconnect the linked Gmail account before changing its address.",
            response.get_data(as_text=True),
        )
        session = DatabaseRepository().get_session()
        try:
            user = session.get(User, self.user_id)
            self.assertEqual(user.gmail_address, "connected@example.com")
            self.assertEqual(user.gmail_oauth_credentials, "encrypted-token")
        finally:
            session.close()

    def test_fetch_without_credentials_reports_not_configured(self):
        response = self.client.post(
            "/settings/gmail/fetch",
            data={
                "month": "2024-01",
                "account_id": str(self.account_id),
                "member_id": str(self.member_id),
            },
            follow_redirects=True,
        )
        body = response.get_data(as_text=True)
        self.assertIn("Gmail sync stopped", body)
        self.assertIn("No Google credentials configured", body)

    def test_guess_parsers_mapping(self):
        from app.services.statement_import import guess_parsers

        self.assertTrue(any("sbi" in pair[0] for pair in guess_parsers("SBI_Passbook_Jan.xlsx")))
        self.assertTrue(any("hdfc_cc" in pair[0] for pair in guess_parsers("HDFC_CC_Dec.pdf")))
        self.assertTrue(guess_parsers("Unknown_Bank_Statement.xlsx"))
        self.assertEqual(guess_parsers("notes.txt"), [])


class TestDisplayConventions(LoggedInTestCase):
    """Amounts render consistently, and obsolete Gmail import controls stay hidden."""

    def setUp(self):
        super().setUp()
        from datetime import date, timedelta

        today = date.today()
        self.cur_month = today.strftime("%Y-%m")
        self.cur_month_label = today.strftime("%B %Y")
        prev_day = today.replace(day=1) - timedelta(days=1)
        self.prev_month = prev_day.strftime("%Y-%m")
        self.prev_month_label = prev_day.strftime("%B %Y")

        session = DatabaseRepository().get_session()
        try:
            session.add(Transaction(
                date=today.replace(day=15),
                member="SMOKE MEMBER",
                account="Smoke SBI",
                account_type="Savings",
                description="Large transfer display check",
                type="Expenditure",
                amount=-1234567.5,
                category="Transfer",
                subcategory="Internal",
                fill_type="Manual",
                comments="",
                user_id=self.user_id,
            ))
            session.commit()
        finally:
            session.close()

    def test_transactions_page_comma_groups_amounts(self):
        body = self.client.get(f"/transactions?month={self.cur_month}").get_data(as_text=True)
        self.assertIn("\u20b9-1,234,567.50", body)  # ₹-1,234,567.50

    def test_dashboard_comma_groups_amounts(self):
        body = self.client.get(f"/dashboard?month={self.cur_month}").get_data(as_text=True)
        self.assertIn("1,234,567.50", body)

    def test_transactions_defaults_to_previous_month(self):
        body = self.client.get("/transactions").get_data(as_text=True)
        self.assertIn(f'value="{self.prev_month}"', body)

    def test_dashboard_defaults_to_previous_month(self):
        body = self.client.get("/dashboard").get_data(as_text=True)
        self.assertIn(f'value="{self.prev_month}"', body)

    def test_month_filters_submit_on_change_with_fallback_buttons(self):
        dashboard_body = self.client.get("/dashboard").get_data(as_text=True)
        transactions_body = self.client.get("/transactions").get_data(as_text=True)

        self.assertIn('id="dashboard-month" name="month" data-submit-on-change', dashboard_body)
        self.assertIn("data-submit-on-change", dashboard_body)
        self.assertIn('id="transactions-month" name="month" data-submit-on-change', transactions_body)
        self.assertIn("data-submit-on-change", transactions_body)
        self.assertIn(">View month</button>", dashboard_body)
        self.assertIn(">View month</button>", transactions_body)
        for month in (self.prev_month, self.cur_month):
            with self.subTest(month=month):
                self.assertIn(f'<option value="{month}"', dashboard_body)
                self.assertIn(f'<option value="{month}"', transactions_body)
        for label in (self.prev_month_label, self.cur_month_label):
            with self.subTest(label=label):
                self.assertIn(f">{label}</option>", dashboard_body)
                self.assertIn(f">{label}</option>", transactions_body)

    def test_gmail_settings_no_longer_exposes_statement_import(self):
        body = self.client.get("/settings?tab=gmail").get_data(as_text=True)
        self.assertNotIn('id="gmail-month"', body)
        self.assertNotIn('action="/settings/gmail/fetch"', body)


class TestFinGrid(LoggedInTestCase):
    """The dashboard 2x2 grid: grouped, sorted, populated for every type."""

    def setUp(self):
        super().setUp()
        from datetime import date

        today = date.today()
        self.cur_month = today.strftime("%Y-%m")
        day = today.replace(day=15)
        self.seed = [
            ("Expenditure", "Transport", "Refuel", "Petrol", -450.00),
            ("Expenditure", "Groceries", "Online", "Grocery app order", -250.50),
            ("Expenditure", "Groceries", "Fresh", "Market purchase", -120.00),
            ("Expenditure", "Groceries", "Online", "Second grocery order", -80.25),
            ("Income", "Salary", "Monthly", "Monthly salary", 50000.00),
            ("Investment", "Assets", "Mutual Fund", "MF SIP", -3000.00),
            ("Investment", "Assets", "Gold", "Gold purchase", -2000.00),
            ("Investment", "Fixed Deposit", "", "FD booking", -2500.00),
            ("Transfer", "Transfers", "From Others", "Inbound", 15000.00),
            ("Transfer", "Transfers", "To Others", "Outbound", -10000.00),
        ]
        session = DatabaseRepository().get_session()
        try:
            session.add(Member(name="SMOKE MEMBER", user_id=self.user_id))
            for tx_type, category, subcategory, description, amount in self.seed:
                session.add(Transaction(
                    date=day,
                    member="SMOKE MEMBER",
                    account="Smoke SBI",
                    account_type="Savings",
                    description=description,
                    type=tx_type,
                    amount=amount,
                    category=category,
                    subcategory=subcategory,
                    fill_type="Manual",
                    comments="",
                    user_id=self.user_id,
                ))
            session.commit()
        finally:
            session.close()

    def _body(self):
        return self.client.get(f"/dashboard?month={self.cur_month}").get_data(as_text=True)

    def _card_html(self, body, fin_type):
        match = re.search(
            f'<section class="card fin-card" data-fin-type="{fin_type}".*?</section>',
            body, re.S,
        )
        self.assertIsNotNone(match, f"missing {fin_type} card")
        return match.group(0)

    def test_investment_and_transfer_cards_render_items(self):
        # Regression: investments/transfers used to show totals but blank lists.
        body = self._body()
        for fin_type, marker in (
            ("Investment", 'data-amount="3000.00"'),
            ("Transfer", 'data-amount="15000.00"'),
            ("Expenditure", 'data-amount="450.00"'),
            ("Income", 'data-amount="50000.00"'),
        ):
            card = self._card_html(body, fin_type)
            self.assertIn("fin-item-check", card, f"{fin_type} card has no selectable items")
            self.assertIn(marker, card)

    def test_grouped_hierarchy_and_polish_elements(self):
        body = self._body()
        self.assertNotIn("Monthly Balances Overview", body)
        self.assertNotIn("fin-category-select", body)
        for fin_type in ("Expenditure", "Income", "Investment", "Transfer"):
            self.assertIn(f'data-fin-type="{fin_type}"', body)
        # Grouped category -> subcategory hierarchy with badges and progress bars.
        for marker in ("fin-groups", "fin-group-toggle", "fin-subs", "fin-sub-toggle",
                       "fin-badge", "fin-group-bar", "fin-collapse-toggle",
                       "fin-sub-collapse", "fin-item-desc", "fin-type-ribbon",
                       'data-fin-action="all"', 'data-fin-action="none"'):
            self.assertIn(marker, body)
        # One collapse toggle per category group and per named subcategory.
        exp = self._card_html(body, "Expenditure")
        self.assertEqual(
            exp.count('class="fin-collapse-toggle"'),
            exp.count('class="fin-group collapsed"'),
        )
        self.assertEqual(
            exp.count('class="fin-sub-collapse"'),
            exp.count('class="fin-sub-header"'),
        )
        # Final line items show the transaction description.
        self.assertIn("Market purchase", exp)
        # Subcategory with an empty name (Fixed Deposit) still renders its items.
        fd_card = self._card_html(body, "Investment")
        self.assertIn("Fixed Deposit", fd_card)
        self.assertIn('data-amount="2500.00"', fd_card)

    def test_descending_sort_orders(self):
        body = self._body()
        exp = self._card_html(body, "Expenditure")
        # Categories: Groceries (450.75) before Transport (450.00).
        self.assertLess(exp.index(">Groceries<"), exp.index(">Transport<"))
        # Subcategories: Online (330.75) before Fresh (120.00).
        self.assertLess(exp.index(">Online<"), exp.index(">Fresh<"))
        # Line items: 250.50 before 80.25 inside Online.
        self.assertLess(exp.index('data-amount="250.50"'), exp.index('data-amount="80.25"'))
        inv = self._card_html(body, "Investment")
        # Categories: Assets (5000) before Fixed Deposit (2500); subs: Mutual Fund before Gold.
        self.assertLess(inv.index(">Assets<"), inv.index(">Fixed Deposit<"))
        self.assertLess(inv.index(">Mutual Fund<"), inv.index(">Gold<"))
        trf = self._card_html(body, "Transfer")
        # Signed sort: positive From Others before negative To Others.
        self.assertLess(trf.index(">From Others<"), trf.index(">To Others<"))

    def test_group_and_card_totals_render(self):
        body = self._body()
        exp = self._card_html(body, "Expenditure")
        self.assertIn("₹450.75", exp)  # Groceries group total
        self.assertIn("₹330.75", exp)  # Online subcategory total
        # Metric cards summarize absolute totals, matching the grid cards.
        self.assertIn("₹900.75", body)   # Expenditure 900.75
        self.assertIn("₹7,500.00", body)  # Investments 7,500
        self.assertIn("₹5,000.00", body)  # Transfers net 15,000 - 10,000

    def test_transfer_card_keeps_signs_and_nets_out(self):
        body = self._body()
        trf = self._card_html(body, "Transfer")
        # To others is negative, from others is positive.
        self.assertIn('data-amount="-10000.00"', trf)
        self.assertIn('data-amount="15000.00"', trf)
        self.assertIn("₹-10,000.00", trf)  # To Others subcategory total
        self.assertIn("₹15,000.00", trf)   # From Others subcategory total
        # Grouped, they mostly cancel out: category total is the net.
        self.assertIn("₹5,000.00", trf)

    def test_grid_carries_trend_payload_and_scripts(self):
        body = self._body()
        self.assertIn('id="fin-grid-data"', body)
        self.assertIn('"labels"', body)
        self.assertIn('"All"', body)
        self.assertIn('"groups"', body)
        self.assertIn('chart.umd', body)
        self.assertIn('fin-grid.js', body)

    def test_dashboard_tabs(self):
        body = self._body()
        self.assertIn('class="dash-tabs"', body)
        self.assertIn('role="tab"', body)
        for name in ("insights", "grid", "graphs"):
            self.assertIn(f'data-dash-tab="{name}"', body)
            self.assertIn(f'data-dash-panel="{name}"', body)

    def test_graph_dropdowns_offer_category_series(self):
        body = self._body()
        self.assertIn('id="fin-member-filter"', body)
        self.assertIn('<option value="" selected>All members</option>', body)
        self.assertIn('<option value="SMOKE MEMBER">SMOKE MEMBER</option>', body)
        self.assertEqual(body.count('class="fin-chart-select"'), 4)
        exp_chart = re.search(
            r'<div class="fin-chart" data-fin-type="Expenditure">.*?</select>', body, re.S
        )
        self.assertIsNotNone(exp_chart)
        self.assertIn('<option value="All" selected>All</option>', exp_chart.group(0))
        self.assertIn('<option value="Groceries">', exp_chart.group(0))
        self.assertIn('<option value="Groceries|Online">', exp_chart.group(0))
        self.assertIn('<option value="Groceries|Fresh">', exp_chart.group(0))
        self.assertIn('<option value="Transport">', exp_chart.group(0))
        trf_chart = re.search(
            r'<div class="fin-chart" data-fin-type="Transfer">.*?</select>', body, re.S
        )
        self.assertIn('<option value="Transfers|To Others">', trf_chart.group(0))
        self.assertIn('<option value="Transfers|From Others">', trf_chart.group(0))

    def test_member_filter_payload_separates_trend_series(self):
        from datetime import date, timedelta

        previous = date.today().replace(day=1) - timedelta(days=1)
        session = DatabaseRepository().get_session()
        try:
            session.add(Member(name="OTHER MEMBER", user_id=self.user_id))
            session.add(Transaction(
                date=previous,
                member="OTHER MEMBER",
                account="Smoke SBI",
                account_type="Savings",
                description="Previous month groceries",
                type="Expenditure",
                amount=-42.50,
                category="Groceries",
                subcategory="Online",
                fill_type="Manual",
                comments="",
                user_id=self.user_id,
            ))
            session.commit()
        finally:
            session.close()

        body = self._body()
        payload_match = re.search(
            r'<script id="fin-grid-data" type="application/json">(.*?)</script>',
            body,
            re.DOTALL,
        )
        self.assertIsNotNone(payload_match)
        payload = json.loads(payload_match.group(1))
        expenditure = next(card for card in payload["cards"] if card["type"] == "Expenditure")
        previous_index = payload["labels"].index(previous.strftime("%Y-%m"))
        current_index = payload["labels"].index(self.cur_month)

        self.assertIn("OTHER MEMBER", payload["members"])
        self.assertEqual(expenditure["trend_by_member"]["OTHER MEMBER"]["Groceries"][previous_index], 42.5)
        self.assertEqual(expenditure["trend_by_member"]["SMOKE MEMBER"]["Groceries"][previous_index], 0.0)
        self.assertEqual(expenditure["trend_by_member"]["SMOKE MEMBER"]["Groceries"][current_index], 450.75)
        self.assertEqual(expenditure["trend"]["Groceries"][previous_index], 42.5)
        self.assertEqual(expenditure["trend"]["Groceries"][current_index], 450.75)

    def test_charts_separate_section_and_collapsed_defaults(self):
        body = self._body()
        # Categories and subcategories render collapsed by default.
        exp = self._card_html(body, "Expenditure")
        self.assertEqual(
            exp.count('class="fin-group collapsed"'),
            exp.count('class="fin-group-header"'),
        )
        self.assertEqual(
            exp.count('class="fin-sub collapsed"'),
            exp.count('class="fin-sub-header"'),
        )
        self.assertIn('aria-expanded="false"', exp)
        # Charts live in their own section, not inside the 2x2 cards.
        self.assertIn('fin-chart-grid', body)
        self.assertEqual(body.count('<canvas'), 4)
        for fin_type in ("Expenditure", "Income", "Investment", "Transfer"):
            self.assertNotIn('<canvas', self._card_html(body, fin_type))
        charts = re.search(r'<section class="card fin-charts".*?</section>', body, re.S)
        self.assertIsNotNone(charts)
        for fin_type in ("Expenditure", "Income", "Investment", "Transfer"):
            self.assertIn(f'data-fin-type="{fin_type}"', charts.group(0))


class TestOnboardingFlow(LoggedInTestCase):
    """Smoke tests for the first-run onboarding wizard."""

    def test_wizard_happy_path(self):
        body = self.client.get("/onboarding").get_data(as_text=True)
        self.assertIn("Your profile", body)

        self.assertEqual(self.client.post("/onboarding/step").status_code, 302)

        body = self.client.get("/onboarding").get_data(as_text=True)
        self.assertIn("Add your members", body)

        response = self.client.post("/onboarding/members", data={"name": "SMOKE MEMBER"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.post("/onboarding/step").status_code, 302)

        body = self.client.get("/onboarding").get_data(as_text=True)
        self.assertIn("Add your accounts", body)

        response = self.client.post(
            "/onboarding/accounts",
            data={"account_name": "Smoke SBI", "account_type": "Savings"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.post("/onboarding/step").status_code, 302)

        body = self.client.get("/onboarding").get_data(as_text=True)
        self.assertIn("Add your categories", body)

        response = self.client.post(
            "/onboarding/categories",
            data={"Category": "Groceries", "subcategory": "Food", "type": "Expenditure"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.post("/onboarding/step").status_code, 302)

        body = self.client.get("/onboarding").get_data(as_text=True)
        self.assertIn("Monthly budget", body)

        response = self.client.post("/onboarding/complete", data={"monthly_budget": "5000"})
        self.assertEqual(response.status_code, 302)

        body = self.client.get("/onboarding").get_data(as_text=True)
        self.assertIn("Setup complete", body)

    def test_member_required_before_advance(self):
        self.client.post("/onboarding/step")  # profile -> members
        response = self.client.post("/onboarding/step", follow_redirects=True)
        self.assertIn("Add at least one member to continue.", response.get_data(as_text=True))

    def test_dashboard_shows_setup_banner_until_complete(self):
        body = self.client.get("/dashboard").get_data(as_text=True)
        self.assertIn("Continue setup", body)

        self.client.post("/onboarding/members", data={"name": "SMOKE MEMBER"})
        self.client.post("/onboarding/accounts", data={"account_name": "Smoke SBI", "account_type": "Savings"})
        self.client.post("/onboarding/categories", data={"Category": "Groceries", "subcategory": "Food", "type": "Expenditure"})
        self.client.post("/onboarding/complete")

        body = self.client.get("/dashboard").get_data(as_text=True)
        self.assertNotIn("Continue setup", body)


class TestBackupRestore(LoggedInTestCase):
    def _csrf_token(self):
        self.client.get("/settings?tab=drive")
        with self.client.session_transaction() as browser_session:
            return browser_session["settings_csrf_token"]

    def _seed(self, session):
        from datetime import date

        session.add(Member(name="PHANI", user_id=self.user_id))
        session.add(Account(account_name="SBI", account_type="Savings", user_id=self.user_id))
        session.add(
            Category(
                Category="Groceries", subcategory="Online", type="Expenditure", user_id=self.user_id
            )
        )
        session.add(
            Transaction(
                date=date(2026, 8, 15),
                member="PHANI",
                account="SBI",
                account_type="Savings",
                description="Petrol",
                type="Expenditure",
                amount=-450.0,
                category="Transport",
                subcategory="Refuel",
                fill_type="Manual",
                comments="highway fill",
                user_id=self.user_id,
            )
        )
        session.commit()

    def test_backup_roundtrip_restores_data(self):
        from app.services import backup_service

        session = DatabaseRepository().get_session()
        try:
            self._seed(session)
            payload = backup_service.export_backup(session, self.user_id)
        finally:
            session.close()

        # Simulate a fresh device: wipe all data rows, then restore from the snapshot.
        session = DatabaseRepository().get_session()
        try:
            session.query(Transaction).filter_by(user_id=self.user_id).delete()
            session.query(Category).filter_by(user_id=self.user_id).delete()
            session.query(Account).filter_by(user_id=self.user_id).delete()
            session.query(Member).filter_by(user_id=self.user_id).delete()
            session.flush()
            counts = backup_service.import_backup(session, self.user_id, payload)
            session.commit()
        finally:
            session.close()

        self.assertEqual(counts["transactions"], 1)
        session = DatabaseRepository().get_session()
        try:
            tx = session.query(Transaction).filter_by(user_id=self.user_id).first()
            self.assertEqual(tx.description, "Petrol")
            self.assertEqual(tx.amount, -450.0)
            self.assertEqual(tx.date.isoformat(), "2026-08-15")
            self.assertEqual(tx.comments, "highway fill")
            self.assertEqual(session.query(Member).filter_by(user_id=self.user_id).count(), 1)
            self.assertEqual(session.query(Account).filter_by(user_id=self.user_id).count(), 1)
            self.assertEqual(session.query(Category).filter_by(user_id=self.user_id).count(), 1)
        finally:
            session.close()

    def test_rejects_invalid_backup_payload(self):
        from app.services import backup_service

        session = DatabaseRepository().get_session()
        try:
            with self.assertRaises(ValueError):
                backup_service.import_backup(session, self.user_id, {"schema_version": 999})
        finally:
            session.close()

    def test_settings_drive_tab_has_backup_and_restore(self):
        from unittest.mock import patch

        session = DatabaseRepository().get_session()
        try:
            user = session.get(User, self.user_id)
            user.drive_oauth_email = "restore-point@example.com"
            user.drive_oauth_credentials = "encrypted-token"
            session.commit()
        finally:
            session.close()

        with patch(
            "views.settings_view.google_drive_service.is_oauth_client_configured",
            return_value=(True, "Configured for test"),
        ), patch(
            "views.settings_view.google_drive_service.list_database_backups",
            return_value=[{"id": "file-id", "date": "2026-12-03 12:00:00"}],
        ) as list_backups:
            body = self.client.get("/settings?tab=drive").get_data(as_text=True)
        list_backups.assert_called_once()
        self.assertIn('action="/settings/backup/database"', body)
        self.assertIn('action="/settings/backup/database/restore"', body)
        self.assertIn('action="/settings/drive/oauth/connect"', body)
        self.assertIn("Link Google Drive", body)
        self.assertIn("Back up database", body)
        self.assertIn("Restore selected backup", body)
        self.assertIn("2026-12-03 12:00:00", body)
        self.assertIn("older Drive files are left untouched", body)
        self.assertIn("keeps the login and Drive link", body)
        self.assertNotIn('action="/settings/backup"', body)
        self.assertNotIn('action="/settings/restore"', body)
        self.assertNotIn("Download &amp; import statements", body)
        self.assertNotIn("Send test email", body)

    def test_settings_without_drive_tab_does_not_load_drive_backups(self):
        from unittest.mock import patch

        session = DatabaseRepository().get_session()
        try:
            user = session.get(User, self.user_id)
            user.drive_oauth_email = "restore-point@example.com"
            user.drive_oauth_credentials = "encrypted-token"
            session.commit()
        finally:
            session.close()

        with patch(
            "views.settings_view.google_drive_service.is_oauth_client_configured",
            return_value=(True, "ready"),
        ) as oauth_configured, patch(
            "views.settings_view.google_drive_service.list_database_backups",
            return_value=[
                {"id": "file-id", "date": "2026-12-04 10:00:00"}
            ],
        ) as list_backups:
            response = self.client.get("/settings")

        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertNotIn("2026-12-04 10:00:00", body)
        self.assertIn('data-drive-state-loaded="false"', body)
        self.assertIn("tab.dataset.driveStateLoaded !== 'true'", body)
        self.assertIn("window.location.assign(driveUrl.toString())", body)
        oauth_configured.assert_not_called()
        list_backups.assert_not_called()

    def test_database_backup_and_restore_require_csrf_tokens(self):
        backup_response = self.client.post(
            "/settings/backup/database", follow_redirects=True
        )
        self.assertIn(
            "Backup request could not be verified",
            backup_response.get_data(as_text=True),
        )

        restore_response = self.client.post(
            "/settings/backup/database/restore", follow_redirects=True
        )
        self.assertIn(
            "Restore request could not be verified",
            restore_response.get_data(as_text=True),
        )

    def test_database_backup_requires_drive_link(self):
        from unittest.mock import patch

        with patch(
            "views.settings_view.google_drive_service.is_token_encryption_configured",
            return_value=(True, "Configured for test"),
        ):
            response = self.client.post(
                "/settings/backup/database",
                data={"csrf_token": self._csrf_token()},
                follow_redirects=True,
            )
        self.assertIn(
            "Link Google Drive before creating a database backup.",
            response.get_data(as_text=True),
        )

    def test_database_backup_reports_drive_api_disabled_clearly(self):
        from unittest.mock import patch

        from googleapiclient.errors import HttpError
        from httplib2 import Response

        csrf_token = self._csrf_token()
        session = DatabaseRepository().get_session()
        try:
            user = session.get(User, self.user_id)
            user.drive_oauth_email = "drive-user@example.com"
            user.drive_oauth_credentials = "encrypted-token"
            session.commit()
        finally:
            session.close()

        error = HttpError(
            Response({"status": 403, "reason": "Forbidden"}),
            b'{"error":{"errors":[{"reason":"accessNotConfigured"}]}}',
        )
        with patch(
            "views.settings_view.google_drive_service.is_token_encryption_configured",
            return_value=(True, "ready"),
        ), patch(
            "views.settings_view.google_drive_service.upload_database_backup",
            side_effect=error,
        ):
            response = self.client.post(
                "/settings/backup/database",
                data={"csrf_token": csrf_token},
                follow_redirects=True,
            )

        body = response.get_data(as_text=True)
        self.assertIn("Google Drive API is disabled", body)
        self.assertIn("Enable it in Google Cloud Console", body)
        self.assertNotIn("<HttpError", body)

    def test_database_backup_rejects_files_over_drive_upload_limit(self):
        from unittest.mock import patch

        csrf_token = self._csrf_token()
        session = DatabaseRepository().get_session()
        try:
            user = session.get(User, self.user_id)
            user.drive_oauth_email = "smoke-limit@example.com"
            user.drive_oauth_credentials = "encrypted-test-token"
            session.commit()
        finally:
            session.close()

        with patch(
            "views.settings_view.google_drive_service.is_token_encryption_configured",
            return_value=(True, "Configured for test"),
        ), patch(
            "views.settings_view.google_drive_service.MAX_DATABASE_BACKUP_BYTES", 1
        ), patch(
            "views.settings_view.google_drive_service.upload_database_backup"
        ) as upload_backup:
            response = self.client.post(
                "/settings/backup/database",
                data={"csrf_token": csrf_token},
                follow_redirects=True,
            )

        self.assertIn("No backup was uploaded.", response.get_data(as_text=True))
        upload_backup.assert_not_called()

    def test_database_backup_uploads_credential_free_per_user_sqlite_file(self):
        import sqlite3
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from datetime import date

        csrf_token = self._csrf_token()
        other_user_id = None
        session = DatabaseRepository().get_session()
        try:
            self._seed(session)
            user = session.get(User, self.user_id)
            user.drive_oauth_email = "drive-backup@example.com"
            user.drive_oauth_credentials = "encrypted-test-token"
            other_user = User(
                username=f"other_{uuid.uuid4().hex[:8]}",
                email=f"other_{uuid.uuid4().hex[:8]}@example.com",
                hashed_password="other-user-secret-hash",
            )
            session.add(other_user)
            session.flush()
            other_user_id = other_user.id
            session.add(
                Transaction(
                    date=date(2026, 8, 15),
                    member="OTHER",
                    account="Other Account",
                    account_type="Savings",
                    description="Other user's private record",
                    type="Expenditure",
                    amount=-99.0,
                    category="Private",
                    subcategory="Private",
                    fill_type="Manual",
                    comments="",
                    user_id=other_user_id,
                )
            )
            session.commit()
        finally:
            session.close()

        try:
            with patch(
                "views.settings_view.google_drive_service.is_token_encryption_configured",
                return_value=(True, "Configured for test"),
            ), patch(
                "views.settings_view.google_drive_service.upload_database_backup"
            ) as upload_backup:
                response = self.client.post(
                    "/settings/backup/database",
                    data={"csrf_token": csrf_token},
                    follow_redirects=True,
                )

            self.assertIn("Per-user database backup saved to Google Drive", response.get_data(as_text=True))
            upload_backup.assert_called_once()
            call = upload_backup.call_args
            self.assertEqual(call.args[0].drive_oauth_email, "drive-backup@example.com")
            self.assertTrue(call.args[1].endswith(".db"))
            self.assertIsInstance(call.args[2], bytes)

            with tempfile.TemporaryDirectory() as directory:
                archive_path = Path(directory) / call.args[1]
                archive_path.write_bytes(call.args[2])
                connection = sqlite3.connect(archive_path)
                try:
                    users = connection.execute(
                        "SELECT id, username, email, hashed_password, gmail_address, "
                        "last_gmail_sync_at, gmail_oauth_email, gmail_oauth_credentials, "
                        "drive_oauth_email, drive_oauth_credentials FROM users"
                    ).fetchall()
                    self.assertEqual(
                        users,
                        [(self.user_id, None, None, None, None, None, None, None, None, None)],
                    )
                    transactions = connection.execute(
                        "SELECT user_id, description FROM transactions"
                    ).fetchall()
                    self.assertEqual(
                        transactions,
                        [(self.user_id, "Petrol")],
                    )
                finally:
                    connection.close()
        finally:
            if other_user_id is not None:
                cleanup_test_user(other_user_id)

    def test_sqlite_restore_replaces_only_current_user_finance_data(self):
        import tempfile
        from pathlib import Path

        from app.services import backup_service

        other_user_id = None
        session = DatabaseRepository().get_session()
        try:
            self._seed(session)
            user = session.get(User, self.user_id)
            user.drive_oauth_email = "restore@example.com"
            user.drive_oauth_credentials = "encrypted-drive-token"
            other_user = User(
                username=f"other_{uuid.uuid4().hex[:8]}",
                email=f"other_{uuid.uuid4().hex[:8]}@example.com",
                hashed_password="other-user-secret-hash",
            )
            session.add(other_user)
            session.flush()
            other_user_id = other_user.id
            session.add(
                Transaction(
                    description="Other user's unchanged row",
                    type="Expenditure",
                    amount=-1,
                    category="Private",
                    subcategory="Private",
                    fill_type="Manual",
                    user_id=other_user_id,
                )
            )
            session.commit()

            with tempfile.TemporaryDirectory() as directory:
                backup_path = Path(directory) / "snapshot.db"
                backup_service.export_user_sqlite_backup(
                    session, self.user_id, backup_path
                )
                transaction = (
                    session.query(Transaction).filter_by(user_id=self.user_id).first()
                )
                transaction.description = "Changed after backup"
                session.commit()

                counts = backup_service.import_user_sqlite_backup(
                    session, self.user_id, backup_path
                )
                session.commit()

            self.assertEqual(counts["transactions"], 1)
            restored = (
                session.query(Transaction).filter_by(user_id=self.user_id).first()
            )
            self.assertEqual(restored.description, "Petrol")
            restored_user = session.get(User, self.user_id)
            self.assertEqual(restored_user.username, self.username)
            self.assertEqual(
                restored_user.drive_oauth_credentials, "encrypted-drive-token"
            )
            other_row = (
                session.query(Transaction).filter_by(user_id=other_user_id).first()
            )
            self.assertEqual(other_row.description, "Other user's unchanged row")
        finally:
            session.close()
            if other_user_id is not None:
                cleanup_test_user(other_user_id)

    def test_sqlite_restore_rejects_invalid_file_without_changing_user_data(self):
        import tempfile
        from pathlib import Path

        from app.services import backup_service

        session = DatabaseRepository().get_session()
        try:
            self._seed(session)
            with tempfile.TemporaryDirectory() as directory:
                invalid_path = Path(directory) / "not-a-backup.db"
                invalid_path.write_text("not a sqlite database", encoding="utf-8")
                with self.assertRaises(ValueError):
                    backup_service.import_user_sqlite_backup(
                        session, self.user_id, invalid_path
                    )

            transaction = (
                session.query(Transaction).filter_by(user_id=self.user_id).first()
            )
            self.assertEqual(transaction.description, "Petrol")
        finally:
            session.close()

    def test_restore_route_uses_the_selected_drive_file(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        from app.services import backup_service

        csrf_token = self._csrf_token()
        session = DatabaseRepository().get_session()
        try:
            self._seed(session)
            user = session.get(User, self.user_id)
            user.drive_oauth_email = "restore@example.com"
            user.drive_oauth_credentials = "encrypted-drive-token"
            session.commit()

            with tempfile.TemporaryDirectory() as directory:
                backup_path = Path(directory) / "snapshot.db"
                backup_service.export_user_sqlite_backup(
                    session, self.user_id, backup_path
                )
                backup_content = backup_path.read_bytes()
                transaction = (
                    session.query(Transaction).filter_by(user_id=self.user_id).first()
                )
                transaction.description = "Changed after backup"
                session.commit()
        finally:
            session.close()

        with patch(
            "views.settings_view.google_drive_service.is_token_encryption_configured",
            return_value=(True, "ready"),
        ), patch(
            "views.settings_view.google_drive_service.download_database_backup",
            return_value=("finance-manager-user-backup-20261203-120000.db", backup_content),
        ) as download:
            response = self.client.post(
                "/settings/backup/database/restore",
                data={"csrf_token": csrf_token, "file_id": "selected-file"},
                follow_redirects=True,
            )

        self.assertIn("Database restored from", response.get_data(as_text=True))
        download.assert_called_once()
        self.assertEqual(download.call_args.args[1], "selected-file")
        session = DatabaseRepository().get_session()
        try:
            restored = (
                session.query(Transaction).filter_by(user_id=self.user_id).first()
            )
            self.assertEqual(restored.description, "Petrol")
        finally:
            session.close()

    def test_backup_requires_gmail_address(self):
        response = self.client.post("/settings/backup", follow_redirects=True)
        self.assertIn("Save your Gmail address", response.get_data(as_text=True))

    def test_backup_reports_unconfigured_gmail(self):
        session = DatabaseRepository().get_session()
        try:
            user = session.get(User, self.user_id)
            user.gmail_address = "smoke-backup@example.com"
            session.commit()
        finally:
            session.close()
        response = self.client.post("/settings/backup", follow_redirects=True)
        self.assertIn("Backup not sent", response.get_data(as_text=True))

    def test_restore_reports_unconfigured_gmail(self):
        response = self.client.post("/settings/restore", follow_redirects=True)
        self.assertIn("Restore not possible", response.get_data(as_text=True))


if __name__ == '__main__':
    unittest.main()
