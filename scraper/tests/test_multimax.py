from __future__ import annotations

import sys
import unittest
import os
from unittest.mock import MagicMock, patch
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import multimax
import requests
from multimax import MultimaxScraper, MultimaxAccessDeniedError, decode_devalue


class MultimaxTests(unittest.TestCase):
    def test_catalog_request_includes_current_public_site_headers(self):
        scraper = MultimaxScraper()
        self.assertEqual(scraper.session.headers["x-eco-csrf"], "1")
        self.assertEqual(scraper.session.headers["Origin"], multimax.BASE_URL)
        response = MagicMock(status_code=200)
        response.json.return_value = {"products": [], "meta": {"totalPages": 1}}
        scraper.session.post = MagicMock(return_value=response)
        self.assertEqual(scraper.fetch_page(1)["meta"]["totalPages"], 1)
        self.assertEqual(scraper.session.post.call_args.kwargs["json"]["page"], 1)

    @patch("multimax.time.sleep")
    def test_access_denied_is_not_retried(self, sleep):
        for status, code in [(403,"CROSS_SITE_REQUEST"),(403,"FORBIDDEN"),(401,"UNAUTHORIZED")]:
            scraper = MultimaxScraper()
            response = MagicMock(status_code=status)
            response.json.return_value = {"code":code}
            scraper.session.post = MagicMock(return_value=response)
            with self.assertRaisesRegex(MultimaxAccessDeniedError, code):
                scraper.fetch_page(1)
            scraper.session.post.assert_called_once()
        sleep.assert_not_called()

    def test_html_denial_is_reported_without_json_error_or_retry(self):
        scraper = MultimaxScraper()
        response = MagicMock(status_code=403)
        response.json.side_effect = ValueError("HTML response")
        scraper.session.post = MagicMock(return_value=response)
        with self.assertRaisesRegex(MultimaxAccessDeniedError, "HTTP 403.*ACCESS_DENIED"):
            scraper.fetch_page(1)
        scraper.session.post.assert_called_once()

    @patch("multimax.time.sleep")
    def test_transient_failure_can_recover(self, sleep):
        scraper = MultimaxScraper()
        failure = MagicMock(status_code=503)
        failure.raise_for_status.side_effect = requests.HTTPError("503 unavailable")
        success = MagicMock(status_code=200)
        success.json.return_value = {"products": [{"sku":"A"}], "meta":{"totalPages":1}}
        scraper.session.post = MagicMock(side_effect=[failure,success])
        self.assertEqual(scraper.fetch_page(1)["products"][0]["sku"], "A")
        self.assertEqual(scraper.session.post.call_count,2)
        sleep.assert_called_once_with(2)

    @patch("multimax.notify_failure", return_value={"telegram": False, "email": False})
    @patch("multimax.refresh_competitor_matches")
    @patch("multimax.Database")
    def test_denied_second_page_does_not_publish_partial_capture(self, database_class, matching, notify):
        database = database_class.return_value
        database.create_job.return_value = "test-job"
        first_page = {"products":[{"sku":"A","name":"Producto","price":250}],"meta":{"totalPages":2}}
        with patch.object(MultimaxScraper,"fetch_page",side_effect=[first_page,MultimaxAccessDeniedError("HTTP 403 (FORBIDDEN)")]), \
             patch("multimax.time.sleep"), \
             patch.dict(os.environ,{"DATABASE_URL":"unused","TRIGGER_TYPE":"manual"}):
            self.assertEqual(multimax.main(),1)
        database.save_products.assert_not_called()
        matching.assert_not_called()
        self.assertEqual(database.finish_job.call_args.kwargs["status"],"failed")
        self.assertEqual(database.finish_job.call_args.kwargs["products_saved"],0)
        notify.assert_called_once()

    def test_decodes_astro_devalue_response(self):
        payload = [{"products": 1, "meta": 2}, [3], {"total": 4, "totalPages": 5}, {"sku": 6, "name": 7}, 2963, 60, "Q50S939GUS2", "Televisor TCL 50 pulgadas"]
        decoded = decode_devalue(payload)
        self.assertEqual(decoded["meta"]["total"], 2963)
        self.assertEqual(decoded["products"][0]["sku"], "Q50S939GUS2")

    def test_uses_public_price_instead_of_internal_savings_price(self):
        raw = {
            "id": "remote-1", "sku": "Q50S939GUS2", "name": "Televisor TCL 50 pulgadas 4K",
            "slug": "televisor-tcl-50", "price": 450, "salePrice": 399.99, "onSale": True,
            "stockStatus": "instock", "stock": None, "brand": {"name": "TCL"},
            "categories": [{"name": "Audio y TV"}, {"name": "Televisores"}],
            "image": {"url": "https://example.test/tv.jpg"},
        }
        product = MultimaxScraper().parse_product(raw, datetime.now(timezone.utc))
        self.assertIsNotNone(product)
        self.assertEqual(str(product.price_usd), "450.00")
        self.assertIsNone(product.list_price_usd)
        self.assertEqual(product.metadata["alternateSalePrice"], 399.99)
        self.assertEqual(product.metadata["pricingRule"], "public_product_detail")
        self.assertEqual(product.brand, "TCL")
        self.assertEqual(product.category, "Televisores")
        self.assertEqual(product.model, "Q50S939GUS2")
        self.assertTrue(product.in_stock)

    def test_preserves_a_real_regular_price_when_it_is_above_public_price(self):
        raw = {
            "id": "remote-2", "sku": "CUHF5TD", "name": "Aire Split Fan-Coil 5 Tn Frigilux",
            "slug": "aire-split-frigilux-fan-coil-5-tn-ducteria-horizontal",
            "price": 2884, "regularPrice": 3000, "salePrice": 2307.99, "onSale": True,
            "stockStatus": "instock", "brand": {"name": "FRIGILUX"},
        }
        product = MultimaxScraper().parse_product(raw, datetime.now(timezone.utc))
        self.assertEqual(str(product.price_usd), "2884.00")
        self.assertEqual(str(product.list_price_usd), "3000.00")
        self.assertEqual(product.metadata["precioAhorroUsd"], None)


if __name__ == "__main__":
    unittest.main()

