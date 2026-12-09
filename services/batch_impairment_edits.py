"""批次跌价归属的预览、批量确认与逐批留痕。"""

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, OperationalError, ProgrammingError

from models import BatchChangeLog, BatchImpairmentBulkReceipt, InventoryBatch, Store, User
from schemas import BatchResponse
from services import batch_impairment_history, sales_preview
from services.batch_impairment_history import business_today, creator_store, load_rules, planned_rules, rule_at, save_change
from services.batch_store_allocations import (AssignedBatch, load_batch_store_allocations, lock_edit_stores,
                                              replace_stores, validate_stores)
from services.cost_layers import AdjustedBatch, load_cost_layers


def batch_change_values(batch, layers=(), stores=(), history=()):
    values = BatchResponse.model_validate(AssignedBatch(AdjustedBatch(batch, layers), stores, history)).model_dump(
        mode="json", exclude={"base_unit_cost", "cost_adjustment_per_unit", "cost_status", "edit_version"})
    # 审计保留页面使用的有效金额和原始数量，供库存日结核对。
    values.update(values.pop("edit_values") or {})
    return values


async def save_batch_impairment(db, batch, layers, stores, history, selected, mode, actor, *, day=None, fallback=None):
    day = day or batch_impairment_history.business_today()
    if fallback is None:
        fallback = await creator_store(db, batch) if not stores and not history else []
    before = batch_change_values(batch, layers, stores, history)
    before["effective_impairment"] = _effective_values(batch, stores, history, fallback, day)
    history = await save_change(db, batch, stores, selected, history, mode, arrived_at=batch.arrived_at,
                                today=day, fallback=fallback)
    await replace_stores(db, batch.id, selected)
    after = batch_change_values(batch, layers, selected, history)
    after["effective_impairment"] = _effective_values(batch, selected, history, fallback, day)
    db.add(BatchChangeLog(batch_id=batch.id, batch_no=batch.batch_no, action="update",
        actor_id=actor[0], actor_username=actor[1], actor_role=actor[2],
        before_values=before, after_values=after))
    return history


def _effective_values(batch, stores, history, fallback, day):
    rule = rule_at(AssignedBatch(batch, stores, history, fallback), day)
    return {"status": rule.status, "store_ids": [store["id"] for store in rule.stores], "store_names": rule.store_names}


async def _batches(db, batch_ids, day, *, locked_stores=None):
    lock = locked_stores is not None
    scope = InventoryBatch.id.in_(batch_ids)
    # 批次的创建人不随编辑变化。确认时先读并锁定其当前绑定，供旧批次补写基线。
    owner_ids = (await db.execute(select(InventoryBatch.user_id).where(scope, InventoryBatch.user_id.is_not(None))
        .distinct())).scalars().all()
    owners = select(User.id, User.store_id).where(User.id.in_(owner_ids)).order_by(User.id)
    owner_stores = dict((await db.execute(owners.with_for_update(read=True) if lock else owners)).all()) if owner_ids else {}
    lookup = locked_stores
    if lookup is None:
        ids = {sid for sid in owner_stores.values() if sid is not None}
        rows = (await db.execute(select(Store.id, Store.name, Store.is_active).where(Store.id.in_(ids)))).all() if ids else []
        lookup = {sid: {"id": sid, "name": name, "is_active": active} for sid, name, active in rows}
    stmt = select(InventoryBatch).where(scope).order_by(InventoryBatch.product_id, InventoryBatch.arrived_at, InventoryBatch.id)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    rows = (await db.execute(stmt)).scalars().all()
    active_ids = [row.id for row in rows if row.voided_at is None]
    layers = await load_cost_layers(db, active_ids, lock=True) if lock else {}
    stores = await load_batch_store_allocations(db, active_ids, lock=lock, locked_stores=locked_stores)
    rules = await load_rules(db, active_ids, lock=lock, locked_stores=locked_stores)
    result = {}
    for batch in rows:
        sid = owner_stores.get(batch.user_id)
        fallback = [] if sid is None else [lookup.get(sid, {"id": sid, "name": "", "is_active": False})]
        result[batch.id] = AssignedBatch(batch, stores.get(batch.id, ()), rules.get(batch.id, ()), fallback,
                                         ownership_date=day)
    return result, layers


def _rule_values(rules):
    return [(r.effective_date, r.is_explicit, [store["id"] for store in r.stores]) for r in rules]


def _version(batch):
    # 归属只依赖到货日期和归属历史，普通销售扣减余量不使预览过期。
    return sales_preview.digest([batch.id, batch.arrived_at.date(), batch.impairment_store_ids,
                                _rule_values(batch.allocation_rules), _fallback_ids(batch)])


def _fallback_ids(batch):
    return [store["id"] for store in batch.default_stores] if not batch.impairment_stores and not batch.allocation_rules else []


def _needs_change(batch, selected, mode, day):
    if batch.impairment_store_ids != [store["id"] for store in selected]:
        return True
    rules = planned_rules(batch, batch.impairment_stores, selected, batch.allocation_rules, mode,
                          arrived_at=batch.arrived_at, today=day, fallback=batch.default_stores)
    return _rule_values(rules) != _rule_values(batch.allocation_rules)


def _unavailable(batch):
    if batch is None:
        return "batch_missing"
    if batch.voided_at is not None:
        return "batch_voided"
    return None


