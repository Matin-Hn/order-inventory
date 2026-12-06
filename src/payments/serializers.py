from rest_framework import serializers
from payments.models import PaymentAttempt


class PaymentSubmitSerializer(serializers.Serializer):
    simulate_outcome = serializers.ChoiceField(
        choices=["SUCCEED", "FAIL"],
        required=False,
        default="SUCCEED",
    )


class PaymentAttemptOutputSerializer(serializers.ModelSerializer):
    order_id = serializers.UUIDField(source="order.id", read_only=True)
    order_status = serializers.CharField(source="order.status", read_only=True)

    class Meta:
        model = PaymentAttempt
        fields = [
            "id",
            "order_id",
            "order_status",
            "amount",
            "status",
            "provider_reference",
            "failure_reason",
            "created_at",
        ]   