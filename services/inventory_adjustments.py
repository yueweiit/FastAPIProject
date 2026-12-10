"""盘点差异预览、过账和反向冲销。数量和调整单始终在同一事务提交。"""
from decimal import Decimal, ROUND_HALF_UP

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from models import (InventoryAdjustment, InventoryAdjustmentLine, InventoryBatch, InventoryStockCount, Product,
                    SaleCostDetail, Store, User)
from services.batch_impairment_history import initialize_unassigned, load_rules, rule_at
from services.batch_store_allocations import (AssignedBatch, batch_default_stores, load_batch_store_allocations,
                                              load_stores_by_id, replace_stores, validate_selected_stores,
                                              validate_stores, with_batch_default_store)
from services.cost_layers import invalidate_finance_cache, load_cost_layers, unit_adjustment
from services.inventory_adjustment_ledger import business_now, lock_inventory_count_batches
from services.inventory_assessment import count_basis_matches, latest_counts, quantity_basis
from services.inventory_provision_data import load_inventory_provision_data
from services.sales_preview import digest


MONEY_PRECISION = Decimal("0.0001")
MAX_BATCH_AMOUNT = Decimal("99999999.9999")


def reject(code, message, status=409):
    raise HTTPException(status, detail={"code": code, "message": message})


def _reject_adjustment_access():
    reject("inventory_adjustment_restricted", "需要确认盘点调整权限和有效的绑定店铺。", 403)


def _has_adjustment_grant(user):
    return (user.role == "operator" and user.store_id is not None
            and getattr(user, "can_confirm_inventory_adjustment", False))


async def can_access_inventory_adjustments(db, user):
    if user.role == "admin":
        return True
    if not _has_adjustment_grant(user):
        return False
    return (await db.scalar(select(Store.id).where(Store.id == user.store_id, Store.is_active.is_(True)))) is not None


async def inventory_adjustment_actor_scope(db, user) -> int | None:
    if not await can_access_inventory_adjustments(db, user):
        _reject_adjustment_access()
    return None if user.role == "admin" else user.id


async def _count(db, count_id, actor_scope=None):
    count = await db.get(InventoryStockCount, count_id)
    if count is None:
        reject("inventory_count_missing", "盘点记录不存在。", 404)
    if actor_scope is not None and count.created_by != actor_scope:
        reject("inventory_adjustment_count_restricted", "只能确认本人录入的盘点。", 403)
    return count


async def _document(db, adjustment_id, actor_scope=None):
    document = await db.get(InventoryAdjustment, adjustment_id)
    if document is None or (actor_scope is not None and document.actor_id != actor_scope):
        reject("inventory_adjustment_missing", "调整单不存在。", 404)
    return document


async def _batches(db, product_id):
    return (await db.execute(select(InventoryBatch).where(InventoryBatch.product_id == product_id)
        .order_by(InventoryBatch.arrived_at, InventoryBatch.id))).scalars().all()


async def _stock_basis(db, product_id, batches, day, *, count=None):
    product = await db.get(Product, product_id)
    balances = {}
    basis = (await quantity_basis(db, [product], day, batch_balances=balances,
                                 existing_counts={product_id: count} if count else None))[0]
    active = {batch.id: batch for batch in batches if batch.voided_at is None}
    quantity = sum(batch.remaining_quantity for batch in active.values())
    if (basis["system_quantity"] is None or quantity != basis["system_quantity"]
            or any(batch.remaining_quantity != balances.get(product_id, {}).get(batch.id, 0)
                   for batch in active.values())):
        reject("inventory_count_untrusted", "当前批次余量与库存流水不一致，请先核对账面库存。")
    return basis, {batch_id: batch for batch_id, batch in active.items() if batch.arrived_at.date() <= day}


def _line(batch, delta, unit_cost, store_names):
    before = batch.remaining_quantity if batch is not None else 0
    return {"batch_id": batch.id if batch is not None else None, "batch_no": batch.batch_no if batch is not None else None,
            "before_quantity": before, "after_quantity": before + delta, "quantity_delta": delta,
            "unit_cost": str(Decimal(unit_cost).quantize(MONEY_PRECISION)), "store_names": store_names}


