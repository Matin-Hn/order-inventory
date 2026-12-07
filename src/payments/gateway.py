import uuid
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol


class PaymentSimulationOutcome(StrEnum):
    SUCCEED = "SUCCEED"
    FAIL = "FAIL"


@dataclass(frozen=True)
class GatewayChargeResult:
    succeeded: bool
    provider_reference: str | None
    failure_reason: str = ""


class PaymentGateway(Protocol):
    def charge(
        self,
        *,
        order_id: uuid.UUID,
        amount: int,
        currency: str,
        simulate_outcome: PaymentSimulationOutcome,
    ) -> GatewayChargeResult: ...


class SimulatedPaymentGateway:
    """
    Deterministic simulated payment provider.
    Supports explicit outcome simulation ('SUCCEED' / 'FAIL') for acceptance testing.
    """

    def charge(
        self,
        *,
        order_id: uuid.UUID,
        amount: int,
        currency: str = "IRT",
        simulate_outcome: PaymentSimulationOutcome = PaymentSimulationOutcome.SUCCEED,
    ) -> GatewayChargeResult:
        outcome = PaymentSimulationOutcome(str(simulate_outcome).upper())
        if outcome == PaymentSimulationOutcome.SUCCEED:
            return GatewayChargeResult(
                succeeded=True,
                provider_reference=f"sim_pay_{uuid.uuid4().hex[:16]}",
            )
        return GatewayChargeResult(
            succeeded=False,
            provider_reference=None,
            failure_reason="Simulated payment declined by provider.",
        )