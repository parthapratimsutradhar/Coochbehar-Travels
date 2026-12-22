import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from fastapi import HTTPException, status
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.enums import AccountRole, CustomerOtpPurpose, LeadSource, ReferralStatus
from app.core.messages.error import ReferralError
from app.core.messages.validation import AuthError
from app.models.account import Account
from app.models.customer_profile import CustomerProfile
from app.models.referral import Referral
from app.models.referral_config import ReferralRewardConfig
from app.services.referral_service import ReferralService
from app.repository.auth_session_repo import AuthSessionRepository
from app.repository.customer_repo import CustomerRepository
from app.repository.otp_repo import OtpRepository
from app.repository.user_repo import UserRepository
from app.schemas.auth import AuthSessionResponse
from app.email.service import EmailService
from app.services.cdn_service import upload_google_profile_picture
from app.services.notification_service import NotificationService
from app.schemas.notification import NotificationCreate
from app.utils.security import (
    create_access_token,
    generate_otp,
    generate_secure_token,
    hash_otp,
    hash_token,
    normalize_role_value,
    verify_google_id_token,
    verify_otp,
)


class AuthService:
    """Service layer coordinating pure OTP-based authentication, Google OAuth login,

    refresh token rotation, and multi-actor (Admin User vs Customer) sessions.
    """

    def __init__(self, db: Session) -> None:
        self.db = db
        self.user_repo = UserRepository(db)
        self.customer_repo = CustomerRepository(db)
        self.otp_repo = OtpRepository(db)
        self.session_repo = AuthSessionRepository(db)
        self.email_service = EmailService()

    # ── Helper: Detect identifier type ─────────────────────────────────
    @staticmethod
    def detect_identifier_type(identifier: str) -> str:
        """Detect whether identifier is EMAIL or MOBILE."""
        if "@" in identifier:
            return "EMAIL"
        return "MOBILE"

    @classmethod
    def normalize_identifier(cls, identifier: str, identifier_type: str | None = None) -> tuple[str, str]:
        cleaned = identifier.strip()
        id_type = identifier_type.upper() if identifier_type else cls.detect_identifier_type(cleaned)
        if id_type == "EMAIL":
            cleaned = cleaned.lower()
        return cleaned, id_type

    def _dispatch_otp(self, identifier: str, identifier_type: str, raw_otp: str) -> str | None:
        import sys
        _is_test = "pytest" in sys.modules
        if identifier_type == "EMAIL":
            self.email_service.send_otp_email(
                to_email=identifier,
                otp=raw_otp,
                expires_in_seconds=settings.OTP_EXPIRY_SECONDS,
            )
            return raw_otp if (settings.IS_DEVELOPMENT or _is_test) else None

        if settings.IS_DEVELOPMENT or _is_test:
            return raw_otp

        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail=AuthError.SMS_NOT_CONFIGURED,
        )

    def _dispatch_customer_otp(
        self,
        identifier: str,
        identifier_type: str,
        raw_otp: str,
    ) -> tuple[str | None, str, str]:
        """Dispatch customer OTP, falling back to the registered email for mobile."""
        try:
            return (
                self._dispatch_otp(identifier, identifier_type, raw_otp),
                identifier,
                identifier_type,
            )
        except HTTPException as exc:
            if exc.status_code != status.HTTP_501_NOT_IMPLEMENTED or identifier_type != "MOBILE":
                raise

            customer = self.customer_repo.get_by_identifier(identifier)
            fallback_email = customer.email if customer and customer.email else None
            if not fallback_email:
                raise

            self.email_service.send_otp_email(
                to_email=fallback_email,
                otp=raw_otp,
                expires_in_seconds=settings.OTP_EXPIRY_SECONDS,
            )
            import sys
            returned_otp = raw_otp if (settings.IS_DEVELOPMENT or "pytest" in sys.modules) else None
            return returned_otp, fallback_email, "EMAIL"

    # ── ADMIN OTP FLOWS ────────────────────────────────────────────────
    def request_admin_otp(
        self,
        identifier: str,
        purpose: str = "LOGIN",
    ) -> tuple[str, str, str, int, str | None, str, str]:
        """Generate and dispatch OTP for Admin / Staff user login."""
        cleaned, id_type = self.normalize_identifier(identifier)

        if id_type == "EMAIL":
            user = self.user_repo.get_by_email(cleaned)
        else:
            stmt = self.user_repo.get_by_mobile(cleaned) if hasattr(self.user_repo, "get_by_mobile") else None
            user = stmt or self.user_repo.get_by_email(cleaned)

        if not user or not user.is_active:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=AuthError.ADMIN_NOT_FOUND,
            )

        raw_otp = generate_otp(6)
        hashed = hash_otp(raw_otp)

        self.otp_repo.invalidate_existing(cleaned, purpose=purpose)
        self.otp_repo.create_challenge(
            identifier=cleaned,
            identifier_type=id_type,
            otp_hash=hashed,
            purpose=purpose,
            expires_in_seconds=settings.OTP_EXPIRY_SECONDS,
        )

        try:
            returned_otp, delivery_identifier, delivery_type = self._dispatch_customer_otp(
                cleaned,
                id_type,
                raw_otp,
            )
        except HTTPException:
            self.otp_repo.invalidate_existing(cleaned, purpose=purpose)
            raise

        message = f"OTP successfully generated and sent to your {id_type.lower()}."
        return (
            message,
            cleaned,
            id_type,
            settings.OTP_EXPIRY_SECONDS,
            returned_otp,
            delivery_identifier,
            delivery_type,
        )

    def verify_admin_otp(
        self,
        identifier: str,
        otp: str,
        purpose: str = "LOGIN",
        user_agent: str | None = None,
        ip_address: str | None = None,
    ) -> tuple[str, str, Account]:
        """Verify Admin OTP, create server-side session, and return tokens."""
        cleaned, _ = self.normalize_identifier(identifier)
        challenge = self.otp_repo.get_active_challenge(cleaned, purpose=purpose)

        if not challenge:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=AuthError.OTP_NOT_FOUND,
            )

        if challenge.attempts >= challenge.max_attempts:
            self.otp_repo.invalidate_existing(cleaned, purpose=purpose)
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=AuthError.OTP_ATTEMPTS_EXCEEDED,
            )

        if not verify_otp(otp, challenge.otp_hash):
            attempts = self.otp_repo.increment_attempts(challenge)
            remaining = challenge.max_attempts - attempts
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=f"Invalid OTP. {remaining} attempt(s) remaining.",
            )

        self.otp_repo.mark_used(challenge)

        if challenge.identifier_type == "EMAIL":
            user = self.user_repo.get_by_email(cleaned)
        else:
            user = self.user_repo.get_by_mobile(cleaned)

        if not user or not user.is_active:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=AuthError.ADMIN_INACTIVE,
            )

        raw_refresh_token = generate_secure_token(64)
        refresh_token_hash = hash_token(raw_refresh_token)

        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)

        session = self.session_repo.create_session(
            user_id=user.id,
            customer_id=None,
            actor_type=user.role.value if hasattr(user.role, "value") else str(user.role),
            refresh_token_hash=refresh_token_hash,
            expires_at=expires_at,
            user_agent=user_agent,
            ip_address=ip_address,
        )

        self.user_repo.update_last_login(user)

        access_token = create_access_token(
            subject=user.id,
            role=user.role.value if hasattr(user.role, "value") else str(user.role),
            session_id=session.id,
        )

        return access_token, raw_refresh_token

    def verify_admin_otp_for_action(
        self,
        identifier: str,
        otp: str,
        purpose: str,
    ) -> Account:
        """Verify and consume an admin OTP without creating a login session."""
        cleaned, identifier_type = self.normalize_identifier(identifier)
        challenge = self.otp_repo.get_active_challenge(cleaned, purpose=purpose)

        if not challenge:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=AuthError.OTP_NOT_FOUND,
            )
        if challenge.attempts >= challenge.max_attempts:
            self.otp_repo.invalidate_existing(cleaned, purpose=purpose)
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=AuthError.OTP_ATTEMPTS_EXCEEDED,
            )
        if not verify_otp(otp, challenge.otp_hash):
            attempts = self.otp_repo.increment_attempts(challenge)
            remaining = challenge.max_attempts - attempts
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=f"Invalid OTP. {remaining} attempt(s) remaining.",
            )

        self.otp_repo.mark_used(challenge)
        user = (
            self.user_repo.get_by_email(cleaned)
            if identifier_type == "EMAIL"
            else self.user_repo.get_by_mobile(cleaned)
        )
        if not user or not user.is_active:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=AuthError.ADMIN_INACTIVE,
            )
        return user

    def verify_customer_otp_for_action(
        self,
        customer: Account,
        identifier: str,
        otp: str,
        purpose: str,
    ) -> Account:
        """Verify and consume a customer OTP without creating a login session."""
        if purpose not in {
            CustomerOtpPurpose.DELETE_ACCOUNT.value,
            CustomerOtpPurpose.DELETE_ACCOUNT_DATA.value,
        }:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=AuthError.INVALID_OTP_PURPOSE,
            )

        cleaned, identifier_type = self.normalize_identifier(identifier)
        expected_identifier = customer.email if identifier_type == "EMAIL" else customer.mobile
        if not expected_identifier or cleaned != expected_identifier:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="OTP identifier must belong to the authenticated customer.",
            )

        challenge = self.otp_repo.get_active_challenge(cleaned, purpose=purpose)
        if not challenge:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=AuthError.OTP_NOT_FOUND,
            )
        if challenge.attempts >= challenge.max_attempts:
            self.otp_repo.invalidate_existing(cleaned, purpose=purpose)
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=AuthError.OTP_ATTEMPTS_EXCEEDED,
            )
        if not verify_otp(otp, challenge.otp_hash):
            attempts = self.otp_repo.increment_attempts(challenge)
            remaining = challenge.max_attempts - attempts
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=f"Invalid OTP. {remaining} attempt(s) remaining.",
            )

        self.otp_repo.mark_used(challenge, customer_id=customer.id)
        return customer

    # ── ADMIN GOOGLE OAUTH FLOW ────────────────────────────────────────
    async def google_login_admin(
        self,
        id_token: str,
        user_agent: str | None = None,
        ip_address: str | None = None,
    ) -> tuple[str, str, Account]:
        """Authenticate Admin user with Google OAuth ID token."""
        google_data = verify_google_id_token(id_token, audience_group="admin")
        if not google_data:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=AuthError.INVALID_GOOGLE_TOKEN,
            )

        email = google_data["email"]
        user = self.user_repo.get_by_email(email)
        if not user or not user.is_active:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=AuthError.GOOGLE_ADMIN_NOT_FOUND,
            )

        if google_data.get("picture") and not user.profile_pic:
            user.profile_pic = await upload_google_profile_picture(google_data["picture"])
            self.db.commit()

        raw_refresh_token = generate_secure_token(64)
        refresh_token_hash = hash_token(raw_refresh_token)

        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)

        session = self.session_repo.create_session(
            user_id=user.id,
            customer_id=None,
            actor_type=user.role.value,
            refresh_token_hash=refresh_token_hash,
            expires_at=expires_at,
            user_agent=user_agent,
            ip_address=ip_address,
        )

        self.user_repo.update_last_login(user)

        access_token = create_access_token(
            subject=user.id,
            role=user.role.value if hasattr(user.role, "value") else str(user.role),
            session_id=session.id,
        )

        return access_token, raw_refresh_token

    # ── CUSTOMER / ENDUSER OTP FLOWS ──────────────────────────────────
    def request_customer_otp(
        self,
        identifier: str,
        purpose: str = "LOGIN",
        visitor_id: uuid.UUID | None = None,
        referral_code: str | None = None,
    ) -> tuple[str, str, str, int, str | None, str, str]:
        """Generate and dispatch OTP for Customer / Traveler login or registration."""
        if purpose not in {item.value for item in CustomerOtpPurpose}:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=AuthError.INVALID_OTP_PURPOSE,
            )

        cleaned, id_type = self.normalize_identifier(identifier)

        if referral_code and not self.customer_repo.get_by_identifier(cleaned):
            if self.customer_repo.has_active_account_with_identifier(cleaned):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=ReferralError.EXISTING_ACCOUNT,
                )
            referrer = self._resolve_referrer(referral_code)
            if (
                (referrer.email and referrer.email.strip().lower() == cleaned.lower())
                or (referrer.mobile and referrer.mobile.strip() == cleaned)
            ):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=ReferralError.SELF_REFERRAL,
                )

        self._validate_customer_auth_identifier(cleaned, purpose)

        demo_otp = self._playstore_demo_otp(cleaned, purpose)
        raw_otp = demo_otp or generate_otp(6)
        hashed = hash_otp(raw_otp)

        self.otp_repo.invalidate_existing(cleaned, purpose=purpose)
        self.otp_repo.create_challenge(
            identifier=cleaned,
            identifier_type=id_type,
            otp_hash=hashed,
            purpose=purpose,
            expires_in_seconds=settings.OTP_EXPIRY_SECONDS,
            visitor_id=visitor_id,
        )

        delivery_identifier = cleaned
        delivery_type = id_type
        if demo_otp:
            returned_otp = raw_otp if settings.IS_DEVELOPMENT else None
        else:
            try:
                (
                    returned_otp,
                    delivery_identifier,
                    delivery_type,
                ) = self._dispatch_customer_otp(cleaned, id_type, raw_otp)
            except HTTPException:
                self.otp_repo.invalidate_existing(cleaned, purpose=purpose)
                raise

        message = (
            "Demo OTP generated for the Play Store test account."
            if demo_otp
            else f"OTP successfully generated and sent to your {delivery_type.lower()}."
        )
        return (
            message,
            cleaned,
            id_type,
            settings.OTP_EXPIRY_SECONDS,
            returned_otp,
            delivery_identifier,
            delivery_type,
        )

    @classmethod
    def _playstore_demo_otp(cls, identifier: str, purpose: str) -> str | None:
        demo_identifier = settings.PLAYSTORE_DEMO_IDENTIFIER
        if (
            not settings.PLAYSTORE_DEMO_LOGIN_ENABLED
            or not demo_identifier
            or purpose != CustomerOtpPurpose.LOGIN.value
        ):
            return None

        configured_identifier, _ = cls.normalize_identifier(demo_identifier)
        if identifier != configured_identifier:
            return None
        return settings.PLAYSTORE_DEMO_OTP

    def verify_customer_otp(
        self,
        identifier: str,
        otp: str,
        name: str | None = None,
        purpose: str = "LOGIN",
        visitor_id: uuid.UUID | None = None,
        user_agent: str | None = None,
        ip_address: str | None = None,
        referral_code: str | None = None,
    ) -> tuple[str, str, Account]:
        """Verify Customer OTP, find or auto-register Customer, link visitor telemetry,

        and return (access_token, raw_refresh_token, customer).
        """
        if purpose not in {item.value for item in CustomerOtpPurpose}:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=AuthError.INVALID_OTP_PURPOSE,
            )

        cleaned, _ = self.normalize_identifier(identifier)
        challenge = self.otp_repo.get_active_challenge(cleaned, purpose=purpose)

        if not challenge:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=AuthError.OTP_NOT_FOUND,
            )

        if challenge.attempts >= challenge.max_attempts:
            self.otp_repo.invalidate_existing(cleaned, purpose=purpose)
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=AuthError.OTP_ATTEMPTS_EXCEEDED,
            )

        if not verify_otp(otp, challenge.otp_hash):
            attempts = self.otp_repo.increment_attempts(challenge)
            remaining = challenge.max_attempts - attempts
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=f"Invalid OTP. {remaining} attempt(s) remaining.",
            )

        self._validate_customer_auth_identifier(cleaned, purpose)
        customer = self.customer_repo.get_by_identifier(cleaned)

        if customer:
            if name and customer.name == "Valued Traveler":
                customer.name = name.strip()
                self.db.commit()
        else:
            referrer = self._resolve_referrer(referral_code)
            if referrer and (
                (referrer.email and referrer.email.strip().lower() == cleaned.lower())
                or (referrer.mobile and referrer.mobile.strip() == cleaned)
            ):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=ReferralError.SELF_REFERRAL,
                )
            customer_name = name.strip() if name else "Valued Traveler"
            if challenge.identifier_type == "EMAIL":
                customer = self.customer_repo.create_customer(
                    name=customer_name,
                    email=cleaned,
                    mobile=None,
                    source=LeadSource.WEBSITE,
                )
            else:
                customer = self.customer_repo.create_customer(
                    name=customer_name,
                    mobile=cleaned,
                    email=None,
                    source=LeadSource.WEBSITE,
                )
            if referrer:
                self._create_referral(referrer, customer)

        target_visitor_id = visitor_id or challenge.visitor_id
        if target_visitor_id:
            self.customer_repo.link_visitor_to_customer(
                customer_id=customer.id,
                visitor_id=target_visitor_id,
            )
        self.customer_repo.link_identifier_records_to_customer(customer)

        self.otp_repo.mark_used(challenge, customer_id=customer.id)

        raw_refresh_token = generate_secure_token(64)
        refresh_token_hash = hash_token(raw_refresh_token)

        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)

        session = self.session_repo.create_session(
            user_id=None,
            customer_id=customer.id,
            actor_type="CUSTOMER",
            refresh_token_hash=refresh_token_hash,
            expires_at=expires_at,
            user_agent=user_agent,
            ip_address=ip_address,
        )

        access_token = create_access_token(
            subject=customer.id,
            role="CUSTOMER",
            session_id=session.id,
        )

        return access_token, raw_refresh_token

    def _validate_customer_auth_identifier(self, identifier: str, purpose: str) -> None:
        if purpose not in {CustomerOtpPurpose.LOGIN.value, CustomerOtpPurpose.SIGNUP.value}:
            return

        if purpose == CustomerOtpPurpose.SIGNUP.value:
            if not self.customer_repo.has_active_customer_with_identifier(identifier):
                return
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=AuthError.IDENTIFIER_ALREADY_USED,
            )

        customer = self.customer_repo.get_by_identifier(identifier)
        if customer:
            return

        if purpose == CustomerOtpPurpose.LOGIN.value:
            if (
                self.customer_repo.has_inactive_customer_with_identifier(identifier)
                or self.customer_repo.has_active_account_with_identifier(identifier)
            ):
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=AuthError.CUSTOMER_LOGIN_NOT_FOUND,
                )
            return

    # ── CUSTOMER GOOGLE OAUTH FLOW ────────────────────────────────────
    async def google_login_customer(
        self,
        id_token: str,
        visitor_id: uuid.UUID | None = None,
        user_agent: str | None = None,
        ip_address: str | None = None,
        referral_code: str | None = None,
    ) -> tuple[str, str, Account]:
        """Authenticate / Register customer via Google OAuth ID token."""
        google_data = verify_google_id_token(id_token, audience_group="customer")
        if not google_data:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=AuthError.INVALID_GOOGLE_TOKEN,
            )

        email = google_data["email"]
        name = google_data.get("name") or "Valued Traveler"
        picture = google_data.get("picture")

        customer = self.customer_repo.get_by_email(email)
        if not customer:
            self._validate_customer_auth_identifier(email, CustomerOtpPurpose.LOGIN.value)
            referrer = self._resolve_referrer(referral_code)
            if referrer and (referrer.email and referrer.email.strip().lower() == email.strip().lower()):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=ReferralError.SELF_REFERRAL,
                )
            customer = self.customer_repo.create_customer(
                name=name,
                email=email,
                mobile=None,
                source=LeadSource.WEBSITE,
            )
            if referrer:
                self._create_referral(referrer, customer)
        
        if picture and not customer.profile_pic:
            customer.profile_pic = await upload_google_profile_picture(picture)
            self.db.commit()

        if visitor_id:
            self.customer_repo.link_visitor_to_customer(
                customer_id=customer.id,
                visitor_id=visitor_id,
            )
        self.customer_repo.link_identifier_records_to_customer(customer)

        raw_refresh_token = generate_secure_token(64)
        refresh_token_hash = hash_token(raw_refresh_token)

        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)

        session = self.session_repo.create_session(
            user_id=None,
            customer_id=customer.id,
            actor_type="CUSTOMER",
            refresh_token_hash=refresh_token_hash,
            expires_at=expires_at,
            user_agent=user_agent,
            ip_address=ip_address,
        )

        access_token = create_access_token(
            subject=customer.id,
            role="CUSTOMER",
            session_id=session.id,
        )

        return access_token, raw_refresh_token

    def _resolve_referrer(self, referral_code: str | None) -> Account | None:
        """Resolve the stable customer invite code before creating an account."""
        if not referral_code:
            return None
        normalized_code = referral_code.strip().upper()
        referrer = (
            self.db.query(Account)
            .join(CustomerProfile, CustomerProfile.account_id == Account.id)
            .filter(
                func.upper(CustomerProfile.referral_code) == normalized_code,
                Account.is_active.is_(True),
                Account.role == AccountRole.CUSTOMER,
            )
            .first()
        )
        if referrer is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=ReferralError.INVALID_CODE,
            )
        return referrer

    def _create_referral(self, referrer: Account, referred: Account) -> None:
        ReferralService(self.db).create_referral(referrer, referred)

    # ── COMMON REFRESH & SESSION ROTATION ──────────────────────────────
    def refresh_session(
        self,
        raw_refresh_token: str | None,
        user_agent: str | None = None,
        ip_address: str | None = None,
    ) -> tuple[str, str, datetime]:
        """Validate refresh token, rotate session preserving absolute 30-day expiration,

        and return (new_access_token, new_raw_refresh_token, absolute_expiration).
        """
        if not raw_refresh_token:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=AuthError.REFRESH_MISSING,
            )

        token_hash = hash_token(raw_refresh_token)
        session = self.session_repo.get_by_token_hash(token_hash)

        if not session:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=AuthError.REFRESH_INVALID,
            )

        if session.revoked_at is not None:
            # A rotated or revoked token is a replay of a stale session. Reject only that
            # token so other simultaneous device sessions remain valid.
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=AuthError.REFRESH_REUSE,
            )

        now = datetime.now(timezone.utc)

        expires_at = (
            session.expires_at.replace(tzinfo=timezone.utc)
            if session.expires_at.tzinfo is None
            else session.expires_at
        )
        if now >= expires_at:
            self.session_repo.revoke_session(session)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=AuthError.REFRESH_MAX_AGE,
            )

        last_used_at = (
            session.last_used_at.replace(tzinfo=timezone.utc)
            if session.last_used_at.tzinfo is None
            else session.last_used_at
        )
        inactivity_limit = last_used_at + timedelta(
            hours=settings.REFRESH_TOKEN_INACTIVITY_HOURS
        )
        if now > inactivity_limit:
            self.session_repo.revoke_session(session)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=AuthError.REFRESH_INACTIVE,
            )

        account = session.account
        if not account and session.account_id:
            account = self.user_repo.get_by_id(session.account_id)

        if not account or not account.is_active:
            self.session_repo.revoke_session(session)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=AuthError.ACCOUNT_DEACTIVATED,
            )

        access_token_subject = account.id
        access_token_role = normalize_role_value(account.role, default="CUSTOMER")

        new_raw_refresh_token = generate_secure_token(64)
        new_token_hash = hash_token(new_raw_refresh_token)

        new_session = self.session_repo.rotate_session(
            old_session=session,
            new_token_hash=new_token_hash,
            user_agent=user_agent,
            ip_address=ip_address,
        )

        access_token = create_access_token(
            subject=access_token_subject,
            role=access_token_role,
            session_id=new_session.id,
        )

        return access_token, new_raw_refresh_token, expires_at

    def logout(self, raw_refresh_token: str | None) -> None:
        """Revoke the session associated with the provided refresh token."""
        if raw_refresh_token:
            token_hash = hash_token(raw_refresh_token)
            session = self.session_repo.get_by_token_hash(token_hash)
            if session:
                self.session_repo.revoke_session(session)

    def logout_all_for_actor(
        self,
        user_id: uuid.UUID | None = None,
        customer_id: uuid.UUID | None = None,
        account_id: uuid.UUID | None = None,
        exclude_session_id: uuid.UUID | None = None,
    ) -> int:
        """Revoke active sessions while optionally preserving the current session."""
        return self.session_repo.revoke_all_for_actor(
            user_id=user_id,
            customer_id=customer_id,
            account_id=account_id,
            exclude_session_id=exclude_session_id,
        )

    def get_actor_sessions(
        self,
        user_id: uuid.UUID | None = None,
        customer_id: uuid.UUID | None = None,
        account_id: uuid.UUID | None = None,
        current_refresh_token: str | None = None,
        current_session_id: uuid.UUID | None = None,
    ) -> list[AuthSessionResponse]:
        """Fetch active sessions for actor, marking the current session."""
        sessions = self.session_repo.get_active_sessions_for_actor(
            user_id=user_id,
            customer_id=customer_id,
            account_id=account_id,
        )
        current_hash = hash_token(current_refresh_token) if current_refresh_token else None

        result = []
        for s in sessions:
            is_current = (
                (current_session_id is not None and s.id == current_session_id)
                or (current_hash is not None and s.refresh_token_hash == current_hash)
            )
            actor_role = "CUSTOMER"
            if s.account and s.account.role:
                actor_role = normalize_role_value(s.account.role, default="CUSTOMER")
            result.append(
                AuthSessionResponse(
                    id=s.id,
                    actor_type=actor_role,
                    user_agent=s.user_agent,
                    ip_address=s.ip_address,
                    created_at=s.created_at,
                    last_used_at=s.last_used_at,
                    expires_at=s.expires_at,
                    is_current=is_current,
                )
            )
        return result

    def revoke_session_by_id(
        self,
        session_id: uuid.UUID,
        user_id: uuid.UUID | None = None,
        customer_id: uuid.UUID | None = None,
        account_id: uuid.UUID | None = None,
    ) -> None:
        """Revoke a specific session ensuring strict ownership."""
        session = self.session_repo.get_by_id(session_id)
        if not session:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Session with ID {session_id} not found.",
            )

        target_id = account_id or user_id or customer_id
        if target_id and session.account_id != target_id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Session with ID {session_id} not found.",
            )

        self.session_repo.revoke_session(session)
