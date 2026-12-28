"""Optional background worker loop for scheduled CRM workflow automations."""

import asyncio
import logging

from os_crm.core.config import settings
from os_crm.core.database import SessionFactory
from os_crm.services import doc_delivery, followup_automation

logger = logging.getLogger(__name__)


async def run_worker_cycle(session_factory=None) -> dict[str, object]:
    """Execute one background workflow cycle (follow-up scan + outbox dispatch)."""
    factory = session_factory or SessionFactory
    async with factory() as db:
        followup_result = await followup_automation.run_followup_automation(
            db,
            due_within_hours=settings.followup_due_soon_hours,
            escalation_hours=settings.followup_escalation_hours,
        )
        outbox_result = await doc_delivery.dispatch_pending_outbox_webhooks(db)
        await db.commit()
    return {
        "followups_scanned": followup_result["scanned"],
        "followups_triggered": (
            followup_result["triggered_due_soon"]
            + followup_result["triggered_overdue"]
            + followup_result["triggered_escalated"]
        ),
        "outbox": outbox_result,
    }


async def worker_loop(poll_seconds: int | None = None) -> None:
    """Continuously run CRM workflow automation cycles until cancelled."""
    interval = max(5, int(poll_seconds or settings.worker_poll_seconds))
    logger.info("CRM background workflow worker started (interval=%ss).", interval)
    try:
        while True:
            try:
                await run_worker_cycle()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("CRM background workflow cycle failed; will retry.")
            await asyncio.sleep(interval)
    except asyncio.CancelledError:
        logger.info("CRM background workflow worker stopped.")
        raise
