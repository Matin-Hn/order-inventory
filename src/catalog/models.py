from django.db import models
from common.models import TimeStampedUUIDModel


class Product(TimeStampedUUIDModel):
    sku = models.CharField(max_length=64, unique=True)
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True, default="")
    # Stored as positive integer in Iranian Toman (IRT) without fractional subunits.
    price = models.PositiveIntegerField()
    is_active = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(price__gt=0),
                name="chk_product_price_positive",
            )
        ]