from decimal import Decimal
from uuid import UUID
from django.db import IntegrityError, transaction
from catalog.models import Product
from common.exceptions import ConflictDomainError, NotFoundDomainError, ValidationDomainError
from inventory.models import Stock


@transaction.atomic
def create_product(
    *,
    sku: str,
    name: str,
    price: Decimal,
    description: str = "",
    is_active: bool = True,
) -> Product:
    if price < Decimal("0.00"):
        raise ValidationDomainError("Product price cannot be negative.")

    try:
        product = Product.objects.create(
            sku=sku.strip(),
            name=name.strip(),
            description=description,
            price=price,
            is_active=is_active,
        )
    except IntegrityError as exc:
        raise ConflictDomainError(f"Product with SKU '{sku}' already exists.") from exc

    # Initialize 1-to-1 stock row so row-level locking always has a target row
    Stock.objects.create(product=product, available_quantity=0, reserved_quantity=0)
    return product


@transaction.atomic
def update_product(
    *,
    product_id: UUID,
    name: str | None = None,
    description: str | None = None,
    price: Decimal | None = None,
    is_active: bool | None = None,
) -> Product:
    try:
        product = Product.objects.select_for_update().get(id=product_id)
    except Product.DoesNotExist as exc:
        raise NotFoundDomainError("Product not found.") from exc

    if price is not None:
        if price < Decimal("0.00"):
            raise ValidationDomainError("Product price cannot be negative.")
        product.price = price

    if name is not None:
        product.name = name.strip()
    if description is not None:
        product.description = description
    if is_active is not None:
        product.is_active = is_active

    product.save()
    return product


def deactivate_product(*, product_id: UUID) -> Product:
    return update_product(product_id=product_id, is_active=False)