def _signature_inputs(user_id, day, store_ids, mode, versions):
    return {"kind": "batch_impairment_bulk", "user": user_id, "day": day.isoformat(), "mode": mode,
            "stores": store_ids}, versions


async def preview_bulk_impairment(db, data, user):
    day = business_today()
    batch_ids = sorted(set(data.batch_ids))
    selected = await validate_stores(db, data.impairment_store_ids, required=False, lock=False)
    batches, _layers = await _batches(db, batch_ids, day)
    has_existing = any(batch.voided_at is None and batch.effective_impairment["store_names"] for batch in batches.values())
    mode = data.impairment_change_mode or ("from_change_date" if has_existing else "from_arrival")
    versions, rows = {}, []
    for batch_id in batch_ids:
        batch = batches.get(batch_id)
        reason = _unavailable(batch)
        versions[batch_id] = None if reason else _version(batch)
        status = "conflict" if reason else "ready" if not selected or _needs_change(batch, selected, mode, day) else "unchanged"
        rows.append({"batch_id": batch_id, "batch_no": batch.batch_no if batch else None,
            "original": batch.effective_impairment if not reason else None, "status": status, "code": reason,
            "effective_date": (batch.arrived_at.date() if mode == "from_arrival" else day) if status == "ready" else None})
    token = sales_preview.issue(*_signature_inputs(user.id, day, data.impairment_store_ids, mode, versions)) if selected else None
    return {"items": rows, "versions": versions, "impairment_change_mode": mode,
            "store_names": [store["name"] for store in selected], "preview_token": token}


async def _bulk_receipt(db, actor_id, request_key):
    try:
        return await db.get(BatchImpairmentBulkReceipt, (actor_id, request_key))
    except (OperationalError, ProgrammingError) as error:
        args = getattr(error.orig, "args", ())
        if (args and args[0] == 1146) or "no such table: batch_impairment_bulk_receipts" in str(error.orig):
            raise HTTPException(503, detail={"code": "batch_impairment_receipt_schema_required",
                "message": "批量归属回执表尚未准备。"}) from error
        raise


async def bulk_impairment_receipt(db, actor_id, request_key):
    receipt = await _bulk_receipt(db, actor_id, request_key)
    if receipt is None:
        raise HTTPException(404, detail={"code": "batch_impairment_receipt_missing", "message": "本次提交暂未查到回执。"},
                            headers={"Cache-Control": "no-store"})
    return {"items": receipt.items}


def _matching_receipt(receipt, fingerprint):
    if receipt.request_fingerprint != fingerprint:
        raise HTTPException(409, detail={"code": "batch_impairment_request_conflict", "message": "该请求编号已用于其他提交。"})
    return {"items": receipt.items}


def _verify_preview(data, actor_id, day):
    try:
        sales_preview.verify(data.preview_token, *_signature_inputs(
            actor_id, day, data.impairment_store_ids, data.impairment_change_mode, data.versions))
    except HTTPException as error:
        raise HTTPException(error.status_code, detail={"code": "batch_impairment_preview_invalid",
            "message": "批量分配预览已变化或过期，请重新预览。"}) from error


async def confirm_bulk_impairment(db, data, user):
    actor = (user.id, user.username, user.role)
    fingerprint = sales_preview.digest(data.model_dump(exclude={"request_key"}))
    existing = await _bulk_receipt(db, actor[0], data.request_key)
    if existing is not None:
        return _matching_receipt(existing, fingerprint)

    await db.rollback()
    receipt = BatchImpairmentBulkReceipt(actor_id=actor[0], request_key=data.request_key,
                                          request_fingerprint=fingerprint, items=[])
    try:
        # 先在本事务内占用请求键。同键的并发请求等到原事务提交或回滚，再核对回执。
        db.add(receipt)
        try:
            await db.flush()
        except IntegrityError:
            await db.rollback()
            existing = await _bulk_receipt(db, actor[0], data.request_key)
            if existing is not None:
                return _matching_receipt(existing, fingerprint)
            raise
        day = business_today()
        _verify_preview(data, actor[0], day)
        locked_stores = await lock_edit_stores(db, data.versions.keys(), data.impairment_store_ids)
        selected = await validate_stores(db, data.impairment_store_ids)
        batches, layers = await _batches(db, data.versions.keys(), day, locked_stores=locked_stores)
        if day != business_today():
            raise HTTPException(409, detail={"code": "batch_impairment_preview_invalid", "message": "生效日期已变化，请重新预览。"})
        results, changes = [], []
        for batch_id, version in sorted(data.versions.items()):
            batch = batches.get(batch_id)
            reason = _unavailable(batch)
            if reason is None:
                referenced = {*batch.impairment_store_ids, *_fallback_ids(batch),
                              *(s["id"] for r in batch.allocation_rules for s in r.stores)}
                if version != _version(batch) or not referenced.issubset(locked_stores):
                    reason = "batch_impairment_changed"
            if reason:
                status = "conflict"
            elif _needs_change(batch, selected, data.impairment_change_mode, day):
                status = "saved"
                changes.append(batch)
            else:
                status = "unchanged"
            results.append({"batch_id": batch_id, "status": status, "code": reason})
        for batch in changes:
            await save_batch_impairment(db, batch.original, layers.get(batch.id, []), batch.impairment_stores,
                batch.allocation_rules, selected, data.impairment_change_mode, actor, day=day, fallback=batch.default_stores)
        receipt.items = results
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    return {"items": results}
