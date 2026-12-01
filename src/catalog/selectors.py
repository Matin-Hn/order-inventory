from catalog.models import Product

def list_products(*, active_only: bool = True):
    qs = Product.objects.select_related("stock").order_by("-created_at") # 
    if active_only:
        qs = qs.filter(is_active=True)
    return qs