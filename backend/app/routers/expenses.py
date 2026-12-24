import math
from datetime import date, datetime
from decimal import Decimal

import sqlalchemy as sa
from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy.orm import selectinload

from app.deps import CurrentUser, DbSession
from app.models import Expense, ExpenseItem, Image, Place, Trip
from app.schemas import (
    ExpenseConfirm,
    ExpenseCreate,
    ExpenseGroupOut,
    ExpenseOut,
    ExpensePageOut,
    ExpenseSummaryOut,
    ExpenseUpdate,
    MerchantTotal,
    RateOut,
)
from app.serialize import expense_out, place_out, spend_out
from app.services import fx
from app.services.expenses import (
    apply_conversion,
    attach_to_visit,
    create_expense,
    day_changed,
    rate_is_settled,
    reprice_for_new_day,
    rescale_for_currency,
    resolve_where,
)
from app.services.localtime import MAX_OFFSET_MINUTES, local_now
from app.services.money import convert_minor, to_minor

router = APIRouter(prefix="/expenses", tags=["expenses"])

_spent = sa.func.coalesce(Expense.spent_at, Expense.created_at)


def _range_filter(query, user_id: int, date_from: datetime | None, date_to: datetime | None):
    query = query.where(Expense.user_id == user_id)
    if date_from:
        query = query.where(_spent >= date_from)
    if date_to:
        query = query.where(_spent < date_to)
    return query


def _search_filter(query, q: str | None):
    """Match a typed term against the three things an expense row shows: the
    description, the merchant text, and the resolved place's name.

    Substring, case-insensitive, and the term is taken literally — a ``%`` or
    ``_`` someone types is a character to find, not a wildcard.
    """
    term = (q or "").strip()
    if not term:
        return query
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    pattern = f"%{escaped}%"
    return query.outerjoin(Place, Expense.place_id == Place.id).where(
        sa.or_(
            Expense.description.ilike(pattern, escape="\\"),
            Expense.merchant.ilike(pattern, escape="\\"),
            Place.name.ilike(pattern, escape="\\"),
        )
    )


def _group_key_py(expense: Expense) -> str:
    """Python-side mirror of ``_group_key_sql``, for bucketing fetched rows."""
    if expense.place_id is not None:
        return f"p:{expense.place_id}"
    merchant = (expense.merchant or "").strip()
    if merchant:
        return f"m:{merchant.lower()}"
    return f"e:{expense.id}"


async def _get_owned(db: DbSession, user_id: int, expense_id: int) -> Expense:
    expense = await db.scalar(
        sa.select(Expense)
        .where(Expense.id == expense_id, Expense.user_id == user_id)
        .options(selectinload(Expense.items), selectinload(Expense.place))
    )
    if expense is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Expense not found")
    return expense


@router.get("", response_model=list[ExpenseOut])
async def list_expenses(
    user: CurrentUser,
    db: DbSession,
    date_from: datetime | None = Query(default=None),
    date_to: datetime | None = Query(default=None),
    needs_review: bool | None = Query(default=None),
    q: str | None = Query(default=None, max_length=120),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
):
    query = _range_filter(
        sa.select(Expense).options(selectinload(Expense.items), selectinload(Expense.place)),
        user.id,
        date_from,
        date_to,
    )
    if needs_review is not None:
        query = query.where(Expense.needs_review.is_(needs_review))
    query = _search_filter(query, q)
    result = await db.execute(query.order_by(_spent.desc()).limit(limit).offset(offset))
    return [expense_out(expense) for expense in result.scalars()]


@router.get("/grouped", response_model=ExpensePageOut)
async def list_expenses_grouped(
    user: CurrentUser,
    db: DbSession,
    date_from: datetime | None = Query(default=None),
    date_to: datetime | None = Query(default=None),
    needs_review: bool | None = Query(default=None),
    q: str | None = Query(default=None, max_length=120),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=15, ge=1, le=50),
):
    """The "All expenses" list, most recent first, paginated over raw
    expenses (not groups) so a page always covers the same slice of time.

    A place's history never jumps the queue: only expenses that already
    fall consecutively in that date order — a back-to-back run at the same
    place, or with the same typed merchant text — collapse into one
    section. A place visited again after other spending in between gets a
    fresh section at its new position instead of pulling the earlier visit
    forward with it.

    ``q`` searches description, merchant and place name. Grouping is unchanged
    by it — runs still collapse only where they are consecutive, now within the
    matching expenses.
    """

    def _filtered(query):
        query = _range_filter(query, user.id, date_from, date_to)
        if needs_review is not None:
            query = query.where(Expense.needs_review.is_(needs_review))
        return _search_filter(query, q)

    total = await db.scalar(
        sa.select(sa.func.count()).select_from(_filtered(sa.select(Expense.id)).subquery())
    )
    total = total or 0

    query = _filtered(
        sa.select(Expense).options(selectinload(Expense.items), selectinload(Expense.place))
    )
    rows = (
        await db.execute(
            query.order_by(_spent.desc()).limit(page_size).offset((page - 1) * page_size)
        )
    ).scalars()

    groups: list[ExpenseGroupOut] = []
    run_keys: list[str] = []
    for expense in rows:
        key = _group_key_py(expense)
        if run_keys and run_keys[-1] == key:
            groups[-1].expenses.append(expense_out(expense))
        else:
            run_keys.append(key)
            groups.append(
                ExpenseGroupOut(
                    place=place_out(expense.place),
                    merchant=expense.merchant if expense.place is None else None,
                    expenses=[expense_out(expense)],
                )
            )

    return ExpensePageOut(
        groups=groups,
        page=page,
        page_size=page_size,
        total=total,
        total_pages=max(1, math.ceil(total / page_size)),
    )


