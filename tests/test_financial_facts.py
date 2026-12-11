"""隔离SQLite验证财务事实查询和跨入口勾稽，不运行应用生命周期。"""

import asyncio
import unittest
from datetime import date, datetime
from decimal import Decimal
from io import BytesIO
from threading import Barrier, get_ident
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from openpyxl import Workbook, load_workbook
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from auth import RequireAnyRole
from database import Base, get_db
from models import (InventoryBatch, Product, Sale, SaleCostDetail, SalesImportBatch,
                    SettlementEntry, SettlementEntryAllocation, Store, StoreProfitLossReport, User)
from routers import reports as reports_api
from routers.reports import (_build_product_line_profit_sheet, _build_store_profit_loss_summary_sheet,
                             _build_store_profit_loss_sheet,
                             _build_store_profit_loss_values, _product_line_profit_data,
                             _store_profit_loss_auto_values, _store_profit_loss_response, STORE_PROFIT_LOSS_AUTO_KEYS,
                             STORE_PROFIT_LOSS_MANUAL_KEYS)
from routers.sales import list_sales, monthly_sales_summary
from services.financial_facts import (derive_manual_periods, manual_period_values,
                                     unlinked_settlement_events, valid_rate, count_unlinked_settlement_events,
                                     SETTLEMENT_ONLY_KEY)


class AsyncFacade:
    def __init__(self, session):
        self.session = session
        self.info = session.info

    async def execute(self, statement):
        return self.session.execute(statement)

    async def scalar(self, statement):
        return self.session.scalar(statement)

    async def get(self, model, key):
        return self.session.get(model, key)


class FinancialFactsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from tests.report_rate_fixtures import fixed_report_rates
        self.unavailable_monthly_rates = False
        async def rates(requirements):
            if self.unavailable_monthly_rates:
                from services.exchange_rates import ExchangeRateError
                raise ExchangeRateError("offline monthly rate unavailable")
            return await fixed_report_rates(requirements)
        rate_patch = patch("services.report_exchange_rates.get_cny_rates", new=rates)
        rate_patch.start()
        self.addCleanup(rate_patch.stop)
        self.engine = create_engine("sqlite://")
        event.listen(self.engine, "connect", lambda connection, _: connection.execute("PRAGMA foreign_keys=ON"))
        Base.metadata.create_all(self.engine)
        self.session = Session(self.engine, expire_on_commit=False)
        self.db = AsyncFacade(self.session)
        self.session.add_all([
            Store(id=i, platform="test", platform_store_id=str(i), name=f"S{i}",
                  country_or_region="CN", settlement_currency="CNY") for i in (7, 8)
        ])
        self.session.flush()
        self.session.add_all([
            User(id=1, username="test", password_hash="test-only", role="operator", store_id=7),
            Product(id=10, sku="P10", name="测试商品"),
        ])
        self.session.flush()
        self.session.add(InventoryBatch(id=1, product_id=10, batch_no="TEST", quantity=10,
                                       remaining_quantity=6, unit_cost=10, purchase_price=10,
                                       user_id=1, arrived_at=datetime(2026, 9, 1)))
        self.session.add(SalesImportBatch(id=1, user_id=1, store_id=7, file_name="test.xlsx", file_type="order_detail"))
        self.session.flush()
        self.session.add(Sale(id=1, product_id=10, user_id=1, store_id=7, order_no="SALE",
                              order_claim="SALE", quantity=4, selling_price=25, total_cost=40,
                              platform_fee=10, profit=50, sold_at=datetime(2026, 9, 10)))
        self.session.flush()
        self.session.add(SaleCostDetail(sale_id=1, batch_id=1, quantity=4, unit_cost=10))
        self.entry(1, net=100, total=90, quantity=4)
        self.session.flush()
        self.session.add(SettlementEntryAllocation(settlement_entry_id=1, product_id=10,
                                                   sale_id=1, component_name="P10", quantity=4))
        self.entry(2, net=-20, total=-18, quantity=-1, occurred=datetime(2026, 9, 20))
        self.entry(3, net=0, total=5, quantity=0, kind="物流赔付", product=None)
        self.entry(4, net=500, total=400, quantity=2, pending=True)  # 未出库的普通订单不作为调整入账
        self.entry(5, net=-900, total=-800, quantity=-1, store=8)
        self.session.commit()

    def tearDown(self):
        self.session.close()
        self.engine.dispose()

    def entry(self, key, *, net, total, quantity, kind="订单", store=7, product=10,
              occurred=datetime(2026, 9, 12), pending=False, currency="CNY", rate=1, ordered=None):
        row = SettlementEntry(id=key, source_key=f"test-{key}", source_row_number=key,
                              order_id=f"ORDER-{key}", platform_sku_id="P10" if product else "-",
                              product_id=product, store_id=store, import_batch_id=1,
                              net_product_sales=Decimal(net), settlement_total=Decimal(total),
                              quantity=quantity, transaction_type=kind, currency=currency,
                              exchange_rate_to_cny=rate, settlement_date=occurred,
                              order_created_at=ordered or occurred,
                              mapping_status="pending_confirmation" if pending else "confirmed", raw_data={})
        self.session.add(row)
        return row

    def zero_provisions(self):
        return {key: {p: Decimal(0) for p in ("current", "previous", "ytd")}
                for key in ("inventory_impairment", "inventory_writeoff")}

    async def auto_values(self):
        with patch("routers.reports._store_provision_financial_values", new=AsyncMock(return_value=self.zero_provisions())), \
             patch("routers.reports.office_space_totals_by_application_date", new=AsyncMock(return_value={})), \
             patch("routers.reports.shared_admin_expenses_by_store_and_month", new=AsyncMock(return_value=({}, {}))):
            return await _store_profit_loss_auto_values(self.db, 7, date(2026, 9, 1))

    async def test_shared_admin_manual_months_mix_with_oa_in_response_and_export(self):
        month, prior = date(2026, 9, 1), date(2026, 8, 1)
        current = StoreProfitLossReport(store_id=7, report_month=month, manual_values={})
        self.session.add_all([
            StoreProfitLossReport(store_id=7, report_month=prior,
                                  manual_values={"shared_admin": {"current": "861"}}),
            StoreProfitLossReport(store_id=8, report_month=month,
                                  manual_values={"shared_admin": {"current": "9999"}}),
            current,
        ])
        self.session.commit()
        oa = {"office": {month: Decimal(600)}, "salaries": {},
              "shared_admin_by_store": {"S7": {prior: Decimal(200), month: Decimal("1217.33")}},
              "shared_admin_unresolved": {}}
        store = self.session.get(Store, 7)
        with patch.dict("os.environ", {"FIFO_FINANCIAL_CONTROLS_ENABLED": "0"}), \
             patch("routers.reports._store_provision_financial_values", new=AsyncMock(return_value=self.zero_provisions())):
            for amount, expected in ((None, Decimal("1217.33")), ("0", Decimal(0)), ("950", Decimal(950))):
                with self.subTest(amount=amount):
                    current.manual_values = {"shared_admin": {"current": amount, "previous": "777", "ytd": "999"}}
                    self.session.commit()
                    response = await _store_profit_loss_response(
                        self.db, SimpleNamespace(role="admin"), store, month, current,
                        oa_values=oa, active_store_count=2,
                    )
                    rows = {row.key: row for row in response.rows}
                    shared = rows["shared_admin"]
                    self.assertEqual(shared.kind, "manual")
                    self.assertFalse(shared.is_auto)
                    self.assertEqual(shared.manual_value.current, None if amount is None else Decimal(amount))
                    self.assertEqual(shared.value.current, expected)
                    self.assertEqual(shared.value.previous, Decimal(861))
                    self.assertEqual(shared.value.ytd, Decimal(861) + expected)
                    self.assertEqual(rows["admin_expenses"].value.current, Decimal(300) + expected)
                    self.assertEqual(current.manual_values["shared_admin"]["ytd"], "999")
                    values = {key: row.value.model_dump() for key, row in rows.items()}
                    book = Workbook()
                    _build_store_profit_loss_sheet(book, store, month, values, {})
                    exported = next(row for row in book.worksheets[-1].iter_rows(values_only=True)
                                    if row[0] == "  平摊人事+财务管理费用")
                    self.assertEqual(exported[1:4], (float(expected), 861.0, float(Decimal(861) + expected)))

    async def test_company_oa_default_does_not_duplicate_store_overrides(self):
        month = date(2026, 9, 1)
        oa = {"office": {}, "salaries": {}, "shared_admin_unresolved": {},
              "shared_admin_by_store": {"公司汇总部门": {month: Decimal(861)}}}
        self.session.add_all([
            StoreProfitLossReport(store_id=store_id, report_month=month,
                                  manual_values={"shared_admin": {"current": "861"}})
            for store_id in (7, 8)
        ])
        self.session.commit()
        store_values = []
        with patch.dict("os.environ", {"FIFO_FINANCIAL_CONTROLS_ENABLED": "0"}), \
             patch("routers.reports._store_provision_financial_values", new=AsyncMock(return_value=self.zero_provisions())):
            for store_id in (7, 8):
                store = self.session.get(Store, store_id)
                auto = await _store_profit_loss_auto_values(
                    self.db, store_id, month, store.name, oa_values=oa, active_store_count=2,
                )
                self.assertEqual(auto["shared_admin"]["current"], Decimal(0))
                manual = await manual_period_values(self.db, store_id, month, STORE_PROFIT_LOSS_MANUAL_KEYS,
                                                   auto["_monthly_defaults"], force_monthly=True)
                values = _build_store_profit_loss_values(auto, manual)
                self.assertEqual(values["shared_admin"]["current"], Decimal(861))
                store_values.append((store, values))
        book = Workbook()
        _build_store_profit_loss_summary_sheet(book, store_values, month)
        exported = next(row for row in book.worksheets[-1].iter_rows(values_only=True)
                        if row[0] == "  平摊人事+财务管理费用")
        self.assertEqual(exported[1:4], (861.0, 861.0, 1722.0))

    async def test_unlinked_events_exclude_linked_sale_pending_orders_and_other_stores(self):
        events = await unlinked_settlement_events(self.db, {7}, date(2026, 9, 1), date(2026, 10, 1))
        self.assertEqual([e.entry_id for e in events], [3, 2])
        self.assertEqual(sum(e.revenue for e in events), Decimal(-15))
        self.assertEqual(sum(e.expense for e in events), Decimal(-2))
        self.assertEqual(await unlinked_settlement_events(self.db, {7}, date(2026, 8, 1), date(2026, 9, 1)), [])
        product_events = await unlinked_settlement_events(self.db, {7}, None, None, product_id=10)
        self.assertEqual([e.entry_id for e in product_events], [2])

    async def test_sales_summary_and_profit_loss_reconcile_refunds_compensation_once(self):
        summary = await monthly_sales_summary(None, None, "2026-09", self.db,
                                             SimpleNamespace(role="operator", store_id=7))
        row = summary[0]
        self.assertEqual(row.sales_count, 1)
        self.assertEqual(row.sold_quantity, 4)
        self.assertEqual(row.settlement_event_count, 2)
        self.assertEqual(row.sales_revenue_cny, Decimal(85))
        self.assertEqual(row.platform_fee_cny, Decimal(8))
        self.assertEqual(row.gross_profit_cny, Decimal(37))
        values = _build_store_profit_loss_values(await self.auto_values(), {})
        # 三个订单号：已出库、退款和待确认订单均参与；赔付不参与。
        self.assertEqual(values["net_profit"]["current"], row.gross_profit_cny - Decimal(12))
        self.assertEqual(values["product_sales_revenue"]["current"], Decimal(80))
        self.assertEqual(values["compensation_revenue"]["current"], Decimal(5))
        self.assertEqual(values["operating_revenue"]["current"], row.sales_revenue_cny)
        # 报表查询没有恢复退款库存、删除订单或重写保存成本。
        self.assertEqual(self.session.get(InventoryBatch, 1).remaining_quantity, 6)
        self.assertEqual(self.session.get(Sale, 1).total_cost, Decimal(40))

    async def test_compensation_classification_preserves_manual_income_linked_history_and_periods(self):
        self.entry(6, net=0, total=7, quantity=0, kind="平台赔付")
        direct = self.entry(7, net=0, total=3, quantity=0, kind="物料赔付")
        direct.sale_id = 1
        self.entry(8, net=0, total=-2, quantity=0, kind="物流赔付", occurred=datetime(2026, 8, 31))
        self.session.flush()
        self.session.add(SettlementEntryAllocation(settlement_entry_id=6, product_id=10,
                                                   sale_id=1, component_name="P10", quantity=0))
        self.session.commit()
        auto = await self.auto_values()
        values = _build_store_profit_loss_values(auto, {"other_revenue": {"current": "40", "ytd": "40"}})
        self.assertEqual(values["product_sales_revenue"]["current"], Decimal(80))
        self.assertEqual(values["compensation_revenue"], {
            "current": Decimal(15), "previous": Decimal(-2), "ytd": Decimal(13),
        })
        self.assertEqual(values["other_revenue"]["current"], Decimal(40))
        self.assertEqual(values["operating_revenue"]["current"], Decimal(135))
        self.assertEqual(values["operating_revenue"]["ytd"], Decimal(133))
        wb = Workbook()
        _build_store_profit_loss_sheet(wb, self.session.get(Store, 7), date(2026, 9, 1), values, {})
        cells = {row[0].value.strip(): row[1].value for row in wb.worksheets[-1] if isinstance(row[0].value, str)}
        self.assertEqual(cells["商品销售收入"], 80)
        self.assertEqual(cells["其他收入（赔付）"], 15)
        self.assertEqual(cells["其他收入（手工）"], 40)
        self.assertEqual(self.session.get(InventoryBatch, 1).remaining_quantity, 6)

    async def test_missing_compensation_rate_masks_other_income_without_masking_known_merchandise(self):
        self.unavailable_monthly_rates = True
        self.entry(6, net=0, total=7, quantity=0, kind="平台赔付", currency="USD", rate=None)
        self.session.commit()
        values = _build_store_profit_loss_values(await self.auto_values(), {})
        self.assertEqual(values["product_sales_revenue"]["current"], Decimal(80))
        self.assertIsNone(values["compensation_revenue"]["current"])
        self.assertIsNone(values["operating_revenue"]["current"])
        self.assertIsNone(values["net_profit"]["current"])

    async def test_positive_quantity_shipping_and_full_refund_markers_reconcile_without_fifo(self):
        self.session.get(SettlementEntry,1).raw_data={SETTLEMENT_ONLY_KEY:'shipping_adjustment'}
        fee=self.entry(6,net=0,total=20,quantity=1)
        fee.raw_data={SETTLEMENT_ONLY_KEY:'shipping_adjustment'}
        refund=self.entry(7,net=0,total=0,quantity=1)
        refund.raw_data={SETTLEMENT_ONLY_KEY:'goods_refund'}
        self.session.commit()
        events=await unlinked_settlement_events(self.db,{7},date(2026,9,1),date(2026,10,1))
        self.assertEqual({row.entry_id for row in events},{2,3,6,7})
        self.assertEqual(await count_unlinked_settlement_events(self.db,{7},date(2026,9,1),date(2026,10,1)),4)
        summary=(await monthly_sales_summary(None,None,'2026-09',self.db,
            SimpleNamespace(role='operator',store_id=7)))[0]
        self.assertEqual((summary.sales_count,summary.sold_quantity,summary.settlement_event_count),(1,4,4))
        self.assertEqual((summary.sales_revenue_cny,summary.platform_fee_cny,summary.gross_profit_cny),
                         (Decimal(85),Decimal(-12),Decimal(57)))
        auto = await self.auto_values()
        self.assertEqual(auto['_fulfillment_counts']['current'], 5)
        self.assertEqual(auto['fulfillment_cost']['current'], Decimal(20))
        values=_build_store_profit_loss_values(auto,{})
        self.assertEqual(values['net_profit']['current'],summary.gross_profit_cny - Decimal(20))
        self.assertEqual(self.session.get(InventoryBatch,1).remaining_quantity,6)
        self.assertEqual(self.session.get(Sale,1).total_cost,40)

    async def test_paged_and_unpaged_list_include_same_events_and_keep_cost_details(self):
        user = SimpleNamespace(role="operator", store_id=7)
        full = await list_sales(None, None, "2026-09", None, 1, self.db, user)
        pages = [await list_sales(None, None, "2026-09", p, 1, self.db, user) for p in (1, 2, 3)]
        self.assertEqual([p.items[0].id for p in pages], [x.id for x in full])
        self.assertTrue(all(p.total == 3 for p in pages))
        original = next(x for x in full if x.id == 1)
        self.assertEqual(original.cost_details[0].batch_no, "TEST")
        self.assertEqual(sum(x.profit_cny for x in full), Decimal(37))

    async def test_financial_downloads_keep_report_values_and_stream_without_evidence_sheets(self):
        user = SimpleNamespace(id=1, role='admin', store_id=7)
        app = FastAPI()
        app.include_router(reports_api.router)
        app.dependency_overrides[get_db] = lambda: self.db
        app.dependency_overrides[RequireAnyRole] = lambda: user
        chunks = {}

        async def capture_stream(scope, receive, send):
            sizes = []

            async def capture(message):
                if message['type'] == 'http.response.body' and message.get('body'):
                    sizes.append(len(message['body']))
                await send(message)

            await app(scope, receive, capture)
            if scope['path'].endswith('/financial-attachments/export'):
                chunks[scope['query_string']] = sizes

        request_thread = get_ident()
        together = Barrier(2, timeout=10)
        serialize = reports_api._workbook_bytes_with_formula_cache

        def serialize_concurrently(workbook, cache):
            self.assertNotEqual(get_ident(), request_thread)
            together.wait()
            return serialize(workbook, cache)

        oa = {'office': {}, 'salaries': {}, 'shared_admin_by_store': {}, 'shared_admin_unresolved': {}}
        month = {'report_month': '2026-09-01'}
        timing = {**month, 'report_date': '2026-09-30'}
        async with AsyncClient(transport=ASGITransport(app=capture_stream), base_url='http://fixture') as client:
            with patch.object(reports_api, '_prepare_profit_loss_oa_values', new=AsyncMock(return_value=(2, oa))):
                with patch.object(reports_api, '_workbook_bytes_with_formula_cache', side_effect=serialize_concurrently), \
                     patch.object(reports_api.ElementTree, 'register_namespace') as register:
                    first, second = await asyncio.gather(*(client.get('/reports/financial-attachments/export',
                        params={**timing, 'store_id': store_id}) for store_id in (7, 8)))
                    register.assert_not_called()
                month_report = await client.get('/reports/store-profit-loss', params={**month, 'store_id': 7})
                summary = await client.get('/reports/store-profit-loss-summary', params=month)
                items = await client.get('/reports/product-line-profit', params=timing)
                inventory = await client.get('/reports/inventory-impairment', params={'report_date': timing['report_date']})
                user.role = 'viewer'
                self.assertEqual((await client.get('/reports/store-profit-loss-summary', params=month)).status_code, 403)
        for response in (first, second, month_report, summary, items, inventory):
            self.assertEqual(response.status_code, 200)
        for response, revenue in ((first, 80), (second, -900)):
            size = int(response.headers['content-length'])
            self.assertEqual(size, len(response.content))
            self.assertEqual(chunks[response.request.url.query], [min(65536, size - start) for start in range(0, size, 65536)])
            book = load_workbook(BytesIO(response.content), data_only=True)
            self.assertEqual(book.sheetnames, [reports_api.INVENTORY_IMPAIRMENT_SHEET,
                reports_api.FINANCIAL_ATTACHMENT_SHEET, reports_api.STORE_PROFIT_LOSS_SUMMARY_SHEET,
                reports_api.PRODUCT_LINE_PROFIT_SHEET, reports_api.INVENTORY_IMPAIRMENT_SUMMARY_SHEET])
            self.assertEqual(book[reports_api.FINANCIAL_ATTACHMENT_SHEET]['B3'].value, revenue)
            self.assertEqual(book[reports_api.INVENTORY_IMPAIRMENT_SHEET]['H2'].value, 100)
            book.close()
        book = load_workbook(BytesIO(first.content), data_only=True)
        self.addCleanup(book.close)
        value = lambda amount: float(amount) if amount is not None else None
        individual, cross_store = month_report.json(), summary.json()
        self.assertNotIn('evidence', individual)
        self.assertEqual([store['id'] for store in cross_store['stores']], [7, 8])
        individual_rows = [row for row in individual['rows'] if row['key'] != 'inventory_writeoff']
        for number, row in enumerate(individual_rows, 2):
            sheet = book[reports_api.FINANCIAL_ATTACHMENT_SHEET]
            self.assertEqual(sheet[number][0].value, row['label'])
            for cell, period in zip(sheet[number][1:4], ('current', 'previous', 'ytd')):
                self.assertAlmostEqual(cell.value, value(row['value'][period]), places=10)
        summary_rows = [row for row in cross_store['rows'] if row['key'] != 'inventory_writeoff']
        for number, row in enumerate(summary_rows, 2):
            sheet = book[reports_api.STORE_PROFIT_LOSS_SUMMARY_SHEET]
            self.assertEqual(sheet[number][0].value, row['label'])
            for cell, amount in zip(sheet[number][1:], [*row['values'], row['total'], row['ratio']]):
                self.assertAlmostEqual(cell.value, value(amount), places=10)
        self.assertEqual(book[reports_api.INVENTORY_IMPAIRMENT_SHEET]['P2'].value, value(inventory.json()[0]['book_value']))
        self.assertEqual(book[reports_api.PRODUCT_LINE_PROFIT_SHEET]['C2'].value, value(items.json()[0]['current_revenue']))
        self.assertEqual(self.session.get(InventoryBatch, 1).remaining_quantity, 6)

    async def test_compensation_income_uses_signed_settlement_and_saved_fx_without_stock_changes(self):
        self.entry(6,net=999,total='117.50',quantity=0,kind='物流赔付',product=None,currency='MXN',rate='0.4')
        self.entry(7,net=0,total=-2,quantity=0,kind='物料赔付',product=None,currency='MXN',rate='0.4')
        self.entry(8,net=0,total=100,quantity=0,kind='平台赔付',product=None,store=8)
        self.session.commit()
        events=await unlinked_settlement_events(self.db,{7},date(2026,9,1),date(2026,10,1))
        amounts={row.entry_id:(row.revenue,row.expense) for row in events}
        self.assertEqual(amounts[6],(Decimal('47.000'),Decimal(0)))
        self.assertEqual(amounts[7],(Decimal('-.8'),Decimal(0)))
        self.assertNotIn(8,amounts)
        user=SimpleNamespace(role='operator',store_id=7)
        summary=(await monthly_sales_summary(None,None,'2026-09',self.db,user))[0]
        self.assertEqual(summary.sales_revenue_cny,Decimal('142.75'))
        self.assertEqual(summary.platform_fee_cny,Decimal(8))
        self.assertEqual(summary.gross_profit_cny,Decimal('94.75'))
        values=_build_store_profit_loss_values(await self.auto_values(),{})
        self.assertEqual(values['net_profit']['current'], Decimal('82.75'))
        self.assertEqual(self.session.get(InventoryBatch,1).remaining_quantity,6)
        self.assertEqual(self.session.get(Sale,1).total_cost,Decimal(40))
        self.entry(9,net=0,total=1,quantity=0,kind='物流赔付',product=None,currency='USD',rate=None)
        self.session.commit()
        missing=next(row for row in await unlinked_settlement_events(self.db,{7},None,None) if row.entry_id==9)
        self.assertIsNone(missing.revenue)
        self.assertIsNone(missing.expense)

    async def test_missing_fx_masks_income_cost_profit_and_cross_store_excel_totals(self):
        self.unavailable_monthly_rates = True
        self.entry(6, net=-5, total=-4, quantity=-1, currency="USD", rate=None)
        self.session.commit()
        values = _build_store_profit_loss_values(await self.auto_values(), {})
        for key in ("product_sales_revenue", "other_direct_cost", "operating_revenue",
                    "operating_cost", "gross_profit", "net_profit"):
            self.assertIsNone(values[key]["current"], key)
        self.assertEqual(values["product_purchase_cost"]["current"], Decimal(40))
        self.assertTrue(any("汇率" in text for text in values["_warnings"]))
        summary = await monthly_sales_summary(None, None, "2026-09", self.db,
                                             SimpleNamespace(role="operator", store_id=7))
        self.assertIsNone(summary[0].gross_profit_cny)
        self.assertEqual(summary[0].fx_missing_count, 1)
        wb = Workbook()
        _build_store_profit_loss_summary_sheet(wb, [(self.session.get(Store, 7), values)], date(2026, 9, 1))
        sheet = wb.worksheets[-1]
        profit = next(row for row in sheet.iter_rows() if row[0].value == "三、净利润")
        self.assertIsNone(profit[1].value)
        self.assertIsNone(profit[2].value)

    async def test_product_line_and_excel_keep_unknown_revenue_blank(self):
        self.unavailable_monthly_rates = True
        self.entry(6, net=-5, total=-4, quantity=-1, currency="USD", rate=None)
        self.session.commit()
        with patch("routers.reports._sale_provision_adjustments", new=AsyncMock(return_value={1: (Decimal(0), "")})):
            rows = await _product_line_profit_data(self.db, {7}, date(2026, 9, 1), date(2026, 9, 30))
        self.assertTrue(any(row["current"]["revenue"] is None for row in rows))
        wb = Workbook()
        _build_product_line_profit_sheet(wb, rows, date(2026, 9, 1))
        total = next(row for row in wb.worksheets[-1].iter_rows() if row[0].value == "合计")
        self.assertIsNone(total[2].value)
        self.assertIsNone(total[4].value)

    async def test_product_line_adjustments_match_store_profit_without_inventory_returns(self):
        with patch("routers.reports._sale_provision_adjustments", new=AsyncMock(return_value={1: (Decimal(0), "")})):
            rows = await _product_line_profit_data(self.db, {7}, date(2026, 9, 1), date(2026, 9, 30))
        self.assertEqual(sum(r["current"]["revenue"] for r in rows), Decimal(85))
        self.assertEqual(sum(r["current"]["cost"] for r in rows), Decimal(60))

    async def test_actual_month_rows_derive_previous_and_ytd_without_overwriting_legacy(self):
        self.session.add_all([
            StoreProfitLossReport(store_id=7, report_month=date(2026, 1, 1), manual_values={"advertising": {"current": "10"}}),
            StoreProfitLossReport(store_id=7, report_month=date(2026, 8, 1), manual_values={"advertising": {"current": "20"}}),
            StoreProfitLossReport(store_id=7, report_month=date(2026, 9, 1),
                                  manual_values={"advertising": {"current": "100", "ytd": "999"}},
                                  report_metadata={"manual_period_mode": "monthly"}),
        ])
        self.session.commit()
        values = await manual_period_values(self.db, 7, date(2026, 9, 1), STORE_PROFIT_LOSS_MANUAL_KEYS)
        self.assertEqual(values["advertising"]["previous"], "20")
        self.assertEqual(values["advertising"]["ytd"], Decimal(130))
        raw = self.session.query(StoreProfitLossReport).filter_by(store_id=7, report_month=date(2026, 9, 1)).one()
        self.assertEqual(raw.manual_values["advertising"]["ytd"], "999")
        with patch("routers.reports._store_profit_loss_auto_values", new=AsyncMock(return_value=await self.auto_values())):
            response = await _store_profit_loss_response(
                self.db, SimpleNamespace(role="admin"), self.session.get(Store, 7), date(2026, 9, 1), raw,
            )
        advertising = next(row for row in response.rows if row.key == "advertising")
        self.assertEqual(advertising.value.current, Decimal(100))
        self.assertEqual(advertising.value.ytd, Decimal(130))
        self.assertEqual(advertising.manual_value.ytd, Decimal(999))


