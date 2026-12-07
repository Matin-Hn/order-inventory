import logging
from uuid import UUID
from common.exceptions import ConflictDomainError
from orders import services as orders_services
from payments.gateway import (
    PaymentGateway,
    PaymentSimulationOutcome,
    SimulatedPaymentGateway,
)
from payments.models import PaymentAttempt

logger = logging.getLogger(__name__)

_default_gateway: PaymentGateway = SimulatedPaymentGateway()


def submit_payment(
    *,
    order_id: UUID,
    simulate_outcome: PaymentSimulationOutcome | str = PaymentSimulationOutcome.SUCCEED,
    gateway: PaymentGateway | None = None,
) -> PaymentAttempt:
    """
    Executes split-transaction payment orchestration:
      1. Pre-check order eligibility via orders.services (no DB lock held across gateway).
      2. Persist a PENDING PaymentAttempt audit record before calling external gateway.
      3. Execute simulated gateway charge outside any DB transaction/lock.
      4. Delegate atomic order settlement (confirm or fail) back to orders.services,
         recording REQUIRES_REFUND if the gateway charged an order that expired/cancelled mid-call.
    """
    outcome = PaymentSimulationOutcome(str(simulate_outcome).upper())
    active_gateway = gateway or _default_gateway

    # Step 1: Pre-check order state and lazily expire if already overdue (no lock held).
    payment_ctx = orders_services.prepare_order_for_payment(order_id=order_id)

    # Step 2: Persist durable PENDING attempt before calling external payment gateway.
    attempt = PaymentAttempt.objects.create(
        order_id=payment_ctx.order_id,
        amount=payment_ctx.total_amount,
        status=PaymentAttempt.Status.PENDING,
    )
    logger.info(
        "Payment attempt initiated",
        extra={
            "payment_attempt_id": str(attempt.id),
            "order_id": str(payment_ctx.order_id),
            "amount": payment_ctx.total_amount,
            "currency": payment_ctx.currency,
        },
    )

    # Step 3: Execute simulated payment outside DB transaction/locks.
    try:
        gateway_result = active_gateway.charge(
            order_id=payment_ctx.order_id,
            amount=payment_ctx.total_amount,
            currency=payment_ctx.currency,
            simulate_outcome=outcome,
        )
    except Exception:
        PaymentAttempt.objects.filter(id=attempt.id).update(
            status=PaymentAttempt.Status.FAILED,
            failure_reason="Payment gateway call failed unexpectedly.",
        )
        logger.exception(
            "Payment gateway raised unexpected error",
            extra={
                "payment_attempt_id": str(attempt.id),
                "order_id": str(payment_ctx.order_id),
            },
        )
        raise

    # Step 4: Delegate atomic order state transition & stock settlement to orders.services.
    if gateway_result.succeeded:
        settlement = orders_services.confirm_order_payment(
            order_id=payment_ctx.order_id,
            provider_reference=gateway_result.provider_reference or "",
        )
        if not settlement.settled:
            # Partial failure: gateway charged customer, but order expired/cancelled mid-flight.
            PaymentAttempt.objects.filter(id=attempt.id).update(
                status=PaymentAttempt.Status.REQUIRES_REFUND,
                provider_reference=gateway_result.provider_reference,
                failure_reason=settlement.reason,
            )
            logger.error(
                "Partial failure: gateway succeeded but order could not be confirmed; refund required",
                extra={
                    "payment_attempt_id": str(attempt.id),
                    "order_id": str(payment_ctx.order_id),
                    "order_status": settlement.order_status,
                    "provider_reference": gateway_result.provider_reference,
                    "reason": settlement.reason,
                },
            )
            raise ConflictDomainError(settlement.reason, code="payment_settlement_conflict")

        PaymentAttempt.objects.filter(id=attempt.id).update(
            status=PaymentAttempt.Status.SUCCEEDED,
            provider_reference=gateway_result.provider_reference,
        )
        logger.info(
            "Payment attempt succeeded",
            extra={
                "payment_attempt_id": str(attempt.id),
                "order_id": str(payment_ctx.order_id),
                "provider_reference": gateway_result.provider_reference,
            },
        )
        return PaymentAttempt.objects.select_related("order").get(id=attempt.id)

    settlement = orders_services.fail_order_payment(
        order_id=payment_ctx.order_id,
        failure_reason=gateway_result.failure_reason,
    )
    PaymentAttempt.objects.filter(id=attempt.id).update(
        status=PaymentAttempt.Status.FAILED,
        provider_reference=gateway_result.provider_reference,
        failure_reason=gateway_result.failure_reason,
    )
    logger.info(
        "Payment attempt failed",
        extra={
            "payment_attempt_id": str(attempt.id),
            "order_id": str(payment_ctx.order_id),
            "order_status": settlement.order_status,
            "failure_reason": gateway_result.failure_reason,
        },
    )
    if not settlement.settled:
        raise ConflictDomainError(settlement.reason, code="payment_settlement_conflict")

    return PaymentAttempt.objects.select_related("order").get(id=attempt.id)