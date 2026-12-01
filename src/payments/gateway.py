import uuid
from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class GatewayChargeResult:
    succeeded: bool
    provider_reference: str | None
    failure_reason: str = ""


class SimulatedPaymentGateway:
    """
    Deterministic simulated payment provider.
    Supports explicit outcome simulation ('SUCCEED' / 'FAIL') for acceptance testing.
    """

    @staticmethod
    def charge(*, order_id: uuid.UUID, amount: Decimal, simulate_outcome: str = "SUCCEED") -> GatewayChargeResult:
        outcome = simulate_outcome.upper()
        if outcome == "SUCCEED":
            return GatewayChargeResult(
                succeeded=True,
                provider_reference=f"sim_pay_{uuid.uuid4().hex[:16]}",
            )
        return GatewayChargeResult(
            succeeded=False,
            provider_reference=None,
            failure_reason="Simulated payment declined by provider.",
        )