"""盘点调整的统一流水来源，供批次、销售及报表读取。"""
from collections import defaultdict
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import aliased

from models import BatchChangeLog, InventoryAdjustment, InventoryAdjustmentLine, InventoryBatch, InventoryStockCount, Sale, SaleCostDetail
from services.sales_classification import inventory_sales_condition

BUSINESS_ZONE = ZoneInfo("Asia/Shanghai")


def business_now():
    return datetime.now(BUSINESS_ZONE).replace(tzinfo=None, microsecond=0)


def local_audit_time(value):
    return value.replace(tzinfo=timezone.utc).astimezone(BUSINESS_ZONE).replace(tzinfo=None)


async def lock_inventory_count_batches(db, product_id):
    return (await db.execute(select(InventoryBatch).where(InventoryBatch.product_id == product_id)
        .order_by(InventoryBatch.product_id, InventoryBatch.arrived_at, InventoryBatch.id)
        .with_for_update().execution_options(populate_existing=True))).scalars().all()


def adjustment_lines_statement():
    return (select(InventoryAdjustmentLine, InventoryAdjustment)
            .join(InventoryAdjustment, InventoryAdjustment.id == InventoryAdjustmentLine.adjustment_id))


def is_gain_receipt(line, adjustment):
    return adjustment.stock_count_id is not None and line.quantity_delta > 0


async def count_adjustment_statuses(db, count_ids):
    if not count_ids:
        return {}
    reversal = aliased(InventoryAdjustment)
    rows = (await db.execute(select(InventoryAdjustment.stock_count_id, InventoryAdjustment.id, reversal.id)
        .outerjoin(reversal, reversal.reversal_of_id == InventoryAdjustment.id)
        .where(InventoryAdjustment.stock_count_id.in_(count_ids)))).all()
    return {count_id: {"adjustment_id": adjustment_id, "reversal_id": reversal_id}
            for count_id, adjustment_id, reversal_id in rows}


async def adjustment_cutoffs(db, product_ids, *, lock=False):
    if not product_ids:
        return {}
    reversal = aliased(InventoryAdjustment)
    stmt = (select(InventoryAdjustment.product_id, InventoryAdjustment.occurred_at,
                   InventoryStockCount.counted_at, InventoryStockCount.created_at, InventoryStockCount.count_date)
            .join(InventoryStockCount, InventoryStockCount.id == InventoryAdjustment.stock_count_id)
            .outerjoin(reversal, reversal.reversal_of_id == InventoryAdjustment.id)
            .where(InventoryAdjustment.product_id.in_(product_ids),
                   reversal.id.is_(None)))
    rows = (await db.execute(stmt.with_for_update(read=True) if lock else stmt)).all()
    cutoffs = {}
    for product_id, posted_at, counted_at, created_at, count_date in rows:
        saved_at = local_audit_time(created_at)
        cutoff = counted_at or (saved_at if saved_at.date() == count_date and saved_at <= posted_at else posted_at)
        cutoffs[product_id] = max(cutoffs.get(product_id, cutoff), cutoff)
    return cutoffs


BACKDATED_ADJUSTMENT_MESSAGE = "该商品在此业务时间之后已有盘点调整，请先复核相关调整单，再补录或更正出入库。"
HISTORICAL_STOCK_MESSAGE = "按本次扣库批次补录会使盘点冲销前的库存不足，请复核销售日期和批次流水。"


def precedes_adjustment(cutoffs, product_id, at: datetime):
    cutoff = cutoffs.get(product_id)
    return cutoff is not None and at.replace(tzinfo=None) < cutoff


async def require_after_adjustment(db, product_id, at):
    if precedes_adjustment(await adjustment_cutoffs(db, {product_id}, lock=True), product_id, at):
        raise HTTPException(409, detail={"code": "inventory_adjustment_backdated", "message": BACKDATED_ADJUSTMENT_MESSAGE})


async def batch_adjustment_lines(db, batch_id):
    return (await db.execute(adjustment_lines_statement().where(InventoryAdjustmentLine.batch_id == batch_id)
        .with_for_update(read=True))).all()