@router.post("", response_model=ExpenseOut, status_code=201)
async def add_expense(
    body: ExpenseCreate,
    user: CurrentUser,
    db: DbSession,
    tz_offset_minutes: int = Query(
        default=0,
        ge=-MAX_OFFSET_MINUTES,
        le=MAX_OFFSET_MINUTES,
        description="Your UTC offset, for dating an expense that was sent without a time",
    ),
):
    """Log spending with no receipt photo — cash, a tip, a fare, a split bill.

    Also how a photo the vision model didn't read as a receipt becomes one: pass
    its image_id and the expense is recorded exactly as if the model had read it
    correctly, receipt icon and photo link included.
    """
    currency = body.currency.upper()
    source = "manual"
    image_id = None
    if body.image_id is not None:
        image = await db.get(Image, body.image_id)
        if image is None or image.user_id != user.id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Image not found")
        already = await db.scalar(sa.select(Expense.id).where(Expense.image_id == image.id))
        if already is not None:
            raise HTTPException(status.HTTP_409_CONFLICT, "This photo already has an expense")
        image_id = image.id
        source = "receipt"
    expense = await create_expense(
        db,
        user,
        total_minor=to_minor(body.total, currency) or 0,
        currency=currency,
        description=body.description,
        merchant=body.merchant,
        place_id=body.place_id,
        # Stored times are local wall clocks (`app.services.localtime`), so
        # "now" is the uploader's wall clock, not the server's instant.
        spent_at=body.spent_at or local_now(tz_offset_minutes),
        note=body.note,
        tax_minor=to_minor(body.tax, currency),
        tip_minor=to_minor(body.tip, currency),
        image_id=image_id,
        source=source,
        fx_rate=body.fx_rate,
    )
    for item in body.items:
        db.add(
            ExpenseItem(
                expense_id=expense.id,
                name=item.name,
                qty=item.qty,
                amount_minor=to_minor(item.amount, currency) or 0,
            )
        )
    await db.commit()
    return expense_out(await _get_owned(db, user.id, expense.id))


@router.get("/summary", response_model=ExpenseSummaryOut)
async def expense_summary(
    user: CurrentUser,
    db: DbSession,
    date_from: datetime | None = Query(default=None),
    date_to: datetime | None = Query(default=None),
):
    expenses = (
        (await db.execute(_range_filter(sa.select(Expense), user.id, date_from, date_to)))
        .scalars()
        .all()
    )
    # Grouped the way the list groups them: the same shop typed in a different
    # case is one merchant. The label shown is the first spelling met.
    merchant_key = sa.func.lower(sa.func.trim(Expense.merchant))
    merchant_total = sa.func.sum(sa.func.coalesce(Expense.base_total_minor, 0))
    merchants_q = _range_filter(
        sa.select(sa.func.min(Expense.merchant), merchant_total, sa.func.count())
        .where(Expense.merchant.isnot(None), sa.func.trim(Expense.merchant) != "")
        .group_by(merchant_key)
        .order_by(merchant_total.desc())
        .limit(25),
        user.id,
        date_from,
        date_to,
    )
    by_merchant = [
        MerchantTotal(
            merchant=row[0],
            base_currency=user.preferred_currency,
            base_total_minor=row[1] or 0,
            count=row[2],
        )
        for row in (await db.execute(merchants_q)).all()
    ]
    return ExpenseSummaryOut(
        spend=spend_out(list(expenses), user.preferred_currency),
        by_merchant=by_merchant,
        needs_review_count=sum(1 for e in expenses if e.needs_review),
    )


@router.get("/rate", response_model=RateOut)
async def quote_rate(
    user: CurrentUser,
    db: DbSession,
    from_currency: str = Query(min_length=3, max_length=3),
    amount: Decimal | None = Query(default=None, gt=0),
    on: date | None = Query(
        default=None, description="The day the money was spent; today when left out"
    ),
):
    """The rate into the user's base currency, for prefilling the UI.

    Pass ``on`` to preview what saving an expense for that day would use.
    """
    to_currency = user.preferred_currency.upper()
    rate = await fx.get_rate(db, from_currency, to_currency, on=on)
    await db.commit()
    converted = None
    if rate is not None and amount is not None:
        converted = convert_minor(
            to_minor(amount, from_currency), from_currency, to_currency, rate
        )
    return RateOut(
        from_currency=from_currency.upper(),
        to_currency=to_currency,
        rate=float(rate) if rate is not None else None,
        converted_minor=converted,
    )