def _draft(basis, subject_id, day, kind, batches, lines, *, cost_reference="", store_ids=()):
    before = basis["system_quantity"]
    delta = sum(line["quantity_delta"] for line in lines)
    plan = {"kind": kind, "before_quantity": before, "after_quantity": before + delta,
            "quantity_delta": delta, "lines": lines, "cost_reference": cost_reference,
            "cost_delta": str(sum((Decimal(line["unit_cost"]) * line["quantity_delta"] for line in lines), Decimal(0)))}
    plan["preview_version"] = digest([subject_id, day, basis["ledger_version"], plan, store_ids,
                                     [batch.edit_version for batch in batches.values()]])
    return plan


async def _loss_lines(db, batches, requested, needed, day):
    eligible = {key: batch for key, batch in batches.items() if batch.remaining_quantity > 0}
    if requested is None:
        selected = {}
        remaining = needed
        for batch in eligible.values():
            if remaining == 0:
                break
            selected[batch.id] = min(batch.remaining_quantity, remaining)
            remaining -= selected[batch.id]
        if remaining:
            reject("inventory_adjustment_insufficient", "可扣减的批次库存不足，请重新盘点。")
    else:
        selected = {item.batch_id: item.quantity for item in requested}
        if (len(selected) != len(requested) or sum(selected.values()) != needed
                or any(key not in eligible or quantity > eligible[key].remaining_quantity
                       for key, quantity in selected.items())):
            reject("inventory_adjustment_allocation_invalid", "所选批次须有足够余量，扣减合计须等于盘亏数量。", 422)
    rows = (await db.execute(with_batch_default_store(select(InventoryBatch.id).where(
        InventoryBatch.id.in_(selected))))).all()
    defaults = {row.id: batch_default_stores(row) for row in rows}
    assignments = await load_batch_store_allocations(db, selected)
    history = await load_rules(db, selected)
    layers = await load_cost_layers(db, selected)
    lines = []
    for key, batch in eligible.items():
        if key not in selected:
            continue
        rule = rule_at(AssignedBatch(batch, assignments.get(key, ()), history.get(key, ()), defaults[key]), day)
        lines.append(_line(batch, -selected[key], batch.unit_cost + unit_adjustment(layers.get(key, [])), rule.store_names))
    return lines, [{"batch_id": batch.id, "batch_no": batch.batch_no, "remaining_quantity": batch.remaining_quantity}
                   for batch in eligible.values()]


async def _plan_count(db, count, data, batches, stores, day):
    if count.count_date != day:
        reject("inventory_adjustment_count_date", "请重新盘点并确认今天的差异。")
    latest = (await latest_counts(db, [count.product_id], day)).get(count.product_id)
    if latest is None or latest.id != count.id:
        reject("inventory_adjustment_count_changed", "该商品已有新版盘点，请刷新后核对。")
    basis, active = await _stock_basis(db, count.product_id, batches, day, count=count)
    if not count_basis_matches(count, basis):
        reject("inventory_adjustment_count_changed", "账面库存已变化，请重新核对并保存盘点。")
    delta = count.actual_quantity - count.system_quantity
    if delta == 0:
        reject("inventory_adjustment_zero", "这笔盘点没有差异。", 422)
    if delta < 0:
        if data.unit_cost is not None or data.cost_reference or stores:
            reject("inventory_adjustment_cost_invalid", "盘亏成本从所扣批次读取。", 422)
        lines, options = await _loss_lines(db, active, data.loss_allocations, -delta, day)
        return {**_draft(basis, count.id, day, "loss", active, lines), "eligible_batches": options}
    if (data.loss_allocations is not None or data.unit_cost is None or not data.cost_reference.strip()
            or data.unit_cost * delta > MAX_BATCH_AMOUNT):
        reject("inventory_adjustment_cost_invalid", "盘盈须填写有效入账单价和成本依据，整批金额须在支持范围内。", 422)
    lines = [_line(None, delta, data.unit_cost, [store["name"] for store in stores])]
    return _draft(basis, count.id, day, "gain", active, lines, cost_reference=data.cost_reference.strip(),
                  store_ids=data.impairment_store_ids)


