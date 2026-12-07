import uuid
from django.db import IntegrityError, transaction
from django.test import TransactionTestCase
from rest_framework import status
from rest_framework.test import APITestCase
from catalog.services import create_product
from common.exceptions import ConflictDomainError, ValidationDomainError
from inventory.models import Stock, StockMovement
from inventory.services import StockLineItem, adjust_stock, receive_stock, reserve_items


class InventoryServiceAndAPITestCase(APITestCase):
    def setUp(self):
        self.product = create_product(sku="MOUSE-01", name="Wireless Mouse", price=850000)

    def test_view_stock_lazily_initializes_zero_balance(self):
        resp = self.client.get(f"/api/v1/products/{self.product.id}/stock/")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["available_quantity"], 0)
        self.assertEqual(resp.data["reserved_quantity"], 0)
        self.assertEqual(resp.data["sku"], "MOUSE-01")

    def test_view_stock_unknown_product_returns_404(self):
        resp = self.client.get(f"/api/v1/products/{uuid.uuid4()}/stock/")
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_receive_and_adjust_stock_with_audit_movements(self):
        receive_resp = self.client.post(
            f"/api/v1/products/{self.product.id}/stock/receive/",
            {"quantity": 25, "reference_id": "PO-1001", "reason": "Initial warehouse delivery"},
            format="json",
        )
        self.assertEqual(receive_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(receive_resp.data["available_quantity"], 25)
        self.assertEqual(receive_resp.data["reserved_quantity"], 0)

        adjust_resp = self.client.post(
            f"/api/v1/products/{self.product.id}/stock/adjust/",
            {"quantity_delta": -5, "reference_id": "ADJ-01", "reason": "Damaged units"},
            format="json",
        )
        self.assertEqual(adjust_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(adjust_resp.data["available_quantity"], 20)

        movements_resp = self.client.get(f"/api/v1/products/{self.product.id}/stock/movements/")
        self.assertEqual(movements_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(movements_resp.data["count"], 2)
        results = movements_resp.data["results"]
        self.assertEqual(results[0]["movement_type"], StockMovement.MovementType.ADJUST)
        self.assertEqual(results[0]["quantity_delta"], -5)
        self.assertEqual(results[0]["available_after"], 20)
        self.assertEqual(results[1]["movement_type"], StockMovement.MovementType.RECEIVE)
        self.assertEqual(results[1]["quantity_delta"], 25)
        self.assertEqual(results[1]["available_after"], 25)

    def test_rejects_invalid_quantities_and_prevents_negative_stock(self):
        receive_stock(product_id=self.product.id, quantity=5)

        # Zero / negative receive rejected
        for qty in (0, -3):
            resp = self.client.post(
                f"/api/v1/products/{self.product.id}/stock/receive/",
                {"quantity": qty},
                format="json",
            )
            self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

        # Zero adjustment delta rejected
        resp = self.client.post(
            f"/api/v1/products/{self.product.id}/stock/adjust/",
            {"quantity_delta": 0},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

        # Negative adjustment below available rejected with 409 Conflict
        resp = self.client.post(
            f"/api/v1/products/{self.product.id}/stock/adjust/",
            {"quantity_delta": -6},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_409_CONFLICT)

        stock = Stock.objects.get(product=self.product)
        self.assertEqual(stock.available_quantity, 5)

        with self.assertRaises(ValidationDomainError):
            receive_stock(product_id=self.product.id, quantity=0)
        with self.assertRaises(ValidationDomainError):
            adjust_stock(product_id=self.product.id, quantity_delta=0)
        with self.assertRaises(ConflictDomainError):
            adjust_stock(product_id=self.product.id, quantity_delta=-10)

    def test_database_check_constraint_forbids_negative_stock(self):
        stock = receive_stock(product_id=self.product.id, quantity=3)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Stock.objects.filter(id=stock.id).update(available_quantity=-1)


class InventoryTransactionContractTestCase(TransactionTestCase):
    def test_reserve_items_requires_active_transaction(self):
        product = create_product(sku="TX-GUARD-01", name="Cable", price=100000)
        receive_stock(product_id=product.id, quantity=5)
        with self.assertRaises(RuntimeError):
            reserve_items(
                order_id=uuid.uuid4(),
                items=[StockLineItem(product_id=product.id, quantity=1)],
            )
