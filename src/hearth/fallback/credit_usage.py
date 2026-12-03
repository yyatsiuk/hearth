"""Bounded, same-origin account snapshots for conservative lost-response accounting."""

import logging
from collections.abc import Awaitable, Callable
from contextlib import nullcontext

import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from hearth.egress.errors import EgressUnavailable
from hearth.egress.transport import check_response_peer
from hearth.fallback.credits import CreditLedger, CreditLedgerError
from hearth.ports import Gatekeeper
from hearth.reading.request_budget import RequestBudget, dispatch_trace, network_slot

logger = logging.getLogger(__name__)


class Balance(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="ignore", hide_input_in_errors=True)
    remainingCredits: int = Field(ge=0, le=2**63 - 1)
    billingPeriodStart: str = Field(min_length=1, max_length=100)
    billingPeriodEnd: str = Field(min_length=1, max_length=100)


class _Usage(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="ignore", hide_input_in_errors=True)
    success: bool
    data: Balance


def balance_delta(before: Balance, after: Balance | None) -> int | None:
    # Team-wide usage can include other clients. Count a positive delta conservatively;
    # a zero delta cannot prove a timed-out job will not be charged later.
    if after is None or (before.billingPeriodStart, before.billingPeriodEnd) != (
        after.billingPeriodStart,
        after.billingPeriodEnd,
    ):
        return None
    delta = before.remainingCredits - after.remainingCredits
    return delta if delta > 0 else None


async def read_balance(
    http: httpx.AsyncClient,
    api_url: str,
    key: SecretStr,
    gate: Gatekeeper | None,
    admit: Callable[[], Awaitable[bool]],
    ledger: CreditLedger,
) -> Balance | None:
    url = str(httpx.URL(api_url).join("team/credit-usage"))
    try:
        async with RequestBudget(5, exclude_queue=True) as budget:
            with budget.queued():
                await ledger.wait_ready()
            manager = network_slot(gate, url) if gate else nullcontext(None)
            async with manager as lease:
                if (lease and not lease.admission.allowed) or not await admit():
                    return None

                async def trace(event: str, info: dict[str, object]) -> None:
                    if event.endswith("send_request_headers.started"):
                        with budget.queued():
                            await ledger.wait_ready()
                        if not await admit():
                            raise PermissionError("Credit lookup policy changed")
                    if lease:
                        await dispatch_trace(lease)(event, info)

                async with http.stream(
                    "GET",
                    url,
                    headers={
                        "Authorization": "Bearer " + key.get_secret_value(),
                        "Accept-Encoding": "identity",
                    },
                    follow_redirects=False,
                    timeout=5,
                    extensions={"trace": trace},
                ) as response:
                    if lease:
                        await lease.acknowledge()
                    if gate:
                        check_response_peer(gate, response)
                    await ledger.defer(response.headers.get("retry-after"))
                    if (
                        response.status_code != 200
                        or response.headers.get("content-encoding", "identity").lower()
                        != "identity"
                    ):
                        return None
                    body = bytearray()
                    async for chunk in response.aiter_bytes(4096):
                        if len(body) + len(chunk) > 64 * 1024:
                            return None
                        body.extend(chunk)
                    usage = _Usage.model_validate_json(bytes(body))
                    return usage.data if usage.success else None
    except EgressUnavailable:
        raise
    except (TimeoutError, httpx.HTTPError, OSError, ValueError, CreditLedgerError):
        logger.warning("Firecrawl credit balance unavailable; reservation estimate retained")
        return None
