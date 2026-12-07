from uuid import UUID
from django.db import IntegrityError
from django.db.models import QuerySet
from catalog.selectors import get_product_by_id
from inventory.models import Stock, StockMovement


def get_stock_for_product(*, product_id: UUID) -> Stock:
    """
    Returns the Stock record for an existing product, lazily creating a zero-balance
    record if inventory has not yet been received for it.
    """
    product = get_product_by_id(product_id=product_id)
    stock = Stock.objects.select_related("product").filter(product_id=product.id).first()
    if stock is not None:
        return stock

    try:
        stock, _ = Stock.objects.get_or_create(
            product_id=product.id,
            defaults={"available_quantity": 0, "reserved_quantity": 0},
        )
    except IntegrityError:
        stock = Stock.objects.get(product_id=product.id)

    stock.product = product
    return stock


def list_stock_movements_for_product(*, product_id: UUID) -> QuerySet[StockMovement]:
    get_product_by_id(product_id=product_id)
    return StockMovement.objects.filter(stock__product_id=product_id).order_by("-created_at")
