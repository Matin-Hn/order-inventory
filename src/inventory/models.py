import uuid
from django.db import models
from common.models import TimeStampedUUIDModel


class Stock(TimeStampedUUIDModel):
    product = models.OneToOneField(
        "catalog.Product",
        on_delete=models.PROTECT,
        related_name="stock",
    )
    available_quantity = models.IntegerField(default=0)
    reserved_quantity = models.IntegerField(default=0)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(available_quantity__gte=0),
                name="chk_stock_available_non_negative",
            ),
            models.CheckConstraint(
                condition=models.Q(reserved_quantity__gte=0),
                name="chk_stock_reserved_non_negative",
            ),
        ]


class StockMovement(models.Model):
    class MovementType(models.TextChoices):
        RECEIVE = "RECEIVE", "Receive"
        ADJUST = "ADJUST", "Adjust"
        RESERVE = "RESERVE", "Reserve"
        RELEASE = "RELEASE", "Release"
        COMMIT = "COMMIT", "Commit"

    class ReferenceType(models.TextChoices):
        ORDER = "ORDER", "Order"
        MANUAL_RECEIPT = "MANUAL_RECEIPT", "Manual Receipt"
        MANUAL_ADJUSTMENT = "MANUAL_ADJUSTMENT", "Manual Adjustment"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    stock = models.ForeignKey(
        Stock,
        on_delete=models.PROTECT,
        related_name="movements",
    )
    movement_type = models.CharField(max_length=20, choices=MovementType.choices)
    quantity_delta = models.IntegerField()
    available_after = models.IntegerField()
    reserved_after = models.IntegerField()
    reference_type = models.CharField(max_length=50, choices=ReferenceType.choices)
    reference_id = models.CharField(max_length=64)
    reason = models.CharField(max_length=255, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["stock", "created_at"], name="idx_movement_stock_created"),
            models.Index(fields=["reference_type", "reference_id"], name="idx_movement_ref"),
        ]
        constraints = [
            # Defense-in-depth: prevent duplicate stock mutations for the same order, product, and movement type.
            models.UniqueConstraint(
                fields=["stock", "reference_type", "reference_id", "movement_type"],
                condition=models.Q(reference_type="ORDER"),
                name="uq_order_stock_movement_once",
            )
        ]