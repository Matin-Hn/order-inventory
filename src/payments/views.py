from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.response import Response
from rest_framework.views import APIView
from common.idempotency import idempotent_endpoint
from payments.serializers import PaymentAttemptOutputSerializer, PaymentSubmitSerializer
from payments.services import submit_payment

IDEMPOTENCY_HEADER_PARAM = OpenApiParameter(
    name="Idempotency-Key",
    type=str,
    location=OpenApiParameter.HEADER,
    required=True,
    description="Unique client-generated key to safely retry mutating requests.",
)


class OrderPaymentSubmitView(APIView):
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