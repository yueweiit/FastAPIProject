"""库存盘点对照及截止日成本：派生查询，不生成库存调整。"""
from collections import defaultdict
from datetime import datetime, time, timedelta
from decimal import Decimal
from hashlib import sha256
import json

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError, ProgrammingError

from models import InventoryBatch, InventoryStockCount, Sale, SaleCostDetail
from services.inventory_activity import load_activity_sources, build_activity, activity_rows
from services.inventory_adjustment_ledger import count_adjustment_statuses
from services.inventory_provision_data import load_inventory_provision_data
from services.sales_classification import inventory_sales_condition
from services.batch_impairment_history import rule_at
from services.batch_store_allocations import allocated_provision_balance

ZERO = Decimal(0)


def known_sum(values):
    values = list(values)
    return None if None in values else sum(values, ZERO)


def count_value(row, adjustment=None):
    return {"id": row.id, "count_date": row.count_date, "revision": row.revision,
            "system_quantity": row.system_quantity, "actual_quantity": row.actual_quantity,
            "difference": row.actual_quantity - row.system_quantity, "note": row.note,
            "created_by": row.created_by, "created_at": row.created_at, "counted_at": row.counted_at,
            "adjustment": adjustment}


def count_basis_matches(count, basis):
    if count.system_quantity != basis["system_quantity"]:
        return False
    if "_compatible_count_id" in basis and basis["_compatible_count_id"] == count.id:
        return True
    return (count.ledger_version == basis["ledger_version"]
            and count.batch_basis_version == basis["batch_basis_version"])


async def latest_counts(db, product_ids, count_date):
    latest = select(func.max(InventoryStockCount.id)).where(
        InventoryStockCount.product_id.in_(product_ids), InventoryStockCount.count_date == count_date
    ).group_by(InventoryStockCount.product_id)
    try:
        rows = (await db.execute(select(InventoryStockCount).where(InventoryStockCount.id.in_(latest)))).scalars().all()
    except (OperationalError, ProgrammingError) as error:
        if getattr(error.orig, "args", [None])[0] == 1146 or "no such table: inventory_stock_counts" in str(error.orig):
            raise HTTPException(503, detail={"code": "inventory_count_schema_required",
                "message": "盘点记录表尚未准备，请先完成数据库结构准备。"}) from error
        raise
    return {row.product_id: row for row in rows}


def _replay_quantity_basis(products, as_of, sources, batch_balances):
    start = as_of.replace(day=1)
    batches, changes, sales, totals, adjustment_lines = sources
    activity, events = build_activity(batches, changes, sales, totals, start, as_of,
        full_scope=True, batch_balances=batch_balances, adjustment_lines=adjustment_lines)
    rows = activity_rows(products, activity, start, as_of, full_scope=True)
    receipts = defaultdict(list)
    for event in events:
        if event["kind"] == "inbound":
            receipts[event["product_id"]].append(event["quantity"])
    batch_facts = defaultdict(list)
    for batch in batches:
        if batch.arrived_at.date() <= as_of:
            balance = batch_balances.get(batch.product_id, {}).get(batch.id)
            batch_facts[batch.product_id].append((batch.id, batch.arrived_at, balance))
    for row in rows:
        row["system_quantity"] = row["days"][-1]["closing_quantity"]
        # 只固定截至盘点日的数量事实；以后正常销售不能使旧盘点虚假失效。
        basis = {"product_id": row["product_id"], "as_of": as_of, "days": row["days"],
                 "warnings": sorted(row["warnings"])}
        row["ledger_version"] = sha256(json.dumps(basis, default=str, sort_keys=True).encode()).hexdigest()
        facts = sorted(batch_facts[row["product_id"]])
        row["batch_basis_version"] = sha256(json.dumps(facts, default=str).encode()).hexdigest()
        row["month_inbound"] = known_sum(receipts[row["product_id"]])
    return rows


