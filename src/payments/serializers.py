from rest_framework import serializers
from payments.gateway import PaymentSimulationOutcome
from payments.models import PaymentAttempt


class PaymentSubmitSerializer(serializers.Serializer):
    simulate_outcome = serializers.ChoiceField(
        choices=[outcome.value for outcome in PaymentSimulationOutcome],
        required=False,
        default=PaymentSimulationOutcome.SUCCEED.value,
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