from drf_spectacular.utils import extend_schema
from rest_framework.response import Response
from rest_framework.views import APIView
from common.idempotency import IDEMPOTENCY_HEADER_PARAM, idempotent_endpoint
from common.pagination import StandardPagination
from payments.selectors import list_payment_attempts_for_order
from payments.serializers import PaymentAttemptOutputSerializer, PaymentSubmitSerializer
from payments.services import submit_payment


class OrderPaymentListSubmitView(APIView):
    @extend_schema(
        summary="List payment attempts for an order",
        responses={200: PaymentAttemptOutputSerializer(many=True)},
    )
    def get(self, request, order_id):
        qs = list_payment_attempts_for_order(order_id=order_id)
        paginator = StandardPagination()
        page = paginator.paginate_queryset(qs, request, view=self)
        return paginator.get_paginated_response(
            PaymentAttemptOutputSerializer(page, many=True).data
        )

    @extend_schema(
        summary="Submit simulated payment for an order",
        parameters=[IDEMPOTENCY_HEADER_PARAM],
        request=PaymentSubmitSerializer,
        responses={200: PaymentAttemptOutputSerializer},
    )
    @idempotent_endpoint(scope="payments:submit", required=True)
    def post(self, request, order_id):
        serializer = PaymentSubmitSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        attempt = submit_payment(
            order_id=order_id,
            simulate_outcome=serializer.validated_data["simulate_outcome"],
        )
        return Response(PaymentAttemptOutputSerializer(attempt).data)