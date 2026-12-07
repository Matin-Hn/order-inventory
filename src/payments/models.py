from django.db import models
from common.models import TimeStampedUUIDModel


class PaymentAttempt(TimeStampedUUIDModel):
    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending"
        SUCCEEDED = "SUCCEEDED", "Succeeded"
        FAILED = "FAILED", "Failed"
        REQUIRES_REFUND = "REQUIRES_REFUND", "Requires Refund"

    order = models.ForeignKey(
        "orders.Order",
        on_delete=models.PROTECT,
        related_name="payment_attempts",
    )
    # Stored as positive 64-bit integer in Iranian Toman (IRT).
    amount = models.PositiveBigIntegerField()
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
    )
    provider_reference = models.CharField(
        max_length=128,
        unique=True,
        null=True,
        blank=True,
    )
    failure_reason = models.CharField(max_length=255, blank=True, default="")

    class Meta:
        indexes = [
            models.Index(fields=["order", "created_at"], name="idx_payment_order_created"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount__gt=0),
                name="chk_payment_amount_positive",
            )
        ]