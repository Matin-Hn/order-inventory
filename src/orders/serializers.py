from rest_framework import serializers
from orders.models import Order, OrderItem
from payments.serializers import PaymentAttemptOutputSerializer


class OrderItemInputSerializer(serializers.Serializer):
    product_id = serializers.UUIDField()
    quantity = serializers.IntegerField(min_value=1)


class OrderCreateSerializer(serializers.Serializer):
    customer_id = serializers.CharField(max_length=100)
    items = OrderItemInputSerializer(many=True, allow_empty=False)


class OrderCancelSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=255, required=False, default="Cancelled by customer")


class OrderItemOutputSerializer(serializers.ModelSerializer):
    product_id = serializers.UUIDField(source="product.id", read_only=True)
    sku = serializers.CharField(source="product.sku", read_only=True)
    product_name = serializers.CharField(source="product.name", read_only=True)

    class Meta:
        model = OrderItem
        fields = [
            "id",
            "product_id",
            "sku",
            "product_name",
            "quantity",
            "unit_price",
            "line_total",
        ]


class OrderOutputSerializer(serializers.ModelSerializer):
    items = OrderItemOutputSerializer(many=True, read_only=True)
    payment_attempts = PaymentAttemptOutputSerializer(many=True, read_only=True)

    class Meta:
        model = Order
        fields = [
            "id",
            "customer_id",
            "status",
            "total_amount",
            "currency",
            "reservation_expires_at",
            "confirmed_at",
            "cancelled_at",
            "cancellation_reason",
            "items",
            "payment_attempts",
            "created_at",
            "updated_at",
        ]