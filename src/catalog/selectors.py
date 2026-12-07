from collections.abc import Iterable
from uuid import UUID
from django.db.models import QuerySet
from catalog.models import Product
from common.exceptions import NotFoundDomainError


def list_products(*, active_only: bool = True) -> QuerySet[Product]:
    qs = Product.objects.order_by("-created_at")
    if active_only:
        qs = qs.filter(is_active=True)
    return qs


def get_product_by_id(*, product_id: UUID) -> Product:
    product = Product.objects.filter(id=product_id).first()
    if product is None:
        raise NotFoundDomainError("Product not found.")
    return product


def get_products_by_ids(*, product_ids: Iterable[UUID]) -> dict[UUID, Product]:
    return {
        product.id: product
        for product in Product.objects.filter(id__in=list(product_ids))
    }