async def preview_count_adjustment(db, count_id, data, user):
    actor_scope = await inventory_adjustment_actor_scope(db, user)
    count = await _count(db, count_id, actor_scope)
    if await db.scalar(select(InventoryAdjustment.id).where(InventoryAdjustment.stock_count_id == count_id)):
        reject("inventory_adjustment_already_posted", "该盘点已生成调整单，请打开调整记录。")
    stores = await validate_stores(db, data.impairment_store_ids, required=False)
    return await _plan_count(db, count, data, await _batches(db, count.product_id), stores, business_now().date())


async def _document_lines(db, adjustment_id):
    return (await db.execute(select(InventoryAdjustmentLine)
        .where(InventoryAdjustmentLine.adjustment_id == adjustment_id).order_by(InventoryAdjustmentLine.id))).scalars().all()


async def _plan_reversal(db, document, batches, day):
    if document.reversal_of_id is not None:
        reject("inventory_adjustment_reversal_invalid", "请选择原调整单执行冲销。", 422)
    basis, active = await _stock_basis(db, document.product_id, batches, day)
    lines = []
    for original in await _document_lines(db, document.id):
        batch = active.get(original.batch_id)
        delta = -original.quantity_delta
        if batch is None or not 0 <= batch.remaining_quantity + delta <= batch.quantity:
            reject("inventory_adjustment_reversal_blocked", "批次已有后续耗用、作废或余量不足，请先复核库存流水。")
        lines.append(_line(batch, delta, original.unit_cost, original.store_names))
    if not lines:
        reject("inventory_adjustment_reversal_blocked", "调整单缺少批次明细，请先核对。")
    return _draft(basis, document.id, day, "reversal", active, lines)


async def preview_adjustment_reversal(db, adjustment_id):
    document = await _document(db, adjustment_id)
    if await db.scalar(select(InventoryAdjustment.id).where(InventoryAdjustment.reversal_of_id == adjustment_id)):
        reject("inventory_adjustment_already_reversed", "该调整单已经冲销。")
    return await _plan_reversal(db, document, await _batches(db, document.product_id), business_now().date())


def _adjustment_value(row, reversal_id=None, stock_count_id=None):
    delta = row.after_quantity - row.before_quantity
    return {"id": row.id, "number": f"PD-{row.id}", "product_id": row.product_id,
            "stock_count_id": row.stock_count_id or stock_count_id, "reversal_of_id": row.reversal_of_id,
            "reversal_id": reversal_id, "kind": "reversal" if row.reversal_of_id else "gain" if delta > 0 else "loss",
            "occurred_at": row.occurred_at, "before_quantity": row.before_quantity, "after_quantity": row.after_quantity,
            "quantity_delta": delta, "actor_id": row.actor_id, "actor_name": row.actor_name, "reason": row.reason,
            "cost_reference": row.cost_reference}


async def adjustment_detail(db, adjustment_id, *, actor_scope=None):
    row = await _document(db, adjustment_id, actor_scope)
    reversal_id = await db.scalar(select(InventoryAdjustment.id).where(InventoryAdjustment.reversal_of_id == row.id))
    origin_count = (await db.scalar(select(InventoryAdjustment.stock_count_id).where(
        InventoryAdjustment.id == row.reversal_of_id))) if row.reversal_of_id else row.stock_count_id
    items = []
    for line in await _document_lines(db, row.id):
        items.append({"batch_id": line.batch_id, "batch_no": line.batch_no, "before_quantity": line.before_quantity,
                      "after_quantity": line.after_quantity, "quantity_delta": line.quantity_delta,
                      "unit_cost": str(line.unit_cost), "store_names": line.store_names,
                      "provision_transfer": str(line.provision_transfer) if line.provision_transfer is not None else None})
    return {**_adjustment_value(row, reversal_id, origin_count), "lines": items}


