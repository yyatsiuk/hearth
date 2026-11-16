"""Local credit reporting never loads credentials or calls the provider."""

from hearth.fallback.credits import CreditLedger, CreditLedgerError
from hearth.fallback.settings import FirecrawlSettings
from hearth.models import Frozen


class CreditStatus(Frozen):
    enabled: bool = False
    month: str = ""
    used: int | None = None
    reserved: int = 0
    uncertain: int = 0
    calls: int = 0
    cap: int
    error: str | None = None


async def credit_status(settings: FirecrawlSettings) -> CreditStatus:
    try:
        usage = await CreditLedger().usage()
    except CreditLedgerError:
        return CreditStatus(
            enabled=settings.enabled,
            cap=settings.monthly_credit_cap,
            error="Credit ledger unavailable",
        )
    return CreditStatus(
        enabled=settings.enabled,
        month=usage.month,
        used=usage.used,
        reserved=usage.reserved,
        uncertain=usage.uncertain,
        calls=usage.calls,
        cap=settings.monthly_credit_cap,
    )


def render_credits(status: CreditStatus) -> str:
    if not status.enabled:
        return "Firecrawl fallback: off"
    if status.error:
        return f"Firecrawl: usage unavailable; cap {status.cap}"
    message = (
        f"Firecrawl: {status.used} credits used in {status.month} UTC; "
        f"{status.reserved} reserved; cap {status.cap}"
    )
    if status.uncertain:
        # The provider never confirmed these, so each counts toward the cap at its estimate.
        message += f"; {status.uncertain} interrupted request(s) counted at their estimate"
    return message
