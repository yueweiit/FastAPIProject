"""批量归属的真实路由测试，使用隔离 SQLite，不连接业务库。"""

from datetime import date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import func, select

from models import (BatchChangeLog, BatchImpairmentBulkReceipt, BatchImpairmentRule, BatchImpairmentStore,
                    InventoryBatch, Store, User)
from services import batch_impairment_edits
from services.batch_store_allocations import replace_stores
from services.fifo import fifo_sell
from tests import test_inventory_workspace as workspace


class BatchImpairmentBulkTests(unittest.IsolatedAsyncioTestCase):
    setUp = workspace.InventoryWorkspaceTests.setUp
    record_query = workspace.InventoryWorkspaceTests.record_query
    add_sale = workspace.InventoryWorkspaceTests.add_sale
    asyncTearDown = workspace.InventoryWorkspaceTests.asyncTearDown
    prefix = '/batches/impairment-stores'

    async def asyncSetUp(self):
        self.actor = SimpleNamespace(id=7, username='U7', role='operator', store_id=7)
        self.day = date(2026, 10, 3)
        for path in ('services.batch_impairment_edits.business_today', 'services.batch_impairment_history.business_today'):
            clock = patch(path, side_effect=lambda: self.day)
            clock.start()
            self.addCleanup(clock.stop)
        self.session.add(BatchImpairmentRule(batch_id=3, effective_date=date(2026, 8, 10), is_explicit=True))
        self.session.commit()

    async def preview(self, ids, stores=(), mode=None):
        response = await self.client.post(f'{self.prefix}/bulk-preview', json={
            'batch_ids':ids, 'impairment_store_ids':list(stores), 'impairment_change_mode':mode})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def request_data(self, preview, stores, request_key=None):
        return {'versions':preview['versions'], 'preview_token':preview['preview_token'],
                'impairment_store_ids':list(stores), 'impairment_change_mode':preview['impairment_change_mode'],
                'request_key':request_key or uuid4().hex}

    async def confirm(self, plan, stores, request_key=None):
        response = await self.client.post(f'{self.prefix}/bulk', json=self.request_data(plan, stores, request_key))
        self.assertEqual(response.status_code, 200, response.text)
        return {row['batch_id']: row for row in response.json()['items']}

    async def batch(self, batch_id):
        response = await self.client.get('/batches', params={'batch_id':batch_id})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()[0]

    def log_count(self):
        return self.session.scalar(select(func.count()).select_from(BatchChangeLog))

    def receipt_count(self):
        return self.session.scalar(select(func.count()).select_from(BatchImpairmentBulkReceipt))

    async def test_mixed_preview_uses_effective_owner_and_saves_only_uncontested_batch(self):
        initial = await self.preview([3, 1, 3])
        self.assertIsNone(initial['preview_token'])
        self.assertEqual(initial['impairment_change_mode'], 'from_change_date')
        self.assertEqual([r['original'] for r in initial['items']], [
            {'status':'legacy', 'store_names':['Store7']}, {'status':'unassigned', 'store_names':[]}])
        self.assertEqual((await self.preview([3]))['impairment_change_mode'], 'from_arrival')
        plan = await self.preview([1, 3], [8, 7, 8])
        self.assertEqual(plan['store_names'], ['Store7', 'Store8'])
        self.assertEqual([r['effective_date'] for r in plan['items']], ['2026-10-03', '2026-10-03'])
        self.assertEqual(self.log_count(), 0)

        before = await self.batch(1)
        competing = await self.client.put('/batches/1/impairment-stores', json={
            'edit_version':before['edit_version'], 'impairment_store_ids':[8], 'impairment_change_mode':'from_change_date'})
        self.assertEqual(competing.status_code, 200, competing.text)
        await fifo_sell(workspace.InventoryReadSession(self.session), 2, 'BULK-SALE', 1, Decimal(10),
                        sold_at=datetime(2026, 10, 3, 12), user_id=7, store_id=7)
        results = await self.confirm(plan, [7, 8])
        self.assertEqual(results[1]['code'], 'batch_impairment_changed')
        self.assertEqual(results[3]['status'], 'saved')
        first, third = await self.batch(1), await self.batch(3)
        self.assertEqual(first['impairment_store_ids'], [8])
        self.assertEqual(third['impairment_store_ids'], [7, 8])
        self.assertEqual(third['remaining_quantity'], 9)
        self.assertEqual([(r['effective_date'], r['store_ids']) for r in third['impairment_store_history']],
                         [('2026-08-10', []), ('2026-10-03', [7, 8])])
        audit = self.session.scalar(select(BatchChangeLog).where(BatchChangeLog.batch_id == 3))
        self.assertEqual((audit.before_values['remaining_quantity'], audit.after_values['remaining_quantity']), (9, 9))
        self.assertEqual(audit.actor_id, self.actor.id)
        self.assertEqual(self.log_count(), 2)
        self.assertEqual((await self.confirm(plan, [7, 8]))[3]['status'], 'conflict')
        self.assertEqual(self.log_count(), 2)
        retry = await self.preview([1], [7, 8], 'from_change_date')
        self.assertEqual((await self.confirm(retry, [7, 8]))[1]['status'], 'saved')
        self.assertEqual(self.log_count(), 3)

    async def test_from_arrival_rewrites_each_batches_history_even_when_current_store_matches(self):
        initial = await self.preview([1, 3], [8], 'from_change_date')
        self.assertEqual({r['status'] for r in (await self.confirm(initial, [8])).values()}, {'saved'})
        from_arrival = await self.preview([1, 3], [8], 'from_arrival')
        self.assertEqual([(r['status'], r['effective_date']) for r in from_arrival['items']],
                         [('ready', '2026-09-01'), ('ready', '2026-08-10')])
        self.assertEqual({r['status'] for r in (await self.confirm(from_arrival, [8])).values()}, {'saved'})
        for batch_id, arrived in ((1, '2026-09-01'), (3, '2026-08-10')):
            history = (await self.batch(batch_id))['impairment_store_history']
            self.assertEqual([(r['effective_date'], r['store_ids']) for r in history], [(arrived, [8])])
        again = await self.preview([1, 3], [8], 'from_arrival')
        self.assertEqual({r['status'] for r in (await self.confirm(again, [8])).values()}, {'unchanged'})
        self.assertEqual(self.log_count(), 4)

    async def test_previews_bind_actor_date_store_mode_and_versions(self):
        plan = await self.preview([1, 3], [8])
        valid = self.request_data(plan, [8])
        for payload in ({**valid, 'impairment_store_ids':[7]}, {**valid, 'impairment_change_mode':'from_arrival'},
                        {**valid, 'versions':{'3':plan['versions']['3']}}):
            response = await self.client.post(f'{self.prefix}/bulk', json=payload)
            self.assertEqual(response.status_code, 409, response.text)
        self.actor.id = 8
        self.assertEqual((await self.client.post(f'{self.prefix}/bulk', json=valid)).status_code, 409)
        self.actor.id = 7
        self.day += timedelta(days=1)
        self.assertEqual((await self.client.post(f'{self.prefix}/bulk', json=valid)).status_code, 409)
        self.day -= timedelta(days=1)
        self.actor.role = 'viewer'
        self.assertEqual((await self.client.post(f'{self.prefix}/bulk-preview', json={'batch_ids':[1]})).status_code, 403)
        self.assertEqual((await self.client.post(f'{self.prefix}/bulk', json=valid)).status_code, 403)
        self.actor.role = 'admin'
        self.session.get(Store, 8).is_active = False
        self.session.commit()
        rejected = await self.client.post(f'{self.prefix}/bulk', json=valid)
        self.assertEqual(rejected.status_code, 422, rejected.text)
        self.assertEqual(rejected.json()['detail']['code'], 'batch_impairment_store_invalid')
        self.assertEqual(self.log_count(), 0)

    async def test_missing_voided_arrival_and_legacy_binding_are_reported_by_batch(self):
        batch = InventoryBatch(id=4, product_id=1, user_id=8, batch_no='LATE', quantity=5, remaining_quantity=5,
                               purchase_price=10, unit_cost=10, arrived_at=datetime(2026, 10, 1))
        self.session.add(batch)
        self.session.commit()
        plan = await self.preview([1, 2, 3, 4, 999], [8])
        self.assertEqual(plan['versions']['2'], None)
        self.assertEqual(plan['items'][-1]['code'], 'batch_missing')
        self.session.get(User, 7).store_id = 8
        self.session.get(InventoryBatch, 3).arrived_at += timedelta(days=1)
        self.session.commit()
        results = await self.confirm(plan, [8])
        self.assertEqual({key: value['code'] for key, value in results.items()}, {
            1:'batch_impairment_changed', 2:'batch_voided', 3:'batch_impairment_changed', 4:None, 999:'batch_missing'})
        self.assertEqual(results[4]['status'], 'saved')
        self.assertEqual(self.log_count(), 1)

    async def test_failure_during_write_rolls_back_the_accepted_rows_and_logs(self):
        plan = await self.preview([1, 3], [8])
        key = uuid4().hex

        async def fail_second(db, batch_id, stores):
            if batch_id == 3:
                raise RuntimeError('test write failure')
            await replace_stores(db, batch_id, stores)

        with patch('services.batch_impairment_edits.replace_stores', side_effect=fail_second):
            with self.assertRaisesRegex(RuntimeError, 'test write failure'):
                await self.confirm(plan, [8], key)
        self.assertEqual(self.log_count(), 0)
        self.assertEqual(self.receipt_count(), 0)
        missing = await self.client.get(f'{self.prefix}/bulk-receipts/{key}')
        self.assertEqual(missing.status_code, 404, missing.text)
        self.assertEqual(missing.headers['Cache-Control'], 'no-store')
        self.assertEqual(self.session.scalar(select(func.count()).select_from(BatchImpairmentStore)), 0)
        self.assertEqual({r['status'] for r in (await self.confirm(plan, [8], key)).values()}, {'saved'})
        self.assertEqual(self.receipt_count(), 1)

    async def test_lost_receipt_can_be_recovered_after_followup_edit_and_preview_expiry(self):
        async def colleague_edits(batch_id):
            self.actor.id, self.actor.username = 8, 'U8'
            row = await self.batch(batch_id)
            response = await self.client.put(f'/batches/{batch_id}/impairment-stores', json={
                'edit_version': row['edit_version'], 'impairment_store_ids': [7],
                'impairment_change_mode': 'from_change_date'})
            self.assertEqual(response.status_code, 200, response.text)
            self.actor.id, self.actor.username = 7, 'U7'

        plan = await self.preview([1, 3], [8], 'from_change_date')
        payload = self.request_data(plan, [8])
        await colleague_edits(3)
        original = await self.client.post(f'{self.prefix}/bulk', json=payload)
        self.assertEqual(original.status_code, 200, original.text)
        self.assertEqual([row['status'] for row in original.json()['items']], ['saved', 'conflict'])
        await colleague_edits(1)

        # 模拟回执丢失。日期变更后仍能取回当次结果，同键重试不执行归属写入。
        self.day += timedelta(days=1)
        path = f"{self.prefix}/bulk-receipts/{payload['request_key']}"
        recovered = await self.client.get(path)
        self.assertEqual(recovered.status_code, 200, recovered.text)
        self.assertEqual(recovered.headers['Cache-Control'], 'no-store')
        self.assertEqual(recovered.json(), original.json())
        retry = await self.client.post(f'{self.prefix}/bulk', json=payload)
        self.assertEqual(retry.status_code, 200, retry.text)
        self.assertEqual(retry.json(), original.json())

        # 模拟首次读取尚未见到另一事务提交，抢占请求键时由数据库唯一约束兜底。
        lookup = batch_impairment_edits._bulk_receipt
        first_lookup = True

        async def miss_once(db, actor_id, request_key):
            nonlocal first_lookup
            if first_lookup:
                first_lookup = False
                return None
            return await lookup(db, actor_id, request_key)

        with patch.object(batch_impairment_edits, '_bulk_receipt', side_effect=miss_once) as raced_lookup:
            raced = await self.client.post(f'{self.prefix}/bulk', json=payload)
        self.assertEqual(raced_lookup.await_count, 2)
        self.assertEqual(raced.status_code, 200, raced.text)
        self.assertEqual(raced.json(), original.json())
        self.assertEqual((await self.batch(1))['impairment_store_ids'], [7])
        self.assertEqual(self.log_count(), 3)
        self.assertEqual(self.receipt_count(), 1)

        changed = await self.client.post(f'{self.prefix}/bulk', json={**payload, 'impairment_store_ids': [7]})
        self.assertEqual(changed.status_code, 409, changed.text)
        self.assertEqual(changed.json()['detail']['code'], 'batch_impairment_request_conflict')
        self.actor.id = 8
        self.assertEqual((await self.client.get(path)).status_code, 404)
        self.actor.id, self.actor.role = 7, 'viewer'
        self.assertEqual((await self.client.get(path)).status_code, 403)

    async def test_historical_correction_records_the_effective_legacy_owner(self):
        original = await self.preview([1], [8], 'from_arrival')
        self.assertEqual(original['items'][0]['original']['store_names'], ['Store7'])
        self.assertEqual((await self.confirm(original, [8]))[1]['status'], 'saved')
        self.session.get(User, 7).store_id = 8
        self.session.commit()
        self.actor.role = 'admin'
        response = await self.client.get('/batches/1/logs')
        self.assertEqual(response.status_code, 200, response.text)
        log, = response.json()['items']
        self.assertEqual(log['before_values']['impairment_store_ids'], [])
        self.assertEqual(log['before_values']['effective_impairment'], {
            'status': 'legacy', 'store_ids': [7], 'store_names': ['Store7']})
        self.assertEqual(log['after_values']['effective_impairment'], {
            'status': 'assigned', 'store_ids': [8], 'store_names': ['Store8']})


if __name__ == '__main__':
    unittest.main()