async def adjustment_page(db, product_id, page, page_size, *, actor_scope=None):
    conditions = [InventoryAdjustment.product_id == product_id]
    if actor_scope is not None:
        conditions.append(InventoryAdjustment.actor_id == actor_scope)
    total = await db.scalar(select(func.count()).select_from(InventoryAdjustment).where(*conditions))
    page = min(page, max(1, (total + page_size - 1) // page_size))
    rows = (await db.execute(select(InventoryAdjustment).where(*conditions)
        .order_by(InventoryAdjustment.id.desc()).offset((page - 1) * page_size).limit(page_size))).scalars().all()
    ids = [row.id for row in rows]
    reversals = dict((await db.execute(select(InventoryAdjustment.reversal_of_id, InventoryAdjustment.id).where(
        InventoryAdjustment.reversal_of_id.in_(ids)))).all()) if ids else {}
    return {"items": [_adjustment_value(row, reversals.get(row.id)) for row in rows],
            "total": total, "page": page, "page_size": page_size}


def _request_fingerprint(data, actor_id):
    payload = data.model_dump()
    payload["reason"] = data.reason.strip()
    if "unit_cost" in payload:
        cost = data.unit_cost
        payload["unit_cost"] = None if cost is None else str((cost or Decimal(0)).quantize(MONEY_PRECISION))
        payload["cost_reference"] = data.cost_reference.strip()
        if data.loss_allocations is not None:
            payload["loss_allocations"] = sorted((item.batch_id, item.quantity) for item in data.loss_allocations)
    return digest([actor_id, payload])


async def _matching_document(db, duplicate_query, fingerprint):
    existing = (await db.execute(duplicate_query)).one_or_none()
    if existing is None:
        return None
    document_id, saved_fingerprint = existing
    if saved_fingerprint != fingerprint:
        raise HTTPException(409, detail={"code": "inventory_adjustment_conflict", "adjustment_id": document_id,
            "message": "已有调整单，提交内容无法与原请求匹配，请查看调整记录。"})
    return document_id


async def _post(db, *, product_id, batches, plan, now, actor_id, actor_name, reason, duplicate_query, fingerprint,
                count_id=None, reversal_of_id=None, stores=()):
    if not reason.strip():
        reject("inventory_adjustment_reason_required", "请填写调整或冲销原因。", 422)
    document = InventoryAdjustment(product_id=product_id, stock_count_id=count_id, reversal_of_id=reversal_of_id,
        occurred_at=now, before_quantity=plan["before_quantity"], after_quantity=plan["after_quantity"],
        actor_id=actor_id, actor_name=actor_name, reason=reason.strip(), cost_reference=plan["cost_reference"],
        request_fingerprint=fingerprint)
    try:
        db.add(document)
        await db.flush()
        by_id = {batch.id: batch for batch in batches}
        batch_ids = [item["batch_id"] for item in plan["lines"] if item["batch_id"] is not None]
        watermarks = dict((await db.execute(select(SaleCostDetail.batch_id, func.max(SaleCostDetail.id))
            .where(SaleCostDetail.batch_id.in_(batch_ids)).group_by(SaleCostDetail.batch_id))).all()) if batch_ids else {}
        lines = []
        for item in plan["lines"]:
            quantity = item["quantity_delta"]
            unit_cost = Decimal(item["unit_cost"])
            if item["batch_id"] is None:
                batch = InventoryBatch(product_id=product_id, user_id=actor_id, batch_no=f"PD-{document.id}",
                    arrived_at=now, quantity=quantity, remaining_quantity=quantity,
                    purchase_price=unit_cost, unit_cost=unit_cost, total_amount=unit_cost * quantity)
                db.add(batch)
                await db.flush()
                if stores:
                    await replace_stores(db, batch.id, stores)
                else:
                    await initialize_unassigned(db, batch)
            else:
                batch = by_id[item["batch_id"]]
                batch.remaining_quantity = item["after_quantity"]
            line = InventoryAdjustmentLine(adjustment_id=document.id, batch_id=batch.id, batch_no=batch.batch_no,
                quantity_delta=quantity, before_quantity=item["before_quantity"], after_quantity=item["after_quantity"],
                unit_cost=unit_cost, store_names=item["store_names"], provision_transfer=None,
                sale_detail_watermark=watermarks.get(batch.id, 0))
            lines.append(line)
            db.add(line)
        await db.flush()
        invalidate_finance_cache(db)
        _batches_rows, _sales, replay = await load_inventory_provision_data(db, now.date(), product_ids=[product_id])
        release = {item.adjustment.batch_id: item.units for item in replay.adjustment_releases
                   if item.adjustment.adjustment_id == document.id}
        for line in lines:
            units = Decimal(0) if plan["kind"] == "gain" else release.get(line.batch_id)
            line.provision_transfer = None if units is None else (units * line.unit_cost).quantize(MONEY_PRECISION, rounding=ROUND_HALF_UP)
        document_id = document.id
        await db.commit()
    except IntegrityError:
        await db.rollback()
        document_id = await _matching_document(db, duplicate_query, fingerprint)
        if document_id is None:
            reject("inventory_adjustment_conflict", "库存调整保存冲突，请刷新后重试。")
    except Exception:
        await db.rollback()
        raise
    return await adjustment_detail(db, document_id)


async def confirm_count_adjustment(db, count_id, data, user):
    actor_scope = await inventory_adjustment_actor_scope(db, user)
    actor_id, actor_name = user.id, user.username
    actor_store_id = user.store_id if actor_scope is not None else None
    product_id = (await _count(db, count_id, actor_scope)).product_id
    fingerprint = _request_fingerprint(data, actor_id)
    duplicate = select(InventoryAdjustment.id, InventoryAdjustment.request_fingerprint).where(
        InventoryAdjustment.stock_count_id == count_id)
    if existing := await _matching_document(db, duplicate, fingerprint):
        return await adjustment_detail(db, existing)
    await db.rollback()  # 释放认证和范围读取的快照，获取Store共享锁→批次锁，再读取盘点事实。
    store_ids = set(data.impairment_store_ids)
    if actor_store_id is not None:
        store_ids.add(actor_store_id)
    stores_by_id = await load_stores_by_id(db, store_ids, lock=True)
    if actor_store_id is not None:
        actor_store = stores_by_id.get(actor_store_id)
        if actor_store is None or not actor_store.is_active:
            _reject_adjustment_access()
    stores = validate_selected_stores(stores_by_id, data.impairment_store_ids)
    batches = await lock_inventory_count_batches(db, product_id)
    if actor_scope is not None:
        # 批次锁到手后读取最新授权，账号共享锁与撤权写锁互斥直至过账提交。
        actor = (await db.execute(select(User.role, User.is_active, User.store_id, User.can_confirm_inventory_adjustment)
                                  .where(User.id == actor_id).with_for_update(read=True))).one_or_none()
        if actor is None or not actor.is_active or not _has_adjustment_grant(actor) or actor.store_id != actor_store_id:
            _reject_adjustment_access()
    if existing := await _matching_document(db, duplicate, fingerprint):
        return await adjustment_detail(db, existing)
    now = business_now()
    plan = await _plan_count(db, await _count(db, count_id, actor_scope), data, batches, stores, now.date())
    if plan["preview_version"] != data.preview_version:
        reject("inventory_adjustment_preview_changed", "批次、成本或调整内容已变化，请重新预览。")
    return await _post(db, product_id=product_id, batches=batches, plan=plan, now=now, actor_id=actor_id,
                       actor_name=actor_name, reason=data.reason, duplicate_query=duplicate, fingerprint=fingerprint,
                       count_id=count_id, stores=stores)


async def reverse_adjustment(db, adjustment_id, data, user):
    actor_id, actor_name = user.id, user.username
    product_id = (await _document(db, adjustment_id)).product_id
    fingerprint = _request_fingerprint(data, actor_id)
    duplicate = select(InventoryAdjustment.id, InventoryAdjustment.request_fingerprint).where(
        InventoryAdjustment.reversal_of_id == adjustment_id)
    await db.rollback()
    batches = await lock_inventory_count_batches(db, product_id)
    if existing := await _matching_document(db, duplicate, fingerprint):
        return await adjustment_detail(db, existing)
    now = business_now()
    plan = await _plan_reversal(db, await _document(db, adjustment_id), batches, now.date())
    if plan["preview_version"] != data.preview_version:
        reject("inventory_adjustment_preview_changed", "批次或账面库存已变化，请重新预览。")
    return await _post(db, product_id=product_id, batches=batches, plan=plan, now=now, actor_id=actor_id,
                       actor_name=actor_name, reason=data.reason, duplicate_query=duplicate, fingerprint=fingerprint,
                       reversal_of_id=adjustment_id)
