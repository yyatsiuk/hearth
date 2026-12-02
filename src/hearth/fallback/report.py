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
    measured_calls: int = 0
    recovered: int = 0
    measured_credits: int = 0
    unresolved_measured: int = 0
    cap: int
    error: str | None = None


async def credit_status(settings: FirecrawlSettings) -> CreditStatus:
    try:
        usage = await CreditLedger().usage()
    except (OSError, CreditLedgerError):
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
        measured_calls=usage.measured_calls,
        recovered=usage.recovered,
        measured_credits=usage.measured_credits,
        unresolved_measured=usage.unresolved_measured,
        cap=settings.monthly_credit_cap,
    )


def render_credits(status: CreditStatus) -> str:
    if not status.enabled and not status.calls:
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
    lines = [message] if status.enabled else ["Firecrawl fallback: off", message]
    if status.measured_calls:
        detail = f"{status.measured_credits} settled credits"
        if status.unresolved_measured:
            noun = "charge" if status.unresolved_measured == 1 else "charges"
            detail += f", {status.unresolved_measured} tracked {noun} unresolved"
        elif status.recovered and not status.uncertain:
            detail += f", {status.measured_credits / status.recovered:.2f} credits per recovery"
        lines.append(
            f"{status.recovered} of {status.measured_calls} tracked reads recovered ({detail})."
        )
    untracked = status.calls - status.measured_calls
    if untracked:
        noun = "entry" if untracked == 1 else "entries"
        lines.append(f"{untracked} ledger {noun} without a recorded outcome.")
    return "\n".join(lines)
