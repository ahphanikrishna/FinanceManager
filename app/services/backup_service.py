"""Whole-database backup and restore.

The user's full dataset (members, accounts, categories, monthly balances,
onboarding state, and every transaction) is exported as a versioned JSON
document. Sending that document to their own Gmail mailbox lets them
restore the same data on any other device.
"""
import json
from datetime import date, datetime

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.engine import URL
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import Account, Balance, Category, Member, Onboarding, Transaction, User

SCHEMA_VERSION = 1
BACKUP_SUBJECT_PREFIX = "Finance Tracker backup"
DATABASE_BACKUP_SUBJECT_PREFIX = "Finance Tracker database backup"
_USER_DATA_MODELS = (Member, Account, Category, Balance, Onboarding, Transaction)


def export_backup(session, user_id):
    """Snapshot every data row owned by user_id as a JSON-safe dict."""
    user_id = int(user_id)
    members = session.query(Member).filter_by(user_id=user_id).order_by(Member.id).all()
    accounts = session.query(Account).filter_by(user_id=user_id).order_by(Account.id).all()
    categories = (
        session.query(Category).filter_by(user_id=user_id).order_by(Category.id).all()
    )
    balances = (
        session.query(Balance).filter_by(user_id=user_id).order_by(Balance.id).all()
    )
    onboarding = session.query(Onboarding).filter_by(user_id=user_id).first()
    transactions = (
        session.query(Transaction)
        .filter_by(user_id=user_id)
        .order_by(Transaction.id)
        .all()
    )

    return {
        "schema_version": SCHEMA_VERSION,
        "exported_at": datetime.now().isoformat(timespec="seconds"),
        "members": [{"name": member.name} for member in members],
        "accounts": [
            {"account_name": account.account_name, "account_type": account.account_type}
            for account in accounts
        ],
        "categories": [
            {
                "category": category.Category,
                "subcategory": category.subcategory,
                "type": category.type,
            }
            for category in categories
        ],
        "balances": [
            {
                "month": balance.month,
                "member": balance.member,
                "account_name": balance.account_name,
                "account_type": balance.account_type,
                "opening_balance": balance.opening_balance,
                "closing_balance": balance.closing_balance,
            }
            for balance in balances
        ],
        "onboarding": {
            "current_step": onboarding.current_step if onboarding else 0,
            "monthly_budget": onboarding.monthly_budget if onboarding else None,
            "completed_at": (
                onboarding.completed_at.isoformat()
                if onboarding and onboarding.completed_at
                else None
            ),
        },
        "transactions": [
            {
                "member": tx.member,
                "account": tx.account,
                "account_type": tx.account_type,
                "date": tx.date.isoformat() if tx.date else None,
                "description": tx.description,
                "type": tx.type,
                "amount": tx.amount,
                "category": tx.category,
                "subcategory": tx.subcategory,
                "fill_type": tx.fill_type,
                "comments": tx.comments,
            }
            for tx in transactions
        ],
    }


def export_backup_json(session, user_id):
    return json.dumps(export_backup(session, user_id), indent=2)


def export_user_sqlite_backup(session, user_id, destination_path):
    """Write a SQLite archive containing one user's data and no credentials."""
    user_id = int(user_id)
    if session.get(User, user_id) is None:
        raise ValueError("The user to back up does not exist.")

    backup_engine = create_engine(URL.create("sqlite", database=str(destination_path)))
    backup_session_factory = sessionmaker(bind=backup_engine)
    try:
        Base.metadata.create_all(backup_engine)
        with backup_session_factory.begin() as backup_session:
            backup_session.add(User(id=user_id))
            backup_session.flush()

            counts = {}
            for model in _USER_DATA_MODELS:
                rows = (
                    session.query(model)
                    .filter_by(user_id=user_id)
                    .order_by(model.id)
                    .all()
                )
                counts[model.__tablename__] = len(rows)
                for row in rows:
                    values = {
                        column.key: getattr(row, column.key)
                        for column in model.__table__.columns
                    }
                    backup_session.add(model(**values))
            return counts
    finally:
        backup_engine.dispose()