async def hold_sales_before_adjustment(db, candidates, product_ids, *, lock=False):
    cutoffs = await adjustment_cutoffs(db, product_ids, lock=lock)
    for item in candidates:
        at = item["sold_at"]
        if item["is_inventory_sale"] and at is not None and any(
            precedes_adjustment(cutoffs, component["product"].id, at) for component in item["components"]
        ):
            item["is_inventory_sale"] = False
            item["mapping_error"] = BACKDATED_ADJUSTMENT_MESSAGE


class ReversalStockLimits:
    def __init__(self, before_increases):
        self.before_increases = before_increases

    def reserve(self, allocations, sold_at):
        """校验整行，再扣减本次文件中受影响的历史余额。"""
        affected = [(point, quantity) for batch_id, quantity in allocations.items()
                    for point in self.before_increases.get(batch_id, ()) if point[0] > sold_at]
        if any(point[1] < quantity for point, quantity in affected):
            return False
        for point, quantity in affected:
            point[1] -= quantity
        return True


async def load_reversal_stock_limits(db, batches, since, *, lock=False):
    """从当前余量逆推盘点冲销前可用库存，仅回放有后续恢复库存的批次。"""
    if not batches or since is None:
        return None
    since = since.replace(tzinfo=None)
    batch_by_id = {batch.id: batch for batch in batches}

    async def read(stmt):
        return (await db.execute(stmt.with_for_update(read=True) if lock else stmt)).all()

    movements = await read(adjustment_lines_statement().where(
        InventoryAdjustmentLine.batch_id.in_(batch_by_id), InventoryAdjustment.occurred_at > since))
    affected = {line.batch_id for line, document in movements if document.reversal_of_id and line.quantity_delta > 0}
    if not affected:
        return None
    events = defaultdict(list)
    for line, document in movements:
        if line.batch_id in affected and not is_gain_receipt(line, document):
            watermark = line.sale_detail_watermark
            events[line.batch_id].append((document.occurred_at, watermark if watermark is not None else float("inf"),
                                           1, document.id, line.quantity_delta))
    sales = await read(select(SaleCostDetail.batch_id, Sale.sold_at, SaleCostDetail.id, SaleCostDetail.quantity)
        .join(Sale, Sale.id == SaleCostDetail.sale_id)
        .where(SaleCostDetail.batch_id.in_(affected), Sale.sold_at > since, inventory_sales_condition()))
    for batch_id, sold_at, detail_id, quantity in sales:
        events[batch_id].append((sold_at, detail_id, 0, detail_id, -quantity))
    utc_since = since.replace(tzinfo=BUSINESS_ZONE).astimezone(timezone.utc).replace(tzinfo=None)
    changes = await read(select(BatchChangeLog.batch_id, BatchChangeLog.created_at, BatchChangeLog.id,
                                BatchChangeLog.before_values, BatchChangeLog.after_values)
        .where(BatchChangeLog.batch_id.in_(affected), BatchChangeLog.action == "update",
               BatchChangeLog.created_at > utc_since))
    for batch_id, logged_at, log_id, before, after in changes:
        at = local_audit_time(logged_at)
        if at >= batch_by_id[batch_id].arrived_at:
            try:
                delta = int(after["quantity"]) - int(before["quantity"])
            except (TypeError, ValueError, KeyError):
                # 无法重建历史容量，只拦早于此缺口的补录。
                events[batch_id].append((at, float("inf"), 2, log_id, None))
            else:
                if delta:
                    events[batch_id].append((at, float("inf"), 2, log_id, delta))
    before_increases = defaultdict(list)
    for batch_id, entries in events.items():
        balance = batch_by_id[batch_id].remaining_quantity
        for at, _watermark, _kind, _key, delta in sorted(entries, key=lambda event: event[:-1], reverse=True):
            if delta is None:
                before_increases[batch_id].append([at, 0])
                break
            balance -= delta
            if delta > 0:
                before_increases[batch_id].append([at, balance])
    return ReversalStockLimits(before_increases)