def _match_legacy_counts(rows, products, as_of, sources, existing_counts, affected_products):
    # 旧凭据仅在两个历史摘要都匹配且有效账面数相同时可继续使用。
    candidates = {}
    for row in rows:
        product_id = row["product_id"]
        count = existing_counts.get(product_id)
        if (count and count.batch_basis_version and product_id in affected_products
                and count.system_quantity == row["system_quantity"] and not count_basis_matches(count, row)):
            candidates[product_id] = row
    if not candidates:
        return
    legacy_products = [product for product in products if product.id in candidates]
    legacy_batches = [batch for batch in sources[0] if batch.product_id in candidates]
    legacy_rows = _replay_quantity_basis(legacy_products, as_of, (legacy_batches, *sources[1:]), {})
    for legacy in legacy_rows:
        product_id = legacy["product_id"]
        count = existing_counts[product_id]
        if count_basis_matches(count, legacy):
            candidates[product_id]["_compatible_count_id"] = count.id


async def quantity_basis(db, products, as_of, *, batch_balances=None, existing_counts=None):
    if batch_balances is None:
        batch_balances = {}
    sources = await load_activity_sources(db, [p.id for p in products], as_of.replace(day=1), as_of)
    batches, _changes, sales, _totals, _adjustments = sources
    valid_batches = [batch for batch in batches if batch.voided_at is None]
    rows = _replay_quantity_basis(products, as_of, (valid_batches, *sources[1:]), batch_balances)
    voided = {batch.id: batch.product_id for batch in batches if batch.voided_at is not None}
    if voided and existing_counts:
        _match_legacy_counts(rows, products, as_of, sources, existing_counts, set(voided.values()))

    # 实际出库数量用于展示，引用作废来源时单独提示核对。
    batch_products = {batch.id: batch.product_id for batch in batches}
    month_outbound = defaultdict(int)
    voided_sales = set()
    for sale in sales:
        product_id = batch_products[sale.batch_id]
        month_outbound[product_id] += int(sale.quantity)
        if sale.batch_id in voided:
            voided_sales.add(product_id)
    for row in rows:
        row["month_outbound"] = month_outbound[row["product_id"]]
        row["_voided_sale_in_month"] = row["product_id"] in voided_sales
    return rows


