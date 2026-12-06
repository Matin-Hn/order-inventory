from decimal import Decimal
from rest_framework import serializers
from catalog.models import Product


class ProductOutputSerializer(serializers.ModelSerializer):
    available_quantity = serializers.IntegerField(source="stock.available_quantity", read_only=True)
    reserved_quantity = serializers.IntegerField(source="stock.reserved_quantity", read_only=True)

    class Meta:
        model = Product
        fields = [
            "id",
            "sku",
            "name",
            "description",
            "price",
            "is_active",
            "available_quantity",
            "reserved_quantity",
            "created_at",
            "updated_at",
        ]


class ProductCreateSerializer(serializers.Serializer):
    sku = serializers.CharField(max_length=64)
    name = serializers.CharField(max_length=255)
    description = serializers.CharField(required=False, allow_blank=True, default="")
    price = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=1)
    is_active = serializers.BooleanField(required=False, default=True)


class ProductUpdateSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=255, required=False)
    description = serializers.CharField(required=False, allow_blank=True)
    price = serializers.DecimalField(
        max_digits=12, decimal_places=2, min_value=1, required=False
    )
    is_active = serializers.BooleanField(required=False)