def import_user_sqlite_backup(session, user_id, source_path):
    """Replace one user's finance data from a credential-free SQLite archive."""
    source_engine = create_engine(
        URL.create(
            "sqlite",
            database=f"file:{source_path}?mode=ro",
            query={"uri": "true"},
        )
    )
    source_session = None
    try:
        expected_tables = {"users"}.union(
            model.__tablename__ for model in _USER_DATA_MODELS
        )
        actual_tables = set(inspect(source_engine).get_table_names())
        if not expected_tables.issubset(actual_tables):
            raise ValueError("The selected file is not a Finance Manager database backup.")

        with source_engine.connect() as source_connection:
            user_ids = source_connection.execute(
                text("SELECT id FROM users ORDER BY id")
            ).scalars().all()
            if len(user_ids) != 1 or user_ids[0] is None:
                raise ValueError("The database backup must contain exactly one user.")
            source_user_id = user_ids[0]

            for model in _USER_DATA_MODELS:
                table_name = model.__tablename__
                other_user_rows = source_connection.execute(
                    text(
                        f'SELECT COUNT(*) FROM "{table_name}" '
                        "WHERE user_id IS NULL OR user_id != :user_id"
                    ),
                    {"user_id": source_user_id},
                ).scalar_one()
                if other_user_rows:
                    raise ValueError("The database backup contains unrelated user data.")

        source_session = sessionmaker(bind=source_engine)()
        payload = export_backup(source_session, source_user_id)
        return import_backup(session, user_id, payload)
    except SQLAlchemyError as error:
        raise ValueError(
            "The selected file is not a valid Finance Manager database backup."
        ) from error
    finally:
        if source_session is not None:
            source_session.close()
        source_engine.dispose()


def import_backup(session, user_id, payload):
    """Replace the user's data with an exported backup. Returns row counts.

    Raises ValueError for payloads that are not Finance Tracker backups.
    """
    if not isinstance(payload, dict) or payload.get("schema_version") != SCHEMA_VERSION:
        raise ValueError("Not a valid Finance Tracker backup file.")
    user_id = int(user_id)

    # Restore = replace: wipe the user's data, then re-insert the snapshot.
    session.query(Transaction).filter_by(user_id=user_id).delete()
    session.query(Balance).filter_by(user_id=user_id).delete()
    session.query(Category).filter_by(user_id=user_id).delete()
    session.query(Account).filter_by(user_id=user_id).delete()
    session.query(Member).filter_by(user_id=user_id).delete()
    onboarding = session.query(Onboarding).filter_by(user_id=user_id).first()
    if onboarding is not None:
        session.delete(onboarding)
    session.flush()

    for entry in payload.get("members", []):
        session.add(Member(user_id=user_id, name=entry.get("name")))
    for entry in payload.get("accounts", []):
        session.add(
            Account(
                user_id=user_id,
                account_name=entry.get("account_name"),
                account_type=entry.get("account_type"),
            )
        )
    for entry in payload.get("categories", []):
        session.add(
            Category(
                user_id=user_id,
                Category=entry.get("category"),
                subcategory=entry.get("subcategory"),
                type=entry.get("type"),
            )
        )
    for entry in payload.get("balances", []):
        session.add(
            Balance(
                user_id=user_id,
                month=entry.get("month"),
                member=entry.get("member"),
                account_name=entry.get("account_name"),
                account_type=entry.get("account_type"),
                opening_balance=entry.get("opening_balance") or 0.0,
                closing_balance=entry.get("closing_balance") or 0.0,
            )
        )

    obs = payload.get("onboarding") or {}
    completed_raw = obs.get("completed_at")
    session.add(
        Onboarding(
            user_id=user_id,
            current_step=obs.get("current_step") or 0,
            monthly_budget=obs.get("monthly_budget"),
            completed_at=datetime.fromisoformat(completed_raw) if completed_raw else None,
        )
    )

    for entry in payload.get("transactions", []):
        raw_date = entry.get("date")
        session.add(
            Transaction(
                user_id=user_id,
                member=entry.get("member"),
                account=entry.get("account"),
                account_type=entry.get("account_type"),
                date=date.fromisoformat(raw_date) if raw_date else None,
                description=entry.get("description"),
                type=entry.get("type"),
                amount=entry.get("amount"),
                category=entry.get("category") or "Uncategorized",
                subcategory=entry.get("subcategory") or "Uncategorized",
                fill_type=entry.get("fill_type") or "M",
                comments=entry.get("comments") or "",
            )
        )

    return {
        "members": len(payload.get("members", [])),
        "accounts": len(payload.get("accounts", [])),
        "categories": len(payload.get("categories", [])),
        "balances": len(payload.get("balances", [])),
        "transactions": len(payload.get("transactions", [])),
    }