async def assessment_rows(db, products, as_of, *, sale_scope=None, store_id=None, full_scope=True):
    ids = [p.id for p in products]
    source_count = await db.scalar(select(func.count()).select_from(SaleCostDetail)
        .join(InventoryBatch, InventoryBatch.id == SaleCostDetail.batch_id).join(Sale, Sale.id == SaleCostDetail.sale_id)
        .where(InventoryBatch.product_id.in_(ids), Sale.sold_at < datetime.combine(as_of + timedelta(days=1), time.min)))
    if source_count > 10000:
        raise HTTPException(422, detail={"code": "inventory_sources_too_large", "message": "历史出库较多，请缩小商品范围后查询。"})
    counts = await latest_counts(db, ids, as_of)
    adjustments = await count_adjustment_statuses(db, [count.id for count in counts.values()])
    batch_balances = {}
    rows = await quantity_basis(db, products, as_of, batch_balances=batch_balances,
                                existing_counts=counts)
    batch_rows, _sales, replay = await load_inventory_provision_data(db, as_of, product_ids=ids)
    details = defaultdict(list)
    for batch, _sku, _name, _store, _kind, _safe, _owner in batch_rows:
        balance = replay.balances[as_of][batch.id]
        amount = None if balance.impairment_units is None else balance.impairment_units * batch.unit_cost
        accrued = replay.accrued_units(batch.id, as_of.replace(day=1), as_of + timedelta(days=1))
        owners = rule_at(batch, as_of).stores
        details[batch.product_id].append({
            "batch_id": batch.id, "batch_no": batch.batch_no, "quantity": balance.quantity,
            "arrived_at": batch.arrived_at.date(), "age_days": max(0, (as_of - batch.arrived_at.date()).days),
            "unit_cost": batch.unit_cost, "inventory_amount": balance.quantity * batch.unit_cost,
            "impairment_amount": amount, "monthly_total_impairment_amount": None if accrued is None else accrued * batch.unit_cost,
            "store_names": [owner["name"] for owner in owners],
            "store_allocations": [{"store_id": owner["id"], "store_name": owner["name"],
                "impairment_amount": allocated_provision_balance(replay, batch, owner["id"], as_of, balance.impairment_units)}
                for owner in owners if full_scope or owner["id"] == store_id],
            "note": replay.notes.get(batch.id, ""),
        })
        if not owners:
            details[batch.product_id][-1]["note"] += "；跌价归属待分配，店铺分摊待核对"
            if full_scope:
                details[batch.product_id][-1]["store_allocations"] = [
                    {"store_id": None, "store_name": "待分配", "impairment_amount": None}]
    own_outbound = {}
    if not full_scope:
        own_outbound = dict((await db.execute(select(Sale.product_id, func.sum(SaleCostDetail.quantity))
            .join(SaleCostDetail, SaleCostDetail.sale_id == Sale.id)
            .where(Sale.product_id.in_(ids), inventory_sales_condition(), sale_scope, Sale.sold_at >= datetime.combine(as_of.replace(day=1), time.min),
                   Sale.sold_at < datetime.combine(as_of + timedelta(days=1), time.min))
            .group_by(Sale.product_id))).all())
    by_id = {p.id: p for p in products}
    for row in rows:
        product_id = row["product_id"]
        batches = details[product_id]
        quantity = row["system_quantity"]
        stock_quantities = batch_balances.get(product_id, {})
        replay_quantities = {batch["batch_id"]: batch["quantity"] for batch in batches}
        batch_mismatch = any(value is None or value != replay_quantities.get(batch_id, 0)
                             for batch_id, value in stock_quantities.items()) or bool(replay_quantities.keys() - stock_quantities.keys())
        inconsistent = quantity is None or quantity != sum(replay_quantities.values()) or batch_mismatch
        if inconsistent:
            row["warnings"] = [*row["warnings"], "inventory_assessment_quantity_mismatch"]
            for batch in batches:
                batch["quantity"] = None
                batch["inventory_amount"] = batch["impairment_amount"] = batch["monthly_total_impairment_amount"] = None
                for owner in batch["store_allocations"]:
                    owner["impairment_amount"] = None
                batch["note"] += "；逐批数量日结与准备回放不一致，金额待核对"
        row.update({"as_of": as_of, "batches": batches,
            "month_outbound": row["month_outbound"] if full_scope else own_outbound.get(product_id, 0),
            "inventory_amount": None if inconsistent else known_sum(b["inventory_amount"] for b in batches),
            "impairment_amount": None if inconsistent else known_sum(b["impairment_amount"] for b in batches),
            "monthly_total_impairment_amount": None if inconsistent else known_sum(b["monthly_total_impairment_amount"] for b in batches),
            "safe_stock_quantity": by_id[product_id].safe_stock_quantity,
            "product_type": by_id[product_id].product_type,
        })
        row["average_unit_cost"] = (row["inventory_amount"] / quantity if quantity else ZERO) if row["inventory_amount"] is not None else None
        row["book_value"] = None if row["inventory_amount"] is None or row["impairment_amount"] is None else row["inventory_amount"] - row["impairment_amount"]
        count = counts.get(product_id)
        adjustment = adjustments.get(count.id) if count else None
        row["count"] = count_value(count, adjustment) if count else None
        row["count_basis_changed"] = bool(count and adjustment is None and not count_basis_matches(count, row))
        if row.pop("_voided_sale_in_month"):
            row["monthly_total_impairment_amount"] = None
            row["warnings"] = [*row["warnings"], "inventory_assessment_voided_sale"]
        row.pop("_compatible_count_id", None)
        row.pop("days", None)  # 运营仅可看今日余额，不泄露全局历史日结。
    return rows