@router.post("/{expense_id}/confirm", response_model=ExpenseOut)
async def confirm_expense(
    expense_id: int, body: ExpenseConfirm, user: CurrentUser, db: DbSession
):
    """Accept the suggested conversion, or override the rate the user actually got."""
    expense = await _get_owned(db, user.id, expense_id)
    rate = body.fx_rate if body.fx_rate is not None else expense.fx_rate
    if rate is None:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "No exchange rate available — provide fx_rate",
        )
    # Accepting the suggested rate confirms it without making it a typed one.
    await apply_conversion(
        db,
        expense,
        user.preferred_currency,
        rate=rate,
        rate_is_manual=True,
        rate_source=None if body.fx_rate is not None else (expense.fx_rate_source or "api"),
    )
    await db.commit()
    return expense_out(expense)


@router.patch("/{expense_id}", response_model=ExpenseOut)
async def update_expense(
    expense_id: int, body: ExpenseUpdate, user: CurrentUser, db: DbSession
):
    expense = await _get_owned(db, user.id, expense_id)
    # `null` means "clear this" only when the key was actually sent; an absent
    # key leaves the field alone.
    sent = body.model_fields_set
    # Read before anything below rewrites them
    settled = rate_is_settled(expense)
    previous_spent_at, previous_source = expense.spent_at, expense.fx_rate_source
    if body.description is not None or "description" in sent:
        expense.description = body.description or None
    if "place_id" in sent:
        where_name = body.merchant if body.merchant is not None else expense.merchant
        expense.place_id, expense.merchant = await resolve_where(
            db, user, body.place_id, where_name
        )
    elif body.merchant is not None:
        expense.merchant = body.merchant or None
    if body.spent_at is not None:
        expense.spent_at = body.spent_at
        # The user's own answer now — a photo's date, misread or later fixed,
        # no longer gets to move it.
        expense.spent_at_source = "manual"
        await attach_to_visit(db, expense, reattach=True)
    currency_changed = body.currency is not None and body.currency.upper() != expense.currency
    if currency_changed:
        old_currency = expense.currency
        expense.currency = body.currency.upper()
        # Keep the same amount in the new money's units, unless a new total is
        # sent alongside, which overwrites it just below.
        rescale_for_currency(expense, old_currency)
    if body.total is not None:
        expense.total_minor = to_minor(body.total, expense.currency) or 0
    if body.note is not None or "note" in sent:
        expense.note = body.note or None
    # Any change to amount, currency or rate re-derives the base-currency total.
    # A new currency invalidates the stored rate, so look a fresh one up unless
    # the user supplied theirs.
    same_pair = not currency_changed and body.fx_rate is None
    if same_pair and not settled and day_changed(previous_spent_at, expense.spent_at):
        # Uses the amount set above, so a new total sent alongside is covered
        await reprice_for_new_day(db, expense, user.preferred_currency, previous_spent_at)
    elif currency_changed or body.total is not None or body.fx_rate is not None:
        source = None
        if body.fx_rate is not None:
            rate, manual = body.fx_rate, True
        elif currency_changed:
            rate, manual = None, False
        elif settled:
            # A new amount (the edit sheet sends one on every save) does not
            # un-confirm the rate, nor turn an accepted one into a typed one
            rate, manual, source = expense.fx_rate, True, previous_source
        else:
            rate, manual = expense.fx_rate, False
        await apply_conversion(
            db,
            expense,
            user.preferred_currency,
            rate=rate,
            rate_is_manual=manual,
            rate_source=source,
        )
    await db.commit()
    if "place_id" in sent:
        # The session keeps objects unexpired on commit, so a changed link
        # would otherwise serialize from the stale relationship
        await db.refresh(expense, attribute_names=["place"])
    return expense_out(expense)


@router.delete("/{expense_id}", status_code=204)
async def delete_expense(expense_id: int, user: CurrentUser, db: DbSession):
    expense = await _get_owned(db, user.id, expense_id)
    # Trips are defined by their bounding expenses, so deleting one would leave
    # the trip without an edge. Say so instead of failing on the constraint.
    bounding = await db.scalar(
        sa.select(Trip).where(
            Trip.user_id == user.id,
            sa.or_(Trip.start_expense_id == expense.id, Trip.end_expense_id == expense.id),
        )
    )
    if bounding is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"This expense marks the start or end of “{bounding.title}” — "
            "change that trip's bounds first",
        )
    await db.delete(expense)
    await db.commit()
