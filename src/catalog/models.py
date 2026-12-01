from django.db import models

from decimal import Decimal
from django.db import models
from common.models import TimeStampedUUIDModel


class Product(TimeStampedUUIDModel):
    sku = models.CharField(max_length=64, unique=True)
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True, default="")
    price = models.DecimalField(max_digits=12, decimal_places=2)
    is_active = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(price__gte=Decimal("0.00")),
                name="chk_product_price_non_negative",
            )
        ]