import uuid
from django.db import models
from common.models import TimeStampedUUIDModel


class OrderStatus(models.TextChoices):
    PENDING_PAYMENT = "PENDING_PAYMENT", "Pending Payment"
    CONFIRMED = "CONFIRMED", "Confirmed"
    PAYMENT_FAILED = "PAYMENT_FAILED", "Payment Failed"
    CANCELLED = "CANCELLED", "Cancelled"
    EXPIRED = "EXPIRED", "Expired"


class Order(TimeStampedUUIDModel):
    customer_id = models.CharField(max_length=100)
    status = models.CharField(
        max_length=24,
        choices=OrderStatus.choices,
        default=OrderStatus.PENDING_PAYMENT,
    )
    # Stored as positive 64-bit integer in Iranian Toman (IRT) to prevent 32-bit overflow on large orders.
    total_amount = models.PositiveBigIntegerField()
    currency = models.CharField(max_length=3, default="IRT")
    reservation_expires_at = models.DateTimeField()
    confirmed_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancellation_reason = models.CharField(max_length=255, blank=True, default="")

    class Meta:
        indexes = [
            models.Index(fields=["customer_id", "-created_at"], name="idx_order_customer_created"),
            models.Index(fields=["status", "reservation_expires_at"], name="idx_order_status_expiry"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(total_amount__gt=0),
                name="chk_order_total_positive",
            )
        ]


class OrderItem(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        related_name="items",
    )
    product = models.ForeignKey(
        "catalog.Product",
        on_delete=models.PROTECT,
        related_name="order_items",
    )
    quantity = models.PositiveIntegerField()
    unit_price = models.PositiveIntegerField()
    line_total = models.PositiveBigIntegerField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["order", "product"],
                name="uq_order_item_order_product",
            ),
            models.CheckConstraint(
                condition=models.Q(quantity__gt=0),
                name="chk_order_item_quantity_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(unit_price__gt=0),
                name="chk_order_item_unit_price_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(line_total__gt=0),
                name="chk_order_item_line_total_positive",
            ),
        ]