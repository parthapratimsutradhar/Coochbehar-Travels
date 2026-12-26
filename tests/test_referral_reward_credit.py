from datetime import datetime, timedelta
from decimal import Decimal
from concurrent.futures import ThreadPoolExecutor
import os
from threading import Barrier
import uuid

import app.models
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.enums import (
    AccountRole,
    BookingSource,
    BookingStatus,
    FinancialTransactionCategory,
    ReferralStatus,
    TourType,
)
from app.models.account import Account
from app.models.base import Base
from app.models.booking import Booking
from app.models.financial_account import FinancialAccount
from app.models.financial_transaction import FinancialTransaction
from app.models.financial_transaction_entry import FinancialTransactionEntry
from app.models.referral import Referral
from app.models.referral_reward_history import ReferralRewardHistory
from app.schemas.referral import ReferralManualUpdateRequest
from app.services.booking_service import BookingService
from app.services.financial_transaction_service import FinancialTransactionService
from app.services.referral_service import ReferralService
from app.services.wallet_service import WalletService


@pytest.fixture
def db():
    database_url = os.getenv("REFERRAL_TEST_DATABASE_URL", "sqlite:///:memory:")
    url = make_url(database_url)
    if url.get_backend_name() == "sqlite":
        if url.database not in (None, "", ":memory:"):
            raise RuntimeError("Referral tests only allow an in-memory SQLite database.")
        engine = create_engine(
            database_url,
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
    elif (
        url.get_backend_name() == "postgresql"
        and url.host in {"localhost", "127.0.0.1", "::1"}
        and (url.database or "").lower().startswith(("test_", "referral_test"))
    ):
        engine = create_engine(database_url, pool_pre_ping=True)
    else:
        raise RuntimeError(
            "REFERRAL_TEST_DATABASE_URL must target in-memory SQLite or a loopback PostgreSQL test database."
        )
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    Base.metadata.drop_all(engine)
    engine.dispose()


def create_referral_booking(
    db: Session,
    *,
    referral_status: ReferralStatus,
    booking_completed_at: datetime | None = None,
) -> tuple[Account, Account, Account, Referral, Booking]:
    referrer = Account(
        account_code=f"CUS-REF-{uuid.uuid4().hex[:8]}",
        name="Referrer",
        role=AccountRole.CUSTOMER,
        is_active=True,
    )
    referred = Account(
        account_code=f"CUS-REFD-{uuid.uuid4().hex[:8]}",
        name="Referred",
        role=AccountRole.CUSTOMER,
        is_active=True,
    )
    admin = Account(
        account_code=f"ADMIN-{uuid.uuid4().hex[:8]}",
        name="Admin",
        role=AccountRole.ADMIN,
        is_active=True,
    )
    db.add_all([referrer, referred, admin])
    db.flush()

    referral = Referral(
        referrer_customer_id=referrer.id,
        referred_customer_id=referred.id,
        status=referral_status,
        default_reward_amount=Decimal("500.00"),
        booking_window_days=30,
        booking_completed_at=booking_completed_at,
    )
    booking = Booking(
        booking_code=f"BK-{uuid.uuid4().hex[:8]}",
        customer_id=referred.id,
        booking_type=TourType.DOMESTIC,
        source=BookingSource.WEBSITE,
        status=BookingStatus.CONFIRMED,
        adult_count=1,
        child_count=0,
        senior_count=0,
        subtotal=Decimal("1000.00"),
        discount_amount=Decimal("0.00"),
        total_amount=Decimal("1000.00"),
        paid_amount=Decimal("1000.00"),
        due_amount=Decimal("0.00"),
        created_by=referred.id,
    )
    db.add_all([referral, booking])
    db.commit()
    return referrer, referred, admin, referral, booking


def test_scheduler_credits_approved_referral_once(db: Session):
    referrer, _, admin, referral, booking = create_referral_booking(
        db,
        referral_status=ReferralStatus.REGISTERED,
    )
    db.add(
        ReferralRewardHistory(
            referral_id=referral.id,
            approved_reward_amount=Decimal("750.00"),
        )
    )
    db.commit()

    service = BookingService(db)
    service.update_booking_status(booking.id, BookingStatus.COMPLETED)
    service.update_booking_status(booking.id, BookingStatus.COMPLETED)

    assert WalletService(db).get_wallet_balance(referrer.id).balance == Decimal("0.00")
    referral_service = ReferralService(db)
    assert referral_service.process_eligible_rewards() == {
        "credited": 0,
        "skipped": 1,
        "failed": 0,
    }
    db.refresh(referral)
    assert referral.status == ReferralStatus.REWARD_ELIGIBLE
    assert WalletService(db).get_wallet_balance(referrer.id).balance == Decimal("0.00")

    ReferralService(db).update_referral(
        referral_id=referral.id,
        payload=ReferralManualUpdateRequest(status=ReferralStatus.REWARD_APPROVED),
        current_user=admin,
    )

    db.refresh(referral)
    assert referral.status == ReferralStatus.REWARD_CREDITED
    assert WalletService(db).get_wallet_balance(referrer.id).balance == Decimal("750.00")
    assert referral_service.process_eligible_rewards() == {
        "credited": 0,
        "skipped": 0,
        "failed": 0,
    }

    db.refresh(referral)
    assert referral.status == ReferralStatus.REWARD_CREDITED
    assert referral.reward_history[0].credit_date is not None
    assert WalletService(db).get_wallet_balance(referrer.id).balance == Decimal("750.00")
    assert db.scalar(
        select(func.count(FinancialTransaction.id)).where(
            FinancialTransaction.external_reference == f"referral-reward:{referral.id}",
            FinancialTransaction.category == FinancialTransactionCategory.REFERRAL_REWARD,
        )
    ) == 1
    report = FinancialTransactionService(db).build_report("referral_income")
    assert report["totals"]["referral_income"] == Decimal("750.00")
    assert report["rows"][0]["category"] == FinancialTransactionCategory.REFERRAL_REWARD.value


def test_scheduler_skips_booking_outside_referral_window(db: Session):
    referrer, _, _, referral, booking = create_referral_booking(
        db,
        referral_status=ReferralStatus.REWARD_APPROVED,
    )
    referral.created_at = referral.created_at - timedelta(days=31)
    booking.created_at = referral.created_at + timedelta(days=30, seconds=1)
    db.commit()
    BookingService(db).update_booking_status(booking.id, BookingStatus.COMPLETED)

    summary = ReferralService(db).process_eligible_rewards()

    assert summary == {"credited": 0, "skipped": 1, "failed": 0}
    assert WalletService(db).get_wallet_balance(referrer.id).balance == Decimal("0.00")


def test_admin_cannot_force_credit_without_eligibility(db: Session):
    referrer, _, admin, referral, _ = create_referral_booking(
        db,
        referral_status=ReferralStatus.REGISTERED,
    )

    with pytest.raises(HTTPException) as exc_info:
        ReferralService(db).update_referral(
            referral_id=referral.id,
            payload=ReferralManualUpdateRequest(status=ReferralStatus.REWARD_CREDITED),
            current_user=admin,
        )

    assert exc_info.value.status_code == 400
    assert WalletService(db).get_wallet_balance(referrer.id).balance == Decimal("0.00")


def test_scheduler_credits_referral_approved_after_booking_completion(db: Session):
    referrer, _, admin, referral, booking = create_referral_booking(
        db,
        referral_status=ReferralStatus.REGISTERED,
    )
    BookingService(db).update_booking_status(booking.id, BookingStatus.COMPLETED)
    db.refresh(referral)
    assert referral.status == ReferralStatus.REGISTERED

    ReferralService(db).update_referral(
        referral_id=referral.id,
        payload=ReferralManualUpdateRequest(status=ReferralStatus.REWARD_APPROVED),
        current_user=admin,
    )

    db.refresh(referral)
    assert referral.status == ReferralStatus.REWARD_CREDITED
    assert referral.reward_history[0].approved_reward_amount == Decimal("500.00")
    assert referral.reward_history[0].approved_by_account_id == admin.id
    db.refresh(referral)
    assert referral.status == ReferralStatus.REWARD_CREDITED
    assert referral.reward_history[0].credit_date is not None
    assert WalletService(db).get_wallet_balance(referrer.id).balance == Decimal("500.00")
    assert ReferralService(db).process_eligible_rewards() == {
        "credited": 0,
        "skipped": 0,
        "failed": 0,
    }


@pytest.mark.parametrize(
    "failure_point",
    [
        "wallet_account",
        "expense_account",
        "transaction_header",
        "expense_debit_entry",
        "wallet_credit_entry",
        "referral_finalization",
        "database_commit",
    ],
)
def test_reward_credit_failure_rolls_back_and_retry_is_idempotent(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    failure_point: str,
):
    referrer, _, _, referral, booking = create_referral_booking(
        db,
        referral_status=ReferralStatus.REWARD_APPROVED,
    )
    history = ReferralRewardHistory(
        referral_id=referral.id,
        approved_reward_amount=Decimal("500.00"),
    )
    db.add(history)
    db.commit()
    BookingService(db).update_booking_status(booking.id, BookingStatus.COMPLETED)

    flush = db.flush
    failure_injected = False

    def fail_at_selected_stage(*args, **kwargs):
        nonlocal failure_injected
        new_entities = tuple(db.new)
        tracked_entities = (*new_entities, *db.identity_map.values())
        wallet = next(
            (
                entity
                for entity in tracked_entities
                if isinstance(entity, FinancialAccount) and entity.owner_id == referrer.id
            ),
            None,
        )
        expense = next(
            (
                entity
                for entity in tracked_entities
                if isinstance(entity, FinancialAccount) and entity.account_code == "6000"
            ),
            None,
        )
        referral_being_credited = any(
            isinstance(entity, Referral)
            and entity.id == referral.id
            and entity.status == ReferralStatus.REWARD_CREDITED
            for entity in db.dirty
        )
        should_fail = (
            failure_point == "wallet_account"
            and any(isinstance(entity, FinancialAccount) and entity.owner_id == referrer.id for entity in new_entities)
        ) or (
            failure_point == "expense_account"
            and any(isinstance(entity, FinancialAccount) and entity.account_code == "6000" for entity in new_entities)
        ) or (
            failure_point == "transaction_header"
            and any(isinstance(entity, FinancialTransaction) for entity in new_entities)
            and not any(isinstance(entity, FinancialTransactionEntry) for entity in new_entities)
        ) or (
            failure_point == "expense_debit_entry"
            and expense is not None
            and any(
                isinstance(entity, FinancialTransactionEntry)
                and entity.account_id == expense.id
                and entity.debit > 0
                for entity in new_entities
            )
        ) or (
            failure_point == "wallet_credit_entry"
            and wallet is not None
            and any(
                isinstance(entity, FinancialTransactionEntry)
                and entity.account_id == wallet.id
                and entity.credit > 0
                for entity in new_entities
            )
        ) or (
            failure_point == "referral_finalization"
            and referral_being_credited
        )
        if should_fail:
            failure_injected = True
            raise RuntimeError(f"Injected {failure_point} failure.")
        flush(*args, **kwargs)

    if failure_point == "database_commit":
        def fail_final_commit(session):
            nonlocal failure_injected
            if not failure_injected and any(
                isinstance(entity, Referral)
                and entity.id == referral.id
                and entity.status == ReferralStatus.REWARD_CREDITED
                for entity in session.identity_map.values()
            ):
                failure_injected = True
                event.remove(session, "before_commit", fail_final_commit)
                raise RuntimeError("Injected database commit failure.")

        event.listen(db, "before_commit", fail_final_commit)
        try:
            summary = ReferralService(db).process_eligible_rewards(referral_id=referral.id)
        finally:
            if event.contains(db, "before_commit", fail_final_commit):
                event.remove(db, "before_commit", fail_final_commit)
    else:
        monkeypatch.setattr(db, "flush", fail_at_selected_stage)
        summary = ReferralService(db).process_eligible_rewards(referral_id=referral.id)

    assert failure_injected
    assert summary == {"credited": 0, "skipped": 0, "failed": 1}
    assert db.scalar(
        select(func.count(FinancialTransaction.id)).where(
            FinancialTransaction.external_reference == f"referral-reward:{referral.id}",
        )
    ) == 0
    assert db.scalar(select(func.count(FinancialTransactionEntry.id))) == 0
    assert db.query(FinancialAccount).filter(
        FinancialAccount.owner_id == referrer.id,
    ).one_or_none() is None
    assert db.query(FinancialAccount).filter_by(account_code="6000").one_or_none() is None
    db.refresh(referral)
    db.refresh(history)
    assert referral.status == ReferralStatus.REWARD_APPROVED
    assert history.credit_date is None
    if failure_point != "database_commit":
        monkeypatch.setattr(db, "flush", flush)

    retry = ReferralService(db).process_eligible_rewards(referral_id=referral.id)

    assert retry == {"credited": 1, "skipped": 0, "failed": 0}
    db.refresh(referral)
    db.refresh(history)
    assert referral.status == ReferralStatus.REWARD_CREDITED
    assert history.credit_date is not None
    assert WalletService(db).get_wallet_balance(referrer.id).balance == Decimal("500.00")
    assert db.scalar(
        select(func.count(FinancialTransaction.id)).where(
            FinancialTransaction.external_reference == f"referral-reward:{referral.id}",
        )
    ) == 1
    assert db.scalar(
        select(func.count(FinancialTransactionEntry.id)).where(
            FinancialTransactionEntry.transaction_id
            == db.scalar(
                select(FinancialTransaction.id).where(
                    FinancialTransaction.external_reference == f"referral-reward:{referral.id}",
                )
            )
        )
    ) == 2


def test_concurrent_duplicate_approvals_credit_once(db: Session):
    if db.get_bind().dialect.name != "postgresql":
        pytest.skip("Concurrent row-lock behavior is verified on PostgreSQL.")

    referrer, _, admin, referral, booking = create_referral_booking(
        db,
        referral_status=ReferralStatus.REGISTERED,
    )
    BookingService(db).update_booking_status(booking.id, BookingStatus.COMPLETED)

    referral_id = referral.id
    admin_id = admin.id
    referrer_id = referrer.id
    approval_barrier = Barrier(2)
    sessions = sessionmaker(bind=db.get_bind(), autoflush=False, autocommit=False)

    def approve_referral() -> None:
        with sessions() as session:
            current_admin = session.get(Account, admin_id)
            assert current_admin is not None
            approval_barrier.wait(timeout=10)
            ReferralService(session).update_referral(
                referral_id=referral_id,
                payload=ReferralManualUpdateRequest(status=ReferralStatus.REWARD_APPROVED),
                current_user=current_admin,
            )

    with ThreadPoolExecutor(max_workers=2) as executor:
        list(executor.map(lambda _: approve_referral(), range(2)))

    db.expire_all()
    db.refresh(referral)
    assert referral.status == ReferralStatus.REWARD_CREDITED
    assert WalletService(db).get_wallet_balance(referrer_id).balance == Decimal("500.00")
    assert db.scalar(
        select(func.count(FinancialTransaction.id)).where(
            FinancialTransaction.external_reference == f"referral-reward:{referral_id}",
        )
    ) == 1
    transaction = db.scalar(
        select(FinancialTransaction).where(
            FinancialTransaction.external_reference == f"referral-reward:{referral_id}",
        )
    )
    assert transaction is not None
    assert db.scalar(
        select(func.count(FinancialTransactionEntry.id)).where(
            FinancialTransactionEntry.transaction_id == transaction.id,
        )
    ) == 2
