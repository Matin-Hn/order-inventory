# src/inventory/serializers.py
from rest_framework import serializers
from inventory.models import Stock, StockMovement


class StockOutputSerializer(serializers.ModelSerializer):
    product_id = serializers.UUIDField(source="product.id", read_only=True)
    sku = serializers.CharField(source="product.sku", read_only=True)
    product_name = serializers.CharField(source="product.name", read_only=True)

    class Meta:
        model = Stock
        fields = [
            "product_id",
            "sku",
            "product_name",
            "available_quantity",
            "reserved_quantity",
            "updated_at",
        ]


class StockReceiveSerializer(serializers.Serializer):
    quantity = serializers.IntegerField(min_value=1)
    reference_id = serializers.CharField(max_length=64, required=False, default="MANUAL")
    reason = serializers.CharField(max_length=255, required=False, default="Stock received")


class StockAdjustSerializer(serializers.Serializer):
    quantity_delta = serializers.IntegerField()
    reference_id = serializers.CharField(max_length=64, required=False, default="MANUAL")
    reason = serializers.CharField(max_length=255, required=False, default="Manual stock adjustment")

    def validate_quantity_delta(self, value):
        if value == 0:
            raise serializers.ValidationError("quantity_delta cannot be zero.")
        return value


class StockMovementOutputSerializer(serializers.ModelSerializer):
    class Meta:
        model = StockMovement
        fields = [
            "id",
            "movement_type",
            "quantity_delta",
            "available_after",
            "reserved_after",
            "reference_type",
            "reference_id",
            "reason",
            "created_at",
        ]