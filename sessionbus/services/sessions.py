from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sessionbus.models import InboxMessage, InputRequest, MessageStatus, RequestStatus, Session, SessionState
from sessionbus.schemas import SessionPublicState, SessionSummary, StoredSessionState
from sessionbus.services.events import event_bus

OFFLINE_TIMEOUT_SECONDS = 120


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _ensure_aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _compute_public_state(session: Session) -> SessionPublicState:
    age = (_now() - _ensure_aware(session.last_seen_at)).total_seconds()
    if age > OFFLINE_TIMEOUT_SECONDS:
        return SessionPublicState.OFFLINE
    return SessionPublicState(session.state.value)


async def _dismiss_pending_requests_for_session(
    db: AsyncSession,
    *,
    session_id: str,
) -> list[tuple[str, str]]:
    pending_stmt = select(InputRequest).where(
        InputRequest.session_id == session_id,
        InputRequest.status == RequestStatus.PENDING,
    )
    pending_result = await db.execute(pending_stmt)
    pending_requests = list(pending_result.scalars().all())
    dismissed: list[tuple[str, str]] = []
    for request_obj in pending_requests:
        request_obj.status = RequestStatus.DISMISSED
        dismissed.append((request_obj.request_id, request_obj.session_id))
    return dismissed


async def _publish_request_dismissed_events(dismissed: list[tuple[str, str]]) -> None:
    for request_id, session_id in dismissed:
        await event_bus.publish(
            "request.dismissed",
            {
                "request_id": request_id,
                "session_id": session_id,
            },
        )


async def _reconcile_stale_waiting_sessions(db: AsyncSession) -> None:
    cutoff = _now() - timedelta(seconds=OFFLINE_TIMEOUT_SECONDS)
    stale_stmt = select(Session).where(
        Session.state == SessionState.WAITING_FOR_INPUT,
        Session.last_seen_at < cutoff,
    )
    stale_result = await db.execute(stale_stmt)
    stale_sessions = list(stale_result.scalars().all())
    if not stale_sessions:
        return

    dismissed: list[tuple[str, str]] = []
    for session in stale_sessions:
        dismissed.extend(await _dismiss_pending_requests_for_session(db, session_id=session.session_id))
        session.state = SessionState.WORKING

    if dismissed or stale_sessions:
        await db.commit()
    if dismissed:
        await _publish_request_dismissed_events(dismissed)


async def register_session(
    db: AsyncSession,
    *,
    display_name: str,
    tenant_id: str | None,
    metadata: dict | None,
) -> Session:
    session = Session(
        session_id=str(uuid4()),
        display_name=display_name,
        tenant_id=tenant_id,
        state=SessionState.WORKING,
        session_metadata=metadata,
        last_seen_at=_now(),
    )
    db.add(session)
    await db.commit()
    await db.refresh(session)
    return session


async def get_session(db: AsyncSession, session_id: str) -> Session | None:
    stmt = select(Session).where(Session.session_id == session_id)
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


async def heartbeat(
    db: AsyncSession,
    *,
    session_id: str,
    state: StoredSessionState | None,
    metadata: dict | None,
) -> Session | None:
    session = await get_session(db, session_id)
    if session is None:
        return None

    dismissed: list[tuple[str, str]] = []
    session.last_seen_at = _now()
    if state is not None:
        session.state = SessionState(state.value)
        if state != StoredSessionState.WAITING_FOR_INPUT:
            dismissed = await _dismiss_pending_requests_for_session(db, session_id=session_id)
    if metadata is not None:
        session.session_metadata = metadata

    await db.commit()
    await db.refresh(session)
    if dismissed:
        await _publish_request_dismissed_events(dismissed)
    return session


async def set_state(db: AsyncSession, *, session_id: str, state: StoredSessionState) -> Session | None:
    session = await get_session(db, session_id)
    if session is None:
        return None

    dismissed: list[tuple[str, str]] = []
    session.state = SessionState(state.value)
    session.last_seen_at = _now()
    if state != StoredSessionState.WAITING_FOR_INPUT:
        dismissed = await _dismiss_pending_requests_for_session(db, session_id=session_id)
    await db.commit()
    await db.refresh(session)
    if dismissed:
        await _publish_request_dismissed_events(dismissed)
    return session


async def list_sessions(db: AsyncSession) -> list[SessionSummary]:
    await _reconcile_stale_waiting_sessions(db)

    sessions_stmt = select(Session).order_by(Session.last_seen_at.desc(), Session.created_at.desc())
    sessions_result = await db.execute(sessions_stmt)
    sessions = sessions_result.scalars().all()

    pending_stmt = (
        select(InputRequest.session_id, func.count(InputRequest.id))
        .where(InputRequest.status == RequestStatus.PENDING)
        .group_by(InputRequest.session_id)
    )
    pending_result = await db.execute(pending_stmt)
    pending_counts = {row[0]: int(row[1]) for row in pending_result.all()}

    latest_response_acked: dict[str, bool] = {}
    if sessions:
        session_ids = [session.session_id for session in sessions]
        latest_response_stmt = (
            select(
                InboxMessage.session_id,
                InboxMessage.status,
                InboxMessage.created_at,
                InboxMessage.id,
            )
            .where(
                InboxMessage.session_id.in_(session_ids),
                InboxMessage.message_type == "INPUT_RESPONSE",
            )
            .order_by(
                InboxMessage.session_id.asc(),
                InboxMessage.created_at.desc(),
                InboxMessage.id.desc(),
            )
        )
        latest_response_result = await db.execute(latest_response_stmt)
        for session_id, status, _created_at, _id in latest_response_result.all():
            if session_id in latest_response_acked:
                continue
            latest_response_acked[session_id] = status == MessageStatus.ACKED

    return [
        SessionSummary(
            session_id=session.session_id,
            display_name=session.display_name,
            state=_compute_public_state(session),
            last_seen_at=session.last_seen_at,
            pending_request_count=pending_counts.get(session.session_id, 0),
            response_acknowledged=(
                pending_counts.get(session.session_id, 0) == 0
                and latest_response_acked.get(session.session_id, False)
            ),
            tenant_id=session.tenant_id,
            metadata=session.session_metadata,
        )
        for session in sessions
    ]
