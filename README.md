# FinanceManager

FinanceManager is a Flask personal-finance application with account and member management, manual and imported transactions, monthly insights, historical category suggestions, first-run onboarding, and Gmail backup/sync integration.

## Features

- **Authentication:** username or email login, registration, password hashing, and per-user data isolation
- **Onboarding:** guided profile, member, account, category, and monthly-budget setup
- **Dashboard:** monthly income, expenditure, investment, and transfer totals plus 6-month trends
- **Insights:** category and subcategory summaries, month-over-month comparisons, anomalies, and plain-language summaries
- **Transactions:** manual entry, edit/delete workflows, filters, duplicate protection, and category overrides
- **Imports:** SBI, HDFC, Axis, and HDFC credit-card parsers for supported Excel/PDF statement formats
- **Categorization:** ranked suggestions based on the current user's categorized history
- **Google Drive backups:** restricted OAuth link, timestamped per-user SQLite backups, and selected-snapshot restore

## Requirements

- Python 3.10 or newer
- A virtual environment
- Supported by the packages in `requirements.txt`

## Installation

```bash
git clone <repository-url>
cd FinanceManager

python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

On Windows (PowerShell):

```powershell
python -m venv venv
venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Copy the environment template and adjust it for the environment you intend to run:

```bash
cp .env.example .env.dev
```

The app loads `.env.dev`, `.env.qa`, or `.env.prod` according to `APP_ENV`:

| Variable | Purpose |
| --- | --- |
| `APP_ENV` | `dev`, `qa`, or `prod` |
| `ENVIRONMENT` | Environment label |
| `DATABASE_URL` | SQLAlchemy database URL |
| `SECRET_KEY` | Flask session signing key |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | Access-token lifetime setting |
| `ALGORITHM` | Token signing algorithm |
| `GOOGLE_SERVICE_ACCOUNT_FILE` | Optional path for the legacy server-side Gmail integration |
| `GOOGLE_OAUTH_CLIENT_SECRET_FILE` | Optional Google OAuth client JSON path used for Drive backups and legacy Gmail integration |

SQLite is the default. Example: `DATABASE_URL=sqlite:///./bank_data_dev.db`.

## Running the App

Using Make:

```bash
make dev
make qa
make prod
```

Using Python directly:

```bash
python run.py --env dev
python run.py --env qa
python run.py --env prod
```

If `--env` and `APP_ENV` are both omitted, `run.py` prompts for an environment in an interactive terminal. The development server is available at `http://127.0.0.1:5000` by default.

The database schema is created on startup. Existing SQLite databases receive additive migrations for legacy Gmail and Google Drive user columns.

## Main Routes

| Route | Description |
| --- | --- |
| `/login`, `/register`, `/logout` | Authentication |
| `/onboarding` | First-run setup wizard |
| `/dashboard` | Monthly totals and financial insights |
| `/transactions` | Transaction list, manual entry, and file import |
| `/settings` | Profile, entities, and Google Drive database backup/restore |
| `/api/v1/insights/*` | Monthly summary and trend APIs |
| `/api/v1/suggestions/*` | Historical category suggestion APIs |
| `/api/v1/transactions/*` | Transaction REST endpoints |
| `/api/v1/accounts/*` | Account REST endpoints |
| `/api/v1/categories/*` | Category REST endpoints |
| `/api/v1/members/*` | Member REST endpoints |
| `/api/v1/users/*` | User REST endpoints |

## Google Drive Backups

The Google Drive settings panel contains three actions: link Google Drive, back up the signed-in user's database, and restore a selected dated backup. Backups are uploaded manually to an app-created `FinanceManager Backups` folder. Each SQLite archive contains only the signed-in user's finance data; restore replaces their finance records while preserving their login and Drive connection.

To enable these actions:

1. Enable the Google Drive API in Google Cloud and create a **Web application** OAuth client.
2. Set `GOOGLE_OAUTH_CLIENT_SECRET_FILE` in the active `.env.<env>` file to the client JSON path outside the repository. Configure a strong, stable `SECRET_KEY` of at least 32 characters.
3. Add the app's exact callback URL (`<app-origin>/settings/drive/oauth/callback`) to the OAuth client's authorized redirect URIs.
4. Configure the OAuth consent screen and add your account as a test user if needed, then select **Link Google Drive** in **Settings > Google Drive**.

This per-user connection requests `openid`, `https://www.googleapis.com/auth/userinfo.email`, and `drive.file` only; the Drive backup and restore flow does not request Gmail message or send permissions. Drive tokens and the temporary PKCE verifier are encrypted using `SECRET_KEY`; keep that key stable, since changing it requires reconnecting Drive. Linking Drive does not revoke any earlier Gmail consent; revoke old FinanceManager Gmail access separately in your Google Account if desired.

Database backups use timestamped `.db` filenames. The restore selector shows up to the newest 100 backups and does not delete older Drive files. Uploads and restores are capped at 100 MiB. Legacy server-side Gmail statement-import and JSON backup/restore endpoints remain separate from this Drive flow; they may use `GOOGLE_SERVICE_ACCOUNT_FILE` or `data/gmail_token.json`.


## Testing

Run the smoke and feature tests from the project root:

```bash
make test
```

Equivalent direct command:

```bash
pytest -q
```

The tests cover public and authenticated page rendering, registration/login, profile updates, onboarding, transaction workflows, monthly insights, category suggestions, imports, and Google Drive backup/restore behavior.

## Project Structure

```text
run.py                  Flask app startup and environment selection
api/                    API blueprint route modules
views/                  Page and form route blueprints
app/models.py           SQLAlchemy models
app/database.py         Engine, sessions, and SQLite column migration
app/repository.py       Central database repository
app/services/           Insights, onboarding, Drive/Gmail integrations, backup, and categorization logic
app/services/parsers/   Bank statement parser implementations
templates/              Jinja HTML templates
static/                 CSS and JavaScript assets
data/                   Seed/import data and legacy Gmail download storage
test_run.py             Application smoke and feature tests
```

## Development Notes

- Add page handlers in `views/` and JSON endpoints in `api/`.
- Put persistence in `app/repository.py` or SQLAlchemy sessions in service modules, not ad hoc view/database access.
- Keep reusable business logic in `app/services/`.
- Preserve Flask blueprints and environment-specific database configuration.