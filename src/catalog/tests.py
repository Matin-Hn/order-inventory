import uuid
from rest_framework import status
from rest_framework.test import APITestCase
from catalog.models import Product
from catalog.services import create_product, deactivate_product, update_product
from common.exceptions import ConflictDomainError, ValidationDomainError


class CatalogServiceAndAPITestCase(APITestCase):
    def test_create_list_get_update_deactivate_product_flow(self):
        # Create product with integer Iranian Toman (IRT) price
        create_resp = self.client.post(
            "/api/v1/products/",
            {
                "sku": "KB-MECH-01",
                "name": "Mechanical Keyboard",
                "description": "Tactile switches",
                "price": 3500000,
            },
            format="json",
        )
        self.assertEqual(create_resp.status_code, status.HTTP_201_CREATED)
        product_id = create_resp.data["id"]
        self.assertEqual(create_resp.data["sku"], "KB-MECH-01")
        self.assertEqual(create_resp.data["price"], 3500000)
        self.assertTrue(create_resp.data["is_active"])

        # Retrieve product detail
        get_resp = self.client.get(f"/api/v1/products/{product_id}/")
        self.assertEqual(get_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(get_resp.data["name"], "Mechanical Keyboard")

        # Update product price and name
        patch_resp = self.client.patch(
            f"/api/v1/products/{product_id}/",
            {"name": "Mechanical Keyboard Pro", "price": 4200000},
            format="json",
        )
        self.assertEqual(patch_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(patch_resp.data["name"], "Mechanical Keyboard Pro")
        self.assertEqual(patch_resp.data["price"], 4200000)

        # Deactivate product (soft delete)
        del_resp = self.client.delete(f"/api/v1/products/{product_id}/")
        self.assertEqual(del_resp.status_code, status.HTTP_200_OK)
        self.assertFalse(del_resp.data["is_active"])

        # Default listing excludes inactive products
        list_active = self.client.get("/api/v1/products/")
        self.assertEqual(list_active.status_code, status.HTTP_200_OK)
        self.assertEqual(list_active.data["count"], 0)

        # Explicit flag includes inactive products
        list_all = self.client.get("/api/v1/products/?include_inactive=true")
        self.assertEqual(list_all.status_code, status.HTTP_200_OK)
        self.assertEqual(list_all.data["count"], 1)

    def test_duplicate_sku_returns_conflict(self):
        create_product(sku="DUP-SKU", name="Item A", price=100000)

        resp = self.client.post(
            "/api/v1/products/",
            {"sku": "DUP-SKU", "name": "Item B", "price": 200000},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(resp.data["error"]["code"], "conflict")

        with self.assertRaises(ConflictDomainError):
            create_product(sku="DUP-SKU", name="Item C", price=300000)

    def test_rejects_non_positive_or_fractional_prices(self):
        for bad_price in (0, -5000, "19.99"):
            resp = self.client.post(
                "/api/v1/products/",
                {"sku": f"BAD-{bad_price}", "name": "Bad Price", "price": bad_price},
                format="json",
            )
            self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

        with self.assertRaises(ValidationDomainError):
            create_product(sku="ZERO-SVC", name="Zero", price=0)

        product = create_product(sku="OK-SVC", name="Valid", price=50000)
        with self.assertRaises(ValidationDomainError):
            update_product(product_id=product.id, price=-10)

    def test_default_description_is_empty_string_and_unknown_id_returns_404(self):
        product = create_product(sku="NO-DESC", name="Minimal Product", price=25000)
        self.assertEqual(product.description, "")
        self.assertEqual(Product.objects.get(id=product.id).description, "")

        resp = self.client.get(f"/api/v1/products/{uuid.uuid4()}/")
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(resp.data["error"]["code"], "not_found")

    def test_deactivate_product_service(self):
        product = create_product(sku="DEACT-01", name="Temporary", price=10000)
        updated = deactivate_product(product_id=product.id)
        self.assertFalse(updated.is_active)
