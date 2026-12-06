# src/inventory/views.py
from drf_spectacular.utils import extend_schema
from rest_framework.response import Response
from rest_framework.views import APIView
from common.exceptions import NotFoundDomainError
from common.pagination import StandardPagination
from inventory.models import Stock, StockMovement
from inventory.serializers import (
    StockAdjustSerializer,
    StockMovementOutputSerializer,
    StockOutputSerializer,
    StockReceiveSerializer,
)
from inventory.services import adjust_stock, receive_stock


class ProductStockDetailView(APIView):
    @extend_schema(summary="View product stock", responses={200: StockOutputSerializer})
    def get(self, request, product_id):
        stock = Stock.objects.select_related("product").filter(product_id=product_id).first()
        if stock is None:
            raise NotFoundDomainError("Stock record not found.")
        return Response(StockOutputSerializer(stock).data)


class ProductStockReceiveView(APIView):
    @extend_schema(
        summary="Receive new inventory for a product",
        request=StockReceiveSerializer,
        responses={200: StockOutputSerializer},
    )
    def post(self, request, product_id):
        serializer = StockReceiveSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        stock = receive_stock(product_id=product_id, **serializer.validated_data)
        return Response(StockOutputSerializer(stock).data)


class ProductStockAdjustView(APIView):
    @extend_schema( 
        summary="Manually adjust inventory for a product",
        request=StockAdjustSerializer,
        responses={200: StockOutputSerializer},
    )
    def post(self, request, product_id):
        serializer = StockAdjustSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        stock = adjust_stock(product_id=product_id, **serializer.validated_data)
        return Response(StockOutputSerializer(stock).data)


class ProductStockMovementListView(APIView):
    @extend_schema(
        summary="List stock audit movements for a product",
        responses={200: StockMovementOutputSerializer(many=True)},
    )
    def get(self, request, product_id):
        if not Stock.objects.filter(product_id=product_id).exists():
            raise NotFoundDomainError("Stock record not found.")
        qs = StockMovement.objects.filter(stock__product_id=product_id).order_by("-created_at")
        paginator = StandardPagination()
        page = paginator.paginate_queryset(qs, request, view=self)
        return paginator.get_paginated_response(StockMovementOutputSerializer(page, many=True).data)