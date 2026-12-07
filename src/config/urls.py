"""
URL configuration for config project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.1/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.urls import path
from drf_spectacular.views import SpectacularAPIView, SpectacularRedocView, SpectacularSwaggerView
from catalog.views import ProductDetailView, ProductListCreateView
from inventory.views import (
    ProductStockAdjustView,
    ProductStockDetailView,
    ProductStockMovementListView,
    ProductStockReceiveView,
)
from orders.views import (
    ExpireReservationsOperationView,
    OrderCancelView,
    OrderDetailView,
    OrderListCreateView,
)
from payments.views import OrderPaymentListSubmitView

urlpatterns = [
    # OpenAPI / Swagger Documentation
    path("api/schema/", SpectacularAPIView.as_view(), name="schema"),
    path("api/docs/", SpectacularSwaggerView.as_view(url_name="schema"), name="swagger-ui"),
    path("api/redoc/", SpectacularRedocView.as_view(url_name="schema"), name="redoc"),

    # Catalog
    path("api/v1/products/", ProductListCreateView.as_view(), name="product-list-create"),
    path("api/v1/products/<uuid:product_id>/", ProductDetailView.as_view(), name="product-detail"),

    # Inventory
    path("api/v1/products/<uuid:product_id>/stock/", ProductStockDetailView.as_view(), name="product-stock"),
    path("api/v1/products/<uuid:product_id>/stock/receive/", ProductStockReceiveView.as_view(), name="product-stock-receive"),
    path("api/v1/products/<uuid:product_id>/stock/adjust/", ProductStockAdjustView.as_view(), name="product-stock-adjust"),
    path("api/v1/products/<uuid:product_id>/stock/movements/", ProductStockMovementListView.as_view(), name="product-stock-movements"),

    # Orders & Operations
    path("api/v1/orders/", OrderListCreateView.as_view(), name="order-list-create"),
    path("api/v1/orders/<uuid:order_id>/", OrderDetailView.as_view(), name="order-detail"),
    path("api/v1/orders/<uuid:order_id>/cancel/", OrderCancelView.as_view(), name="order-cancel"),
    path("api/v1/operations/expire-reservations/", ExpireReservationsOperationView.as_view(), name="expire-reservations"),

    # Payments
    path("api/v1/orders/<uuid:order_id>/payments/", OrderPaymentListSubmitView.as_view(), name="order-payment-list-submit"),
]