class ManualPeriodTests(unittest.TestCase):
    def row(self, month, values, monthly=True):
        return SimpleNamespace(report_month=month, manual_values=values,
                               report_metadata={"manual_period_mode": "monthly" if monthly else "legacy"})

    def test_current_expense_reduces_both_current_and_ytd_profit(self):
        month = date(2026, 9, 1)
        manual = derive_manual_periods([self.row(month, {"advertising": {"current": "100"}})], month, {"advertising"})
        auto = {k: {p: Decimal(0) for p in ("current", "previous", "ytd")} for k in STORE_PROFIT_LOSS_AUTO_KEYS}
        auto["product_sales_revenue"] = {"current": Decimal(1000), "previous": Decimal(0), "ytd": Decimal(3000)}
        values = _build_store_profit_loss_values(auto, manual)
        self.assertEqual(values["net_profit"]["current"], Decimal(900))
        self.assertEqual(values["net_profit"]["ytd"], Decimal(2900))

    def test_january_comparison_is_december_but_ytd_does_not_include_prior_year(self):
        month = date(2026, 1, 1)
        rows = [self.row(date(2025, 12, 1), {"salary": {"current": "500"}}),
                self.row(month, {"salary": {"current": "100"}})]
        result = derive_manual_periods(rows, month, {"salary"})
        self.assertEqual(result["salary"], {"current": "100", "previous": "500", "ytd": Decimal(100)})

    def test_oa_months_use_saved_override_only_for_that_month(self):
        month = date(2026, 9, 1)
        rows = [self.row(month, {"salary": {"current": "120"}})]
        result = derive_manual_periods(rows, month, {"salary"},
                                      {"salary": {"2026-01-01": Decimal(80), "2026-09-01": Decimal(100)}})
        self.assertEqual(result["salary"]["ytd"], Decimal(200))

    def test_legacy_all_mode_keeps_explicit_comparison_overrides_and_zero_is_valid(self):
        month = date(2026, 9, 1)
        rows = [self.row(month, {"advertising": {"current": "0", "previous": "20", "ytd": "999"}}, False)]
        self.assertEqual(derive_manual_periods(rows, month, {"advertising"})["advertising"]["ytd"], "999")
        rows[0].report_metadata["manual_period_mode"] = "monthly"
        self.assertEqual(derive_manual_periods(rows, month, {"advertising"})["advertising"]["ytd"], Decimal(0))

    def test_invalid_foreign_rates_are_unknown(self):
        for value in (None, 0, -1, Decimal("NaN")):
            self.assertIsNone(valid_rate("USD", value))
        self.assertEqual(valid_rate("CNY", None), Decimal(1))


if __name__ == "__main__":
    unittest.main()
