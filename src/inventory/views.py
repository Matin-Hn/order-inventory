from drf_spectacular.utils import extend_schema
from rest_framework.response import Response
from rest_framework.views import APIView
from common.pagination import StandardPagination
from inventory.selectors import get_stock_for_product, list_stock_movements_for_product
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
        stock = get_stock_for_product(product_id=product_id)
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
        qs = list_stock_movements_for_product(product_id=product_id)
        paginator = StandardPagination()
        page = paginator.paginate_queryset(qs, request, view=self)
        return paginator.get_paginated_response(StockMovementOutputSerializer(page, many=True).data)