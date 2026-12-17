from datetime import date, datetime, timedelta

from flask import Blueprint, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from app.models import Member, Onboarding, Transaction
from app.repository import DatabaseRepository
from app.services import insights_service, onboarding_service
from .month_filter import available_months

home_bp = Blueprint('home_bp', __name__, url_prefix='/')

@home_bp.route('/dashboard')
@login_required
def dashboard():
    repository = DatabaseRepository()
    user_id = current_user.get_id()
    requested_month = request.args.get('month', '')
    try:
        selected_month = datetime.strptime(requested_month, '%Y-%m').strftime('%Y-%m')
    except ValueError:
        # Start on the previous month: it is the last fully settled period.
        previous = date.today().replace(day=1) - timedelta(days=1)
        selected_month = previous.strftime('%Y-%m')

    transactions = [
        transaction
        for transaction in repository.get_all(Transaction)
        if str(transaction.user_id) == user_id
        and transaction.date
        and transaction.date.strftime('%Y-%m') == selected_month
    ]

    totals = {
        'income': 0.0,
        'expenses': 0.0,
        'investments': 0.0,
        'transfers': 0.0,
    }
    total_by_type = {
        'income': 'income',
        'expenditure': 'expenses',
        'expense': 'expenses',
        'investment': 'investments',
        'transfer': 'transfers',
    }
    for transaction in transactions:
        tx_type = (transaction.type or '').strip().lower()
        total_key = total_by_type.get(tx_type)
        if not total_key:
            continue
        # Transfers keep their sign so to/from others net out in the total;
        # the other metric cards summarize magnitude.
        if tx_type == 'transfer':
            totals[total_key] += float(transaction.amount or 0.0)
        else:
            totals[total_key] += abs(float(transaction.amount or 0.0))

    session = repository.get_session()
    try:
        month_options = available_months(session, current_user.id, selected_month)
        progress = onboarding_service.get_progress(session, user_id)
        insights = insights_service.dashboard_payload(session, user_id, selected_month)
        fin_grid = insights_service.financial_grid_payload(session, user_id, selected_month)
        member_names = {
            (member.name or "").strip()
            for member in session.query(Member).filter_by(user_id=current_user.id).all()
            if (member.name or "").strip()
        }
        member_names.update(fin_grid["members"])
    finally:
        session.close()

    return render_template(
        'dashboard.html',
        totals=totals,
        selected_month=selected_month,
        month_options=month_options,
        setup_complete=onboarding_service.is_complete(progress),
        insights=insights,
        fin_grid=fin_grid,
        members=sorted(member_names),
    )

@home_bp.route('/accounts')
def accounts_page():
    # The legacy manage-entities page is superseded by the settings tabs.
    return redirect(url_for('settings.settings', tab='accounts'))