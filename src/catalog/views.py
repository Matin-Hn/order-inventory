from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView
from catalog.models import Product
from catalog.selectors import list_products
from catalog.serializers import (
    ProductCreateSerializer,
    ProductOutputSerializer,
    ProductUpdateSerializer,
)
from catalog.services import create_product, deactivate_product, update_product
from common.exceptions import NotFoundDomainError
from common.pagination import StandardPagination


class ProductListCreateView(APIView):
    @extend_schema(
        summary="List products",
        parameters=[
            OpenApiParameter(
                name="include_inactive",
                type=bool,
                required=False,
                description="Set to true to include deactivated products.",
            )
        ],
        responses={200: ProductOutputSerializer(many=True)},
    )
    def get(self, request):
        include_inactive = request.query_params.get("include_inactive", "false").lower() == "true"
        qs = list_products(active_only=not include_inactive)
        paginator = StandardPagination()
        page = paginator.paginate_queryset(qs, request, view=self)
        serializer = ProductOutputSerializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)

    @extend_schema(
        summary="Create a new product",
        request=ProductCreateSerializer,
        responses={201: ProductOutputSerializer},
    )
    def post(self, request):
        serializer = ProductCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        product = create_product(**serializer.validated_data)
        return Response(ProductOutputSerializer(product).data, status=status.HTTP_201_CREATED)


class ProductDetailView(APIView):
    def _get_product(self, product_id):
        product = Product.objects.select_related("stock").filter(id=product_id).first()
        if product is None:
            raise NotFoundDomainError("Product not found.")
        return product

    @extend_schema(summary="Retrieve product details", responses={200: ProductOutputSerializer})
    def get(self, request, product_id):
        product = self._get_product(product_id)
        return Response(ProductOutputSerializer(product).data)

    @extend_schema(
        summary="Update product fields",
        request=ProductUpdateSerializer,
        responses={200: ProductOutputSerializer},
    )
    def patch(self, request, product_id):
        serializer = ProductUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        product = update_product(product_id=product_id, **serializer.validated_data)
        return Response(ProductOutputSerializer(product).data)

    @extend_schema(summary="Deactivate a product", responses={200: ProductOutputSerializer})
    def delete(self, request, product_id):
        product = deactivate_product(product_id=product_id)
        return Response(ProductOutputSerializer(product).data)