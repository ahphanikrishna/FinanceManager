from datetime import date, datetime, timedelta

from sqlalchemy import func

from app.models import Transaction


def available_months(session, user_id, selected_month):
    first_transaction, last_transaction = (
        session.query(func.min(Transaction.date), func.max(Transaction.date))
        .filter(Transaction.user_id == user_id)
        .one()
    )

    current_month = date.today().replace(day=1)
    previous_month = (current_month - timedelta(days=1)).replace(day=1)
    start_month = min(
        first_transaction.replace(day=1) if first_transaction else previous_month,
        previous_month,
    )
    end_month = max(
        last_transaction.replace(day=1) if last_transaction else current_month,
        current_month,
    )

    months = []
    month = start_month
    while month <= end_month:
        months.append(month)
        if month.month == 12:
            month = month.replace(year=month.year + 1, month=1)
        else:
            month = month.replace(month=month.month + 1)

    selected_date = datetime.strptime(selected_month, "%Y-%m").date().replace(day=1)
    if selected_date not in months:
        months.append(selected_date)
        months.sort()

    return [
        {"value": month.strftime("%Y-%m"), "label": month.strftime("%B %Y")}
        for month in months
    ]
