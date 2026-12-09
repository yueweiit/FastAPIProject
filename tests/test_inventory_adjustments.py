"""真实库存路由与独立 SQLite，验证盘点对照、过账及反向流水。"""
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from sqlalchemy import func, select

from models import (AccountingPeriod, BatchChangeLog, BatchImpairmentStore, InventoryAdjustment,
                    InventoryAdjustmentLine, InventoryBatch, InventoryStockCount, Product, Sale, SettlementEntry, Store)
from routers.reports import _load_inventory_impairment_report_rows
from routers.sales import router as sales_router
from services.accounting_periods import _snapshot_rows
from services.fifo import fifo_sell
from services.inventory_adjustment_ledger import hold_sales_before_adjustment
from tests import test_inventory_workspace as workspace
from tests.test_sales_name_import import source_file


class InventoryAdjustmentTests(unittest.IsolatedAsyncioTestCase):
    setUp = workspace.InventoryWorkspaceTests.setUp
    asyncTearDown = workspace.InventoryWorkspaceTests.asyncTearDown
    record_query = workspace.InventoryWorkspaceTests.record_query
    add_sale = workspace.InventoryWorkspaceTests.add_sale
    today = date(2026, 9, 30)

    async def asyncSetUp(self):
        self.now = datetime(2026, 9, 30, 16)
        self.actor = SimpleNamespace(id=7, username="U7", role="admin", store_id=7)
        clock = patch("services.inventory_adjustments.business_now", side_effect=lambda: self.now)
        count_clock = patch("routers.inventory.business_now", side_effect=lambda: self.now)
        calendar = patch("routers.inventory.business_today", side_effect=lambda: self.now.date())
        for mock in (clock, count_clock, calendar):
            mock.start()
            self.addCleanup(mock.stop)

    async def get_ok(self, path, **params):
        response = await self.client.get(path, params=params)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    async def post_ok(self, path, payload=None):
        response = await self.client.post(path, json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    async def assessment(self, day=None, product_id=1):
        return (await self.get_ok("/inventory/assessment", as_of=day or self.today, product_id=product_id))["items"][0]

    async def count(self, actual, product_id=1, key="adjustment-test-count-01"):
        row = await self.assessment(product_id=product_id)
        return await self.post_ok("/inventory/stock-counts", {"product_id": product_id, "count_date": str(self.today),
            "actual_quantity": actual, "ledger_version": row["ledger_version"], "request_key": key,
            "batch_basis_version": row["batch_basis_version"],
            "previous_id": row["count"]["id"] if row["count"] else None})

    async def prepare(self, count, payload=None):
        path = f"/inventory/stock-counts/{count['id']}"
        plan = await self.post_ok(f"{path}/adjustment-preview", payload or {})
        request = {**(payload or {}), "preview_version": plan["preview_version"], "documents_checked": True,
                   "reason": "测试盘点差异"}
        return plan, f"{path}/adjustments", request

    async def test_loss_posts_once_reconciles_stock_and_reverses_with_original_provision(self):
        batch = self.session.get(InventoryBatch, 1)
        batch.quantity, batch.remaining_quantity = 581, 551
        self.session.get(Product, 1).product_type = "new"
        self.session.commit()
        count = await self.count(449)
        plan, path, request = await self.prepare(count)
        self.assertEqual((plan["before_quantity"], plan["after_quantity"], plan["quantity_delta"]), (551, 449, -102))
        self.assertEqual(plan["lines"][0]["batch_no"], "B1")
        self.assertEqual(self.session.get(InventoryBatch, 1).remaining_quantity, 551)
        document = await self.post_ok(path, request)
        self.assertEqual((await self.post_ok(path, request))["id"], document["id"])
        self.assertEqual(self.session.scalar(select(func.count()).select_from(InventoryAdjustment)), 1)
        self.assertEqual(self.session.scalar(select(func.count()).select_from(Sale)), 2)
        self.assertEqual(Decimal(document["lines"][0]["provision_transfer"]), Decimal("147.9"))
        self.assertEqual(self.session.get(InventoryBatch, 1).quantity, 581)
        overview = await self.get_ok("/inventory/overview", product_id=1)
        self.assertEqual(overview["items"][0]["stock_quantity"], 449)
        day = (await self.get_ok("/inventory/daily", month="2026-09-01", product_id=1))["items"][0]["days"][-1]
        self.assertEqual((day["adjustment"], day["closing_quantity"], day["outbound"]), (-102, 449, 0))
        movement = await self.get_ok("/inventory/movements", product_id=1, day=self.today, kind="adjustment")
        self.assertEqual((movement["items"][0]["kind"], movement["items"][0]["reference"]), ("count_loss", document["number"]))
        row = await self.assessment()
        self.assertEqual((row["system_quantity"], row["count"]["system_quantity"], row["count"]["difference"]), (449, 551, -102))
        self.assertFalse(row["count_basis_changed"])
        self.assertEqual(row["batches"][0]["quantity"], 449)
        self.assertEqual((await self.assessment(date(2026, 9, 29)))["system_quantity"], 551)
        self.assertEqual((await self.get_ok("/inventory/stock-adjustments", product_id=1))["total"], 1)
        report = next(row for row in await _load_inventory_impairment_report_rows(
            workspace.InventoryReadSession(self.session), self.today) if row["batch_id"] == 1)
        self.assertEqual((report["quantity"], report["sold_quantity"], report["inventory_amount"]), (449, 30, Decimal("4490")))
        self.assertEqual(report["monthly_count_provision_transfer"], Decimal("147.9"))
        snapshots = await _snapshot_rows(workspace.InventoryReadSession(self.session), AccountingPeriod(period_end=self.today))
        self.assertEqual(next(item.quantity for item in snapshots if item.batch_id == 1), 449)

        prefix = f"/inventory/stock-adjustments/{document['id']}"
        reversal = await self.post_ok(f"{prefix}/reverse-preview")
        payload = {"reason": "复核后冲销", "preview_version": reversal["preview_version"]}
        reversed_doc = await self.post_ok(f"{prefix}/reverse", payload)
        self.assertEqual((await self.post_ok(f"{prefix}/reverse", payload))["id"], reversed_doc["id"])
        self.assertEqual(reversed_doc["stock_count_id"], count["id"])
        self.assertEqual(Decimal(reversed_doc["lines"][0]["provision_transfer"]), Decimal("-147.9"))
        self.assertEqual((await self.get_ok(prefix))["reversal_id"], reversed_doc["id"])
        self.assertEqual((await self.assessment())["system_quantity"], 551)

    async def test_gain_creates_costed_batch_and_separate_adjustment_then_blocks_used_reversal(self):
        count = await self.count(4, product_id=3)
        plan, path, request = await self.prepare(count, {"unit_cost": "8.1250", "cost_reference": "实物成本凭据",
                                                         "impairment_store_ids": [8]})
        self.assertEqual(plan["kind"], "gain")
        document = await self.post_ok(path, request)
        line = document["lines"][0]
        self.assertEqual(line["store_names"], ["Store8"])
        self.assertEqual(Decimal(line["unit_cost"]), Decimal("8.125"))
        row = await self.assessment(product_id=3)
        self.assertEqual((row["system_quantity"], row["month_inbound"], Decimal(str(row["inventory_amount"]))),
                         (4, 0, Decimal("32.5")))
        day = (await self.get_ok("/inventory/daily", month="2026-09-01", product_id=3))["items"][0]["days"][-1]
        self.assertEqual((day["inbound"], day["adjustment"], day["closing_quantity"]), (0, 4, 4))
        self.assertIsNotNone(self.session.get(InventoryBatch, line["batch_id"]))
        self.session.get(Store, 8).is_active = False
        self.session.commit()
        self.assertEqual((await self.post_ok(path, request))["id"], document["id"])
        self.session.get(Store, 8).is_active = True
        self.session.commit()

        db = workspace.InventoryReadSession(self.session)
        with self.assertRaises(HTTPException) as caught:
            await fifo_sell(db, 3, "EARLY-SALE", 1, Decimal(20), sold_at=datetime(2026, 9, 30, 15), store_id=8)
        self.assertEqual(caught.exception.detail["code"], "inventory_adjustment_backdated")
        await db.rollback()
        candidate = {"components": [{"product": self.session.get(Product, 3)}], "is_inventory_sale": True,
                     "sold_at": datetime(2026, 9, 30, 15), "mapping_error": None}
        await hold_sales_before_adjustment(db, [candidate], {3})
        self.assertFalse(candidate["is_inventory_sale"])
        self.assertIn("盘点调整", candidate["mapping_error"])
        await fifo_sell(db, 3, "AFTER-COUNT", 1, Decimal(20), sold_at=datetime(2026, 9, 30, 17), user_id=8, store_id=8)
        response = await self.client.post(f"/inventory/stock-adjustments/{document['id']}/reverse-preview")
        self.assertEqual(response.json()["detail"]["code"], "inventory_adjustment_reversal_blocked")
        self.assertEqual(self.session.get(InventoryBatch, line["batch_id"]).remaining_quantity, 3)

    async def test_custom_allocation_and_preview_versions_require_fresh_count_and_admin(self):
        self.session.add(InventoryBatch(id=4, product_id=1, user_id=8, batch_no="OTHER", quantity=25,
                         remaining_quantity=25, purchase_price=7, unit_cost=7, arrived_at=datetime(2026, 9, 20)))
        self.session.commit()
        count = await self.count(80)
        selection = {"loss_allocations": [{"batch_id": 4, "quantity": 15}]}
        plan, path, request = await self.prepare(count, selection)
        self.assertEqual([line["batch_id"] for line in plan["lines"]], [4])
        self.actor.role = "operator"
        self.assertEqual((await self.client.post(path, json=request)).status_code, 403)
        self.actor.role = "admin"
        self.session.get(InventoryBatch, 4).unit_cost = Decimal(8)
        self.session.commit()
        stale = await self.client.post(path, json=request)
        self.assertEqual(stale.json()["detail"]["code"], "inventory_adjustment_preview_changed")
        self.assertEqual(self.session.get(InventoryBatch, 4).remaining_quantity, 25)
        _, path, request = await self.prepare(count, selection)
        await self.count(80, key="adjustment-test-count-02")
        stale_count = await self.client.post(path, json=request)
        self.assertEqual(stale_count.json()["detail"]["code"], "inventory_adjustment_count_changed")
        self.assertEqual(self.session.scalar(select(func.count()).select_from(InventoryAdjustment)), 0)

    async def test_sale_after_preview_requires_recount_without_posting_obsolete_difference(self):
        count = await self.count(66)
        _, path, request = await self.prepare(count)
        await fifo_sell(workspace.InventoryReadSession(self.session), 1, "LATER-SALE", 1, Decimal(20),
                        sold_at=datetime(2026, 9, 30, 16, 1), user_id=7, store_id=7)
        response = await self.client.post(path, json=request)
        self.assertEqual(response.json()["detail"]["code"], "inventory_adjustment_count_changed")
        row = await self.assessment()
        self.assertEqual(row["system_quantity"], 69)
        self.assertEqual(row["count"]["difference"], -4)
        self.assertTrue(row["count_basis_changed"])
        self.assertEqual(self.session.scalar(select(func.count()).select_from(InventoryAdjustment)), 0)

    async def test_failed_post_rolls_back_quantities_and_adjustment_document(self):
        count = await self.count(61)
        _, path, request = await self.prepare(count)
        with patch("services.inventory_adjustments.load_inventory_provision_data", side_effect=RuntimeError("rollback")):
            with self.assertRaisesRegex(RuntimeError, "rollback"):
                await self.client.post(path, json=request)
        self.assertEqual(self.session.scalar(select(func.count()).select_from(InventoryAdjustment)), 0)
        self.assertEqual(self.session.get(InventoryBatch, 1).remaining_quantity, 70)
        document = await self.post_ok(path, request)
        self.assertEqual(document["after_quantity"], 61)

    async def report_batch(self, store_id=None):
        db = workspace.InventoryReadSession(self.session)
        db.info.clear()
        return next(row for row in await _load_inventory_impairment_report_rows(db, self.now.date(), store_id)
                    if row["batch_id"] == 1)

    async def test_shared_batch_provision_balances_reconcile_loss_and_reversal(self):
        self.session.get(Product, 1).product_type = "new"
        self.session.add_all(BatchImpairmentStore(batch_id=1, store_id=owner) for owner in (7, 8))
        self.session.commit()
        _, path, request = await self.prepare(await self.count(60))
        document = await self.post_ok(path, request)
        for reversing in (False, True):
            if reversing:
                self.now = datetime(2026, 10, 1, 16)
                prefix = f"/inventory/stock-adjustments/{document['id']}"
                preview = await self.post_ok(f"{prefix}/reverse-preview")
                await self.post_ok(f"{prefix}/reverse", {"reason": "盘亏冲回", "preview_version": preview["preview_version"]})
            total = await self.report_batch()
            stores = [await self.report_batch(owner) for owner in (7, 8)]
            self.assertEqual(total["monthly_count_provision_transfer"], Decimal("-14.50" if reversing else "14.50"))
            self.assertEqual(sum(row["impairment_amount"] for row in stores), total["impairment_amount"])
            self.assertEqual(sum(row["monthly_count_provision_transfer"] for row in stores),
                             total["monthly_count_provision_transfer"])
            for row in stores:
                self.assertEqual(row["impairment_amount"], row["opening_impairment_amount"]
                    + row["monthly_total_impairment_amount"] - row["monthly_writeoff_amount"]
                    - row["monthly_count_provision_transfer"])
            batch = (await self.assessment(self.now.date()))["batches"][0]
            self.assertEqual([Decimal(str(owner["impairment_amount"])) for owner in batch["store_allocations"]],
                             [row["impairment_amount"] for row in stores])

    async def test_backdated_sales_after_reversal_preserve_historic_stock_across_entry_points(self):
        self.app.include_router(sales_router)
        _, path, request = await self.prepare(await self.count(50))
        document = await self.post_ok(path, request)
        self.now = datetime(2026, 10, 1, 16)
        await self.post_ok("/sales", {"product_id": 1, "store_id": 7, "order_no": "BETWEEN", "quantity": 45,
                                    "sold_at": self.now.isoformat()})
        self.now = datetime(2026, 10, 2, 16)
        reversal_path = f"/inventory/stock-adjustments/{document['id']}"
        preview = await self.post_ok(f"{reversal_path}/reverse-preview")
        await self.post_ok(f"{reversal_path}/reverse", {"reason": "复核冲销", "preview_version": preview["preview_version"]})
        late_sale = {"product_id": 1, "store_id": 7, "order_no": "LATE", "quantity": 20,
                     "sold_at": "2026-09-30T15:00:00"}
        rejected = await self.client.post("/sales", json=late_sale)
        self.assertEqual(rejected.status_code, 409, rejected.text)
        self.assertEqual(rejected.json()["detail"]["code"], "inventory_adjustment_history_stock")
        self.assertEqual(self.session.get(InventoryBatch, 1).remaining_quantity, 25)
        self.assertEqual(self.session.scalar(select(func.count()).select_from(Sale)), 3)

        rows = [{"SKU": "SKU-1+SKU-2", "order": "BUNDLE-LATE", "quantity": 6},
                {"SKU": "SKU-1", "order": "SAFE-LATE", "quantity": 3},
                {"SKU": "SKU-1", "order": "OVER-REMAINING", "quantity": 3}]
        for row in rows:
            row.update(ordered_on="2026-09-30", settled_on="2026-10-02")
        files = {"file": ("backdated.csv", source_file(rows, ("SKU",)), "text/csv")}
        preview = await self.client.post("/sales/import-preview", data={"store_id": "7"}, files=files)
        self.assertEqual(preview.status_code, 200, preview.text)
        plan = preview.json()
        self.assertEqual([row["status"] for row in plan["rows"]], ["pending", "deduct", "pending"])
        self.assertIn("冲销前", plan["rows"][0]["reason"])
        self.assertEqual([part["deduct_quantity"] for part in plan["rows"][0]["components"]], [0, 0])
        self.assertIn("冲销前", plan["rows"][2]["reason"])
        imported = await self.client.post("/sales/import", data={"store_id": "7", "preview_token": plan["preview_token"]}, files=files)
        self.assertEqual(imported.status_code, 200, imported.text)
        self.assertEqual((imported.json()["sales_created"], imported.json()["pending_confirmation"]), (1, 2))
        entry_id = self.session.scalar(select(SettlementEntry.id).where(SettlementEntry.order_id == "OVER-REMAINING"))
        pending = await self.post_ok("/sales/pending-confirmations/preview", {"entry_ids": [entry_id]})
        self.assertIn("冲销前", pending["rows"][0]["reason"])
        retried = await self.post_ok("/sales/pending-confirmations/retry", {"entry_ids": [entry_id],
                                      "preview_token": pending["preview_token"]})
        self.assertEqual((retried["confirmed_rows"], retried["pending_rows"]), (0, 1))
        await self.post_ok("/sales", {**late_sale, "quantity": 2})
        self.assertEqual(self.session.get(InventoryBatch, 1).remaining_quantity, 20)
        self.assertEqual(self.session.get(InventoryBatch, 3).remaining_quantity, 10)
        self.assertEqual((await self.assessment(date(2026, 10, 1)))["system_quantity"], 0)
        self.assertEqual((await self.assessment(self.now.date()))["system_quantity"], 20)
        self.assertIsNotNone((await self.report_batch())["impairment_amount"])

    async def test_conflicting_confirmation_or_reversal_never_returns_another_requests_success(self):
        self.session.add(InventoryBatch(id=4, product_id=1, user_id=8, batch_no="OTHER", quantity=25,
            remaining_quantity=25, purchase_price=7, unit_cost=7, arrived_at=datetime(2026, 9, 20)))
        self.session.commit()
        count = await self.count(80)
        _, path, original = await self.prepare(count)
        _, _, different_plan = await self.prepare(count, {"loss_allocations": [{"batch_id": 4, "quantity": 15}]})
        document = await self.post_ok(path, original)
        self.assertEqual((await self.post_ok(path, {**original, "reason": f" {original['reason']} "}))["id"], document["id"])
        for payload in (different_plan, {**original, "reason": "别的原因"}):
            rejected = await self.client.post(path, json=payload)
            self.assertEqual(rejected.status_code, 409, rejected.text)
            self.assertEqual(rejected.json()["detail"]["adjustment_id"], document["id"])
        self.assertEqual(self.session.get(InventoryBatch, 4).remaining_quantity, 25)
        prefix = f"/inventory/stock-adjustments/{document['id']}"
        preview = await self.post_ok(f"{prefix}/reverse-preview")
        payload = {"reason": "仓库复核", "preview_version": preview["preview_version"]}
        reversal = await self.post_ok(f"{prefix}/reverse", payload)
        self.assertEqual((await self.post_ok(f"{prefix}/reverse", payload))["id"], reversal["id"])
        rejected = await self.client.post(f"{prefix}/reverse", json={**payload, "reason": "更换原因"})
        self.assertEqual(rejected.status_code, 409, rejected.text)
        self.assertEqual(rejected.json()["detail"]["adjustment_id"], reversal["id"])
        self.assertEqual(self.session.scalar(select(func.count()).select_from(InventoryAdjustment)), 2)

    async def test_late_sale_uses_the_saved_count_time_as_cutoff(self):
        self.app.include_router(sales_router)
        self.now = datetime(2026, 9, 30, 14)
        count = await self.count(65)
        self.assertEqual(count["counted_at"], "2026-09-30T14:00:00")
        self.now = datetime(2026, 9, 30, 16)
        _, path, request = await self.prepare(count)
        document = await self.post_ok(path, request)
        self.assertEqual(document["occurred_at"], "2026-09-30T16:00:00")
        payload = {"product_id": 1, "store_id": 7, "order_no": "AFTER-PHYSICAL-COUNT", "quantity": 1}
        blocked = await self.client.post("/sales", json={**payload, "sold_at": "2026-09-30T13:59:59"})
        self.assertEqual(blocked.status_code, 409, blocked.text)
        self.assertEqual(blocked.json()["detail"]["code"], "inventory_adjustment_backdated")
        await self.post_ok("/sales", {**payload, "sold_at": "2026-09-30T15:00:00"})
        self.assertEqual((await self.assessment())["system_quantity"], 64)

    async def test_sales_in_same_second_replay_on_their_original_side_of_adjustment(self):
        self.session.get(Product, 1).safe_stock_quantity = 60
        self.session.commit()
        db = workspace.InventoryReadSession(self.session)
        await fifo_sell(db, 1, "SAME-SECOND-BEFORE", 1, Decimal(20), sold_at=self.now, user_id=7, store_id=7)
        _, path, request = await self.prepare(await self.count(59))
        document = await self.post_ok(path, request)
        posted = Decimal(document["lines"][0]["provision_transfer"])
        self.assertEqual(posted, Decimal("26.10"))
        line = self.session.scalar(select(InventoryAdjustmentLine).where(InventoryAdjustmentLine.adjustment_id == document["id"]))
        self.assertEqual(line.sale_detail_watermark, 3)
        before = await self.report_batch()
        await fifo_sell(db, 1, "SAME-SECOND-AFTER", 1, Decimal(20), sold_at=self.now, user_id=7, store_id=7)
        after = await self.report_batch()
        self.assertEqual(after["monthly_count_provision_transfer"], posted)
        self.assertEqual(after["monthly_writeoff_amount"], before["monthly_writeoff_amount"])
        self.assertEqual(after["quantity"], 58)

    async def test_offsetting_batch_corrections_invalidate_old_count_even_when_sku_total_matches(self):
        self.session.add(InventoryBatch(id=4, product_id=2, user_id=8, batch_no="OTHER", quantity=25,
            remaining_quantity=25, purchase_price=7, unit_cost=7, arrived_at=datetime(2026, 9, 20)))
        self.session.commit()
        before = await self.assessment(product_id=2)
        count = await self.count(25, product_id=2)
        _, path, request = await self.prepare(count)
        for batch_id, delta in ((3, 5), (4, -5)):
            batch = self.session.get(InventoryBatch, batch_id)
            self.session.add(BatchChangeLog(batch_id=batch_id, batch_no=batch.batch_no, actor_id=7,
                actor_username="U7", actor_role="admin", before_values={"quantity": batch.quantity},
                after_values={"quantity": batch.quantity + delta}, created_at=datetime(2026, 9, 30, 8)))
            batch.quantity += delta
            batch.remaining_quantity += delta
        self.session.commit()
        after = await self.assessment(product_id=2)
        self.assertEqual((before["system_quantity"], after["system_quantity"]), (35, 35))
        self.assertEqual(before["ledger_version"], after["ledger_version"])
        self.assertNotEqual(before["batch_basis_version"], after["batch_basis_version"])
        self.assertTrue(after["count_basis_changed"])
        stale = await self.client.post("/inventory/stock-counts", json={"product_id": 2, "count_date": str(self.today),
            "actual_quantity": 25, "ledger_version": before["ledger_version"], "batch_basis_version": before["batch_basis_version"],
            "previous_id": count["id"], "request_key": "stale-batch-basis-test"})
        self.assertEqual(stale.status_code, 409, stale.text)
        for url, payload in ((f"/inventory/stock-counts/{count['id']}/adjustment-preview", {}), (path, request)):
            rejected = await self.client.post(url, json=payload)
            self.assertEqual(rejected.status_code, 409, rejected.text)
            self.assertEqual(rejected.json()["detail"]["code"], "inventory_adjustment_count_changed")
        self.assertEqual(self.session.scalar(select(func.count()).select_from(InventoryAdjustment)), 0)
        self.session.get(InventoryStockCount, count["id"]).batch_basis_version = None  # 旧版本不存在逐批凭据
        self.session.commit()
        self.assertTrue((await self.assessment(product_id=2))["count_basis_changed"])
        refreshed = await self.count(25, product_id=2, key="fresh-batch-basis-test")
        _, path, request = await self.prepare(refreshed)
        self.assertEqual((await self.post_ok(path, request))["after_quantity"], 25)
