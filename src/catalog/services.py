import logging
from uuid import UUID
from django.db import IntegrityError, transaction
from catalog.models import Product
from common.exceptions import ConflictDomainError, NotFoundDomainError, ValidationDomainError

logger = logging.getLogger(__name__)


@transaction.atomic
def create_product(
    *,
    sku: str,
    name: str,
    price: int,
    description: str = "",
    is_active: bool = True,
) -> Product:
    if isinstance(price, bool) or not isinstance(price, int) or price <= 0:
        raise ValidationDomainError("Product price must be a positive integer (IRT).")

    normalized_sku = sku.strip()
    normalized_name = name.strip()
    if not normalized_sku:
        raise ValidationDomainError("Product SKU is required.")
    if not normalized_name:
        raise ValidationDomainError("Product name is required.")

    try:
        product = Product.objects.create(
            sku=normalized_sku,
            name=normalized_name,
            description=description,
            price=price,
            is_active=is_active,
        )
    except IntegrityError as exc:
        raise ConflictDomainError(f"Product with SKU '{normalized_sku}' already exists.") from exc

    logger.info(
        "Product created",
        extra={"product_id": str(product.id), "sku": product.sku, "price": product.price},
    )
    return product


@transaction.atomic
def update_product(
    *,
    product_id: UUID,
    name: str | None = None,
    description: str | None = None,
    price: int | None = None,
    is_active: bool | None = None,
) -> Product:
    try:
        product = Product.objects.select_for_update().get(id=product_id)
    except Product.DoesNotExist as exc:
        raise NotFoundDomainError("Product not found.") from exc

    if price is not None:
        if isinstance(price, bool) or not isinstance(price, int) or price <= 0:
            raise ValidationDomainError("Product price must be a positive integer (IRT).")
        product.price = price

    if name is not None:
        normalized_name = name.strip()
        if not normalized_name:
            raise ValidationDomainError("Product name cannot be blank.")
        product.name = normalized_name
    if description is not None:
        product.description = description
    if is_active is not None:
        product.is_active = is_active

    product.save()
    logger.info(
        "Product updated",
        extra={
            "product_id": str(product.id),
            "price": product.price,
            "is_active": product.is_active,
        },
    )
    return product


def deactivate_product(*, product_id: UUID) -> Product:
    product = update_product(product_id=product_id, is_active=False)
    logger.info("Product deactivated", extra={"product_id": str(product.id)})
    return product