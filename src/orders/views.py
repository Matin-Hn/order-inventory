from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView
from common.idempotency import IDEMPOTENCY_HEADER_PARAM, idempotent_endpoint
from common.pagination import StandardPagination
from orders.selectors import get_order_by_id, list_orders
from orders.serializers import (
    OrderCancelSerializer,
    OrderCreateSerializer,
    OrderOutputSerializer,
)
from orders.services import (
    OrderLineInput,
    cancel_order,
    create_order,
    expire_overdue_reservations,
)


class OrderListCreateView(APIView):
    @extend_schema(
        summary="List orders (optionally filtered by customer_id)",
        parameters=[
            OpenApiParameter(name="customer_id", type=str, required=False),
        ],
        responses={200: OrderOutputSerializer(many=True)},
    )
    def get(self, request):
        customer_id = request.query_params.get("customer_id")
        qs = list_orders(customer_id=customer_id)
        paginator = StandardPagination()
        page = paginator.paginate_queryset(qs, request, view=self)
        return paginator.get_paginated_response(OrderOutputSerializer(page, many=True).data)

    @extend_schema(
        summary="Place a new order and reserve stock",
        parameters=[IDEMPOTENCY_HEADER_PARAM],
        request=OrderCreateSerializer,
        responses={201: OrderOutputSerializer},
    )
    @idempotent_endpoint(scope="orders:create", required=True)
    def post(self, request):
        serializer = OrderCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        line_inputs = [
            OrderLineInput(product_id=item["product_id"], quantity=item["quantity"])
            for item in serializer.validated_data["items"]
        ]
        order = create_order(
            customer_id=serializer.validated_data["customer_id"],
            items=line_inputs,
        )
        order = get_order_by_id(order_id=order.id)
        return Response(OrderOutputSerializer(order).data, status=status.HTTP_201_CREATED)


class OrderDetailView(APIView):
    @extend_schema(summary="Retrieve order details", responses={200: OrderOutputSerializer})
    def get(self, request, order_id):
        order = get_order_by_id(order_id=order_id)
        return Response(OrderOutputSerializer(order).data)


class OrderCancelView(APIView):
    @extend_schema(
        summary="Cancel a pending order and release reserved stock",
        request=OrderCancelSerializer,
        responses={200: OrderOutputSerializer},
    )
    def post(self, request, order_id):
        serializer = OrderCancelSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        cancel_order(order_id=order_id, reason=serializer.validated_data["reason"])
        order = get_order_by_id(order_id=order_id)
        return Response(OrderOutputSerializer(order).data)


class ExpireReservationsOperationView(APIView):
    @extend_schema(
        summary="Trigger sweep of expired unpaid order reservations",
        request=None,
        responses={200: {"type": "object", "properties": {"expired_count": {"type": "integer"}}}},
    )
    def post(self, request):
        count = expire_overdue_reservations()
        return Response({"expired_count": count}, status=status.HTTP_200_OK)