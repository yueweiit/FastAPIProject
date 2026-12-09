from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from io import BytesIO
import re
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import StreamingResponse
from openpyxl import Workbook
from openpyxl.drawing.image import Image as ExcelImage
from openpyxl.styles import Alignment, Font, PatternFill
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from models import InventoryBatch, Product, User, Sale, SaleCostDetail, Store, BatchChangeLog
from schemas import (BatchCreate, BatchUpdate, BatchVoidRequest, BatchPageResponse, BatchListItemResponse,
                     BatchResponse, BatchChangeLogPageResponse, BatchImpairmentUpdate,
                     BatchImpairmentBulkPreview, BatchImpairmentBulkConfirm, BulkImpairmentRequestKey)
from auth import get_current_user, RequireAdmin, RequireOperator, RequireAnyRole
from services.cost_layers import load_cost_layers, AdjustedBatch
from services.finance_config import financial_controls_enabled
from services.batch_edits import freeze_cost_basis, restate_costs
from services.batch_store_allocations import (AssignedBatch, batch_default_stores, load_batch_store_allocations,
                                              lock_edit_stores, replace_stores, validate_stores, with_batch_default_store)
from services.batch_impairment_history import business_today, load_rules, save_change, initialize_unassigned
from services.batch_impairment_edits import (batch_change_values as _batch_change_values, save_batch_impairment,
                                             preview_bulk_impairment, confirm_bulk_impairment, bulk_impairment_receipt)
from services.inventory_adjustment_ledger import (batch_adjustment_lines, business_now, is_gain_receipt,
    lock_inventory_count_batches, require_after_adjustment)

from services.business_audit import BusinessAuditRoute

router = APIRouter(prefix="/batches", tags=["入库管理"], route_class=BusinessAuditRoute)
BASE_DIR = Path(__file__).parent.parent
MAX_BATCH_MONEY = Decimal("99999999.9999")


def _calc_unit_cost(price, qty, ship, last_mile, other):
    price = Decimal(str(price))
    ship = Decimal(str(ship))
    last_mile = Decimal(str(last_mile))
    other = Decimal(str(other))
    return price + (ship + last_mile + other) / Decimal(qty)


def _resolve_purchase_values(data: BatchCreate, existing_batch: InventoryBatch | None = None):
    quantity = Decimal(data.quantity)
    if "total_amount" in data.model_fields_set and data.total_amount is not None:
        total_amount = Decimal(str(data.total_amount))
        return total_amount / quantity, total_amount

    if "purchase_price" in data.model_fields_set:
        purchase_price = Decimal(str(data.purchase_price))
        return purchase_price, purchase_price * quantity

    if existing_batch is not None and existing_batch.total_amount is not None:
        total_amount = Decimal(str(existing_batch.total_amount))
        return total_amount / quantity, total_amount

    purchase_price = Decimal(str(existing_batch.purchase_price if existing_batch else data.purchase_price))
    return purchase_price, purchase_price * quantity


async def _next_batch_no(db: AsyncSession, prefix: str) -> str:
    result = await db.execute(
        select(InventoryBatch.batch_no).where(InventoryBatch.batch_no.like(f"{prefix}-%"))
    )
    pattern = re.compile(rf"^{re.escape(prefix)}-(\d+)$")
    max_sequence = 0
    for batch_no in result.scalars():
        match = pattern.fullmatch(batch_no)
        if match:
            max_sequence = max(max_sequence, int(match.group(1)))
    return f"{prefix}-{max_sequence + 1:03d}"


async def _locked_batch(db: AsyncSession, batch_id: int) -> InventoryBatch | None:
    """Read a batch after in-flight sales have released its row lock."""
    return await db.scalar(
        select(InventoryBatch)
        .where(InventoryBatch.id == batch_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


@router.post("", response_model=BatchResponse)
async def create_batch(
    data: BatchCreate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(RequireOperator),
):
    """创建入库批次 - admin和operator可操作"""
    product = await db.get(Product, data.product_id)
    if not product:
        raise HTTPException(status_code=404, detail=f"商品不存在: {data.product_id}")
    actor_id = user.id

    purchase_price, total_amount = _resolve_purchase_values(data)
    unit_cost = _calc_unit_cost(purchase_price, data.quantity, data.shipping_cost, data.last_mile_cost, data.other_cost)

    arrived = data.arrived_at or business_now()
    prefix = f"LatinGo{arrived.strftime('%Y%m%d')}"

    for attempt in range(3):
        stores = await validate_stores(db, data.impairment_store_ids, required=False)
        await lock_inventory_count_batches(db, data.product_id)
        await require_after_adjustment(db, data.product_id, arrived)
        batch_no = await _next_batch_no(db, prefix)
        batch = InventoryBatch(
            product_id=data.product_id,
            user_id=actor_id,
            batch_no=batch_no,
            quantity=data.quantity,
            remaining_quantity=data.quantity,
            unit_cost=unit_cost,
            purchase_price=purchase_price,
            dingtalk_order_no=data.dingtalk_order_no or None,
            total_amount=total_amount,
            shipping_cost=data.shipping_cost,
            shipping_cost_no=data.shipping_cost_no or None,
            last_mile_cost=data.last_mile_cost,
            last_mile_cost_no=data.last_mile_cost_no or None,
            other_cost=data.other_cost,
            other_cost_no=data.other_cost_no or None,
            shipping_date=data.shipping_date,
            arrived_at=arrived,
        )
        db.add(batch)
        try:
            await db.flush()
            if stores:
                await replace_stores(db, batch.id, stores)
            history = await initialize_unassigned(db, batch) if not stores else []
            await db.commit()
        except IntegrityError:
            await db.rollback()
            if attempt == 2:
                raise HTTPException(status_code=409, detail="批次号生成冲突，请稍后重试")
            continue
        await db.refresh(batch)
        return AssignedBatch(batch, stores, history)

    raise HTTPException(status_code=409, detail="批次号生成冲突，请稍后重试")


async def _batch_edit_context(db, batch_id, edit_version, *, store_ids=None):
    locked_stores = await lock_edit_stores(db, [batch_id], store_ids) if store_ids is not None else None
    batch = await _locked_batch(db, batch_id)
    if not batch:
        raise HTTPException(status_code=404, detail="批次不存在")
    if batch.voided_at is not None:
        raise HTTPException(status_code=409, detail={"code": "batch_voided", "message": "批次已作废，不能继续编辑。"})

    if edit_version is None:
        raise HTTPException(428, detail={"code": "batch_edit_version_required",
            "message": "缺少批次编辑版本，请刷新页面后重新打开编辑。"})

    layers = (await load_cost_layers(db, {batch_id}, lock=True)).get(batch_id, [])
    stores = (await load_batch_store_allocations(db, {batch_id}, lock=True)).get(batch_id, [])
    history = (await load_rules(db, {batch_id}, lock=True)).get(batch_id, [])
    current = AssignedBatch(AdjustedBatch(batch, layers), stores, history)

    # 行锁内读取当前版本；排队的编辑必须携带打开表单时的版本，不能覆盖中途修改。
    referenced_stores = {store["id"] for store in stores} | {store["id"] for rule in history for store in rule.stores}
    if (edit_version != current.edit_version
        or locked_stores is not None and not referenced_stores.issubset(locked_stores)):
        raise HTTPException(409, detail={"code": "batch_edit_conflict",
            "message": "批次已被其他操作修改，本次未保存。请先保留填写内容，关闭编辑并刷新列表，核对最新数据后重新编辑。"})

    return batch, layers, stores, history, current


@router.put("/{batch_id}", response_model=BatchResponse)
async def update_batch(
    batch_id: int,
    data: BatchUpdate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(RequireOperator),
):
    """编辑共享批次；已售数量保留，受保护成本通过追加差额追溯。"""
    batch, layers, stores, history, current = await _batch_edit_context(db, batch_id, data.edit_version,
        store_ids=data.impairment_store_ids if "impairment_store_ids" in data.model_fields_set else None)

    consumed = batch.quantity - batch.remaining_quantity
    if consumed < 0 or batch.remaining_quantity < 0:
        raise HTTPException(409, detail={"code": "batch_quantity_inconsistent", "message": "批次数量异常，请先核对库存流水。"})
    # 使用当前读，避免销售刚提交而本请求仍读到旧的出库明细快照。
    sales = (await db.execute(select(SaleCostDetail.quantity, Sale.sold_at).join(
        Sale, Sale.id == SaleCostDetail.sale_id).where(SaleCostDetail.batch_id == batch_id)
        .order_by(SaleCostDetail.id).with_for_update())).all()
    adjustments = await batch_adjustment_lines(db, batch_id)
    net_adjustment = sum(line.quantity_delta for line, document in adjustments if not is_gain_receipt(line, document))
    if sum(row.quantity for row in sales) != consumed + net_adjustment:
        raise HTTPException(409, detail={"code": "batch_quantity_inconsistent", "message": "批次余量与出入库及调整明细不一致，请先核对库存流水。"})
    if data.quantity < consumed:
        raise HTTPException(409, detail={"code": "batch_quantity_below_sold", "sold_quantity": consumed,
            "message": f"入库数量不能小于已出库数量（{consumed}）。"})
    arrived = data.arrived_at or batch.arrived_at
    if adjustments and (arrived != batch.arrived_at or data.quantity != batch.quantity):
        raise HTTPException(409, detail={"code": "inventory_adjustment_batch_referenced",
            "message": "该批次已有盘点调整记录，请通过盘点调整单处理数量差异。"})
    if arrived != batch.arrived_at:
        earlier = min(arrived.replace(tzinfo=None), batch.arrived_at.replace(tzinfo=None))
        await require_after_adjustment(db, batch.product_id, earlier)

    before = _batch_change_values(batch, layers, stores, history)
    if "impairment_store_ids" in data.model_fields_set:
        selected = await validate_stores(db, data.impairment_store_ids, existing=[store["id"] for store in stores])
        # 旧表单编辑其他资料会原样提交店铺；没有显式选历史更正时，不清掉日规则。
        if ("impairment_change_mode" in data.model_fields_set
            or [store["id"] for store in selected] != [store["id"] for store in stores]):
            history = await save_change(db, batch, stores, selected, history, data.impairment_change_mode, arrived_at=arrived)
        stores = selected
        await replace_stores(db, batch_id, stores)
    _, total_amount = _resolve_purchase_values(data, batch)
    effective = current.edit_values or {key: getattr(batch, key) for key in (
        "total_amount", "purchase_price", "shipping_cost", "last_mile_cost", "other_cost")}
    if data.total_amount is None and "purchase_price" not in data.model_fields_set:
        total_amount = effective["total_amount"]
        if total_amount is None:
            total_amount = effective["purchase_price"] * batch.quantity
    target = {"purchase": total_amount, "head_shipping": data.shipping_cost,
              "last_mile": data.last_mile_cost, "other": data.other_cost}
    if any(value > MAX_BATCH_MONEY for value in target.values()):
        raise HTTPException(422, detail={"code": "batch_cost_out_of_range",
            "message": "更正后的金额或成本差额超出字段范围，请核对入库数量和金额。"})
    target = {key: value.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP) for key, value in target.items()}
    current_total = effective["total_amount"]
    if current_total is None:
        current_total = effective["purchase_price"] * batch.quantity
    old_target = {"purchase": current_total, "head_shipping": effective["shipping_cost"],
                  "last_mile": effective["last_mile_cost"], "other": effective["other_cost"]}
    changed_categories = {key for key in target if target[key] != old_target[key].quantize(
        Decimal("0.0001"), rounding=ROUND_HALF_UP)}
    if data.quantity != batch.quantity:
        changed_categories = set(target)
    changed = bool(changed_categories)
    protected = consumed > 0 or bool(layers) or batch.cost_basis is not None or bool(adjustments)
    if protected and changed and not financial_controls_enabled():
        raise HTTPException(503, detail={"code": "batch_cost_controls_required",
            "message": "已出库批次修改数量或成本需要先准备财务结构并启用成本追溯功能；单号等资料仍可修改。"})
    if protected and changed and data.cost_edit_mode != "restate":
        raise HTTPException(428, detail={"code": "batch_restatement_mode_required",
            "message": "当前页面或调用方未声明成本追溯编辑模式，请更新后重新打开编辑，避免覆盖已确认成本。"})
    if protected and changed:
        freeze_cost_basis(batch)
    if not protected or changed:
        batch.quantity = data.quantity
        batch.remaining_quantity = data.quantity - consumed
        batch.purchase_price = target["purchase"] / Decimal(data.quantity)
        batch.total_amount = target["purchase"]
        batch.shipping_cost = target["head_shipping"]
        batch.last_mile_cost = target["last_mile"]
        batch.other_cost = target["other"]
        if protected:
            await restate_costs(db, user, batch, layers, target, data.edit_version, changed_categories)
        else:
            batch.unit_cost = _calc_unit_cost(batch.purchase_price, data.quantity,
                batch.shipping_cost, batch.last_mile_cost, batch.other_cost)
            if batch.unit_cost > MAX_BATCH_MONEY:
                raise HTTPException(422, detail={"code": "batch_cost_out_of_range",
                    "message": "更正后的金额或成本差额超出字段范围，请核对入库数量和金额。"})
    if "dingtalk_order_no" in data.model_fields_set:
        batch.dingtalk_order_no = data.dingtalk_order_no or None
    if "shipping_cost_no" in data.model_fields_set:
        batch.shipping_cost_no = data.shipping_cost_no or None
    if "last_mile_cost_no" in data.model_fields_set:
        batch.last_mile_cost_no = data.last_mile_cost_no or None
    if "other_cost_no" in data.model_fields_set:
        batch.other_cost_no = data.other_cost_no or None
    batch.shipping_date = data.shipping_date
    batch.arrived_at = arrived

    # 先读取实际落库精度，再保存日志；两次写入在同一事务内，任何失败均不提交。
    await db.flush()
    # 无字段变化时可能没有UPDATE，仍须当前读，不能让refresh退回认证建立的旧快照。
    await db.refresh(batch, with_for_update=True)
    after_layers = (await load_cost_layers(db, {batch_id}, lock=True)).get(batch_id, [])
    db.add(BatchChangeLog(
        batch_id=batch.id, batch_no=batch.batch_no, action="update",
        actor_id=user.id, actor_username=user.username, actor_role=user.role,
        before_values=before, after_values=_batch_change_values(batch, after_layers, stores, history),
    ))
    response = BatchResponse.model_validate(AssignedBatch(AdjustedBatch(batch, after_layers), stores, history))
    await db.commit()
    return response


@router.put("/{batch_id}/impairment-stores", response_model=BatchResponse)
async def update_batch_impairment_stores(
    batch_id: int, data: BatchImpairmentUpdate,
    db: AsyncSession = Depends(get_db), user: User = Depends(RequireOperator),
):
    """库存页独立维护归属，不接收或改写批次数量、成本和到货日期。"""
    batch, layers, stores, history, _current = await _batch_edit_context(db, batch_id, data.edit_version,
        store_ids=data.impairment_store_ids)
    selected = await validate_stores(db, data.impairment_store_ids, existing=[store["id"] for store in stores])
    history = await save_batch_impairment(db, batch, layers, stores, history, selected, data.impairment_change_mode,
                                          (user.id, user.username, user.role))
    response = BatchResponse.model_validate(AssignedBatch(AdjustedBatch(batch, layers), selected, history))
    await db.commit()
    return response


@router.post("/impairment-stores/bulk-preview")
async def preview_batch_impairment_stores(data: BatchImpairmentBulkPreview, db: AsyncSession = Depends(get_db),
                                           user: User = Depends(RequireOperator)):
    return await preview_bulk_impairment(db, data, user)


@router.post("/impairment-stores/bulk")
async def bulk_update_batch_impairment_stores(data: BatchImpairmentBulkConfirm, db: AsyncSession = Depends(get_db),
                                               user: User = Depends(RequireOperator)):
    return await confirm_bulk_impairment(db, data, user)


@router.get("/impairment-stores/bulk-receipts/{request_key}")
async def get_batch_impairment_bulk_receipt(request_key: BulkImpairmentRequestKey, response: Response,
                                            db: AsyncSession = Depends(get_db), user: User = Depends(RequireOperator)):
    response.headers["Cache-Control"] = "no-store"
    return await bulk_impairment_receipt(db, user.id, request_key)


@router.get("/{batch_id}/logs", response_model=BatchChangeLogPageResponse)
async def list_batch_change_logs(
    batch_id: int,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(RequireAdmin),
):
    """管理员只读兼容接口；页面统一从操作日志查看，历史记录保留。"""
    total = await db.scalar(select(func.count()).select_from(BatchChangeLog).where(
        BatchChangeLog.batch_id == batch_id))
    page = min(page, max(1, (total + page_size - 1) // page_size))
    rows = (await db.execute(select(BatchChangeLog).where(
        BatchChangeLog.batch_id == batch_id
    ).order_by(BatchChangeLog.id.desc()).offset((page - 1) * page_size).limit(page_size))).scalars().all()
    return BatchChangeLogPageResponse(items=rows, total=total, page=page, page_size=page_size)


@router.delete("/{batch_id}", deprecated=True, status_code=410)
async def delete_batch(
    batch_id: int,
    user: User = Depends(RequireOperator),
):
    """旧删除接口已停用；作废必须显式提供原因与当前编辑版本。"""
    raise HTTPException(status_code=410, detail={"code": "batch_delete_retired",
        "message": "直接删除已停用，请刷新页面后使用强制删除并填写作废原因。"})


@router.post("/{batch_id}/void", response_model=BatchResponse)
async def void_batch(
    batch_id: int,
    data: BatchVoidRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(RequireOperator),
):
    """作废错误历史批次，保留销售、成本来源与快照供人工核对。"""
    batch = await _locked_batch(db, batch_id)
    if batch is None:
        raise HTTPException(status_code=404, detail="批次不存在")
    if batch.voided_at is not None:
        raise HTTPException(status_code=409, detail={"code": "batch_voided", "message": "批次已作废。"})
    layers = (await load_cost_layers(db, {batch_id}, lock=True)).get(batch_id, [])
    stores = (await load_batch_store_allocations(db, {batch_id}, lock=True)).get(batch_id, [])
    history = (await load_rules(db, {batch_id}, lock=True)).get(batch_id, [])
    if data.edit_version != AssignedBatch(AdjustedBatch(batch, layers), stores, history).edit_version:
        raise HTTPException(status_code=409, detail={"code": "batch_edit_conflict",
            "message": "批次或成本来源已改变，请刷新后核对再作废。"})
    if await batch_adjustment_lines(db, batch_id):
        raise HTTPException(409, detail={"code": "inventory_adjustment_batch_referenced",
            "message": "该批次关联盘点调整单，请在调整记录中复核和冲销。"})
    await require_after_adjustment(db, batch.product_id, batch.arrived_at)
    before = _batch_change_values(batch, layers, stores, history)
    batch.voided_at = datetime.now(timezone.utc).replace(tzinfo=None)
    batch.voided_by = user.id
    batch.void_reason = data.reason
    # 先按数据库字段精度落库，再将实际保存值用于日志、版本和响应。
    await db.flush()
    await db.refresh(batch, with_for_update=True)
    after = _batch_change_values(batch, layers, stores, history)
    db.add(BatchChangeLog(
        batch_id=batch.id, batch_no=batch.batch_no, action="void",
        actor_id=user.id, actor_username=user.username, actor_role=user.role,
        before_values=before, after_values=after,
    ))
    response = BatchResponse.model_validate(AssignedBatch(AdjustedBatch(batch, layers), stores, history))
    await db.commit()
    return response


@router.get("", response_model=list[BatchListItemResponse] | BatchPageResponse)
async def list_batches(
    product_id: int | None = None,
    batch_id: int | None = Query(default=None, ge=1),
    keyword: str | None = Query(default=None, max_length=255),
    voided_only: bool = False,
    page: int | None = Query(default=None, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(RequireAnyRole),
):
    """列出批次，可按商品名称、SKU 或批次号搜索。"""
    if voided_only and user.role not in {"admin", "operator"}:
        raise HTTPException(status_code=403, detail="只有管理员或运营可查看已作废批次")
    filters = [InventoryBatch.voided_at.is_not(None) if voided_only else InventoryBatch.voided_at.is_(None)]
    joins_product = False
    if product_id:
        filters.append(InventoryBatch.product_id == product_id)
    if batch_id is not None:
        filters.append(InventoryBatch.id == batch_id)
    if keyword and keyword.strip():
        pattern = f"%{keyword.strip()}%"
        joins_product = True
        filters.append(or_(
            Product.name.ilike(pattern),
            Product.sku.ilike(pattern),
            InventoryBatch.batch_no.ilike(pattern),
        ))

    stmt = with_batch_default_store(select(InventoryBatch))
    count_stmt = select(func.count()).select_from(InventoryBatch)
    if joins_product:
        stmt = stmt.join(Product, Product.id == InventoryBatch.product_id)
        count_stmt = count_stmt.join(Product)
    if filters:
        stmt = stmt.where(*filters)
        count_stmt = count_stmt.where(*filters)
    stmt = stmt.order_by(InventoryBatch.arrived_at.desc(), InventoryBatch.id.desc())
    if page is not None:
        total = (await db.execute(count_stmt)).scalar_one()
        page = min(page, max(1, (total + page_size - 1) // page_size))
        stmt = stmt.offset((page - 1) * page_size).limit(page_size)
    rows = (await db.execute(stmt)).all()
    batch_ids = {row[0].id for row in rows}
    cost_layers = await load_cost_layers(db, batch_ids)
    assignments = await load_batch_store_allocations(db, batch_ids)
    history = await load_rules(db, batch_ids)
    ownership_date = business_today()
    batches = []
    for row in rows:
        batch = row[0]
        if cost_layers:
            batch = AdjustedBatch(batch, cost_layers.get(batch.id, []))
        batches.append(AssignedBatch(batch, assignments.get(batch.id, []), history.get(batch.id, []),
                                     batch_default_stores(row), ownership_date=ownership_date))
    if page is None:
        return batches
    return BatchPageResponse(items=batches, total=total, page=page, page_size=page_size)


@router.get("/export")
async def export_batches(
    batch_ids: list[int] | None = Query(default=None, description="要导出的批次 ID，可重复传入"),
    product_id: int | None = Query(default=None),
    keyword: str | None = Query(default=None, max_length=255),
    voided_only: bool = False,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(RequireAnyRole),
):
    """导出一个或多个批次为 Excel，并嵌入商品图片。"""
    if voided_only and user.role not in {"admin", "operator"}:
        raise HTTPException(status_code=403, detail="只有管理员或运营可导出已作废批次")
    stmt = select(InventoryBatch)
    if batch_ids:
        stmt = stmt.where(InventoryBatch.id.in_(batch_ids))
        if user.role not in {"admin", "operator"}:
            stmt = stmt.where(InventoryBatch.voided_at.is_(None))
    else:
        stmt = stmt.where(InventoryBatch.voided_at.is_not(None) if voided_only else InventoryBatch.voided_at.is_(None))
        if product_id:
            stmt = stmt.where(InventoryBatch.product_id == product_id)
        if keyword and keyword.strip():
            pattern = f"%{keyword.strip()}%"
            stmt = stmt.join(Product).where(or_(
                Product.name.ilike(pattern),
                Product.sku.ilike(pattern),
                InventoryBatch.batch_no.ilike(pattern),
            ))
    stmt = stmt.order_by(InventoryBatch.arrived_at.desc(), InventoryBatch.id.desc())
    result = await db.execute(stmt)
    batches = list(result.scalars().all())
    if not batches:
        raise HTTPException(status_code=404, detail="没有可导出的批次")

    cost_layers = await load_cost_layers(db, {batch.id for batch in batches})
    if cost_layers:
        batches = [AdjustedBatch(batch, cost_layers.get(batch.id, [])) for batch in batches]

    product_ids = {batch.product_id for batch in batches}
    assignments = await load_batch_store_allocations(db, {batch.id for batch in batches})
    products_result = await db.execute(select(Product).where(Product.id.in_(product_ids)))
    products = {product.id: product for product in products_result.scalars().all()}

    # 本列展示创建人当前绑定；跌价归属单列，不能推断批次独占库存。
    owner_ids = {batch.user_id for batch in batches if batch.user_id is not None}
    store_names = {}
    if owner_ids:
        owner_rows = await db.execute(select(User.id, Store.name).outerjoin(
            Store, Store.id == User.store_id).where(User.id.in_(owner_ids)))
        store_names = {owner_id: name for owner_id, name in owner_rows.all()}

    # All ORM rows and cost layers are materialized; file/image generation may
    # take much longer than the queries, so release the read connection now.
    await db.commit()

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "批次数据"
    headers = [
        "图片", "批次ID", "商品名称", "SKU", "批次号", "钉钉单号", "入库数", "剩余数",
        "采购价", "总金额", "头程运费", "头程运费钉钉单号", "尾程派送", "尾程派送费钉钉单号",
        "其他成本", "其他成本钉钉单号", "单件成本", "头程发货时间", "入库时间", "创建时间", "创建人ID", "店铺（创建人当前绑定）",
        "作废时间（UTC）", "作废原因", "跌价归属店铺（均分）",
    ]
    sheet.append(headers)
    header_fill = PatternFill("solid", fgColor="5B9BD5")
    for cell in sheet[1]:
        cell.fill = header_fill
        cell.font = Font(bold=True, color="FFFFFF")
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    sheet.freeze_panes = "A2"

    for row_index, batch in enumerate(batches, start=2):
        product = products.get(batch.product_id)
        costs = batch.edit_values if isinstance(batch, AdjustedBatch) and batch.edit_values else {
            key: getattr(batch, key) for key in ("purchase_price", "total_amount", "shipping_cost", "last_mile_cost", "other_cost")}
        sheet.append([
            "", batch.id, product.name if product else "", product.sku if product else "", batch.batch_no,
            batch.dingtalk_order_no or "", batch.quantity, batch.remaining_quantity, costs["purchase_price"],
            costs["total_amount"], costs["shipping_cost"], batch.shipping_cost_no or "", costs["last_mile_cost"],
            batch.last_mile_cost_no or "", costs["other_cost"], batch.other_cost_no or "", batch.unit_cost,
            batch.shipping_date, batch.arrived_at, batch.created_at, batch.user_id,
            store_names.get(batch.user_id) or "未关联店铺", batch.voided_at, batch.void_reason or "",
            " / ".join(store["name"] for store in assignments.get(batch.id, [])) or "未指定（沿用原归属）",
        ])
        store_column = headers.index("店铺（创建人当前绑定）") + 1
        sheet.cell(row_index, store_column).data_type = "s"
        sheet.cell(row_index, store_column).number_format = "@"
        sheet.cell(row_index, len(headers)).data_type = "s"
        sheet.cell(row_index, len(headers)).number_format = "@"
        sheet.cell(row_index, len(headers) - 1).data_type = "s"
        sheet.cell(row_index, len(headers) - 1).number_format = "@"
        image_path = None
        if product and product.image:
            candidate = (BASE_DIR / product.image.lstrip("/")).resolve()
            uploads_root = (BASE_DIR / "uploads").resolve()
            if candidate.is_file() and uploads_root in candidate.parents:
                image_path = candidate
        if image_path:
            try:
                image = ExcelImage(str(image_path))
                max_size = 72
                scale = min(max_size / image.width, max_size / image.height, 1)
                image.width = max(1, int(image.width * scale))
                image.height = max(1, int(image.height * scale))
                sheet.add_image(image, f"A{row_index}")
                sheet.row_dimensions[row_index].height = 60
            except (OSError, ValueError, TypeError):
                pass

    for row in sheet.iter_rows(min_row=2, max_row=sheet.max_row):
        for cell in row:
            cell.alignment = Alignment(vertical="center", wrap_text=True)
    for column in ("I", "J", "K", "M", "O", "Q"):
        for cell in sheet[column][1:]:
            cell.number_format = '¥#,##0.0000'
    for column in ("R", "S", "T"):
        for cell in sheet[column][1:]:
            cell.number_format = "yyyy-mm-dd hh:mm"
    for column, width in {
        "A": 12, "B": 10, "C": 22, "D": 14, "E": 24, "F": 25, "G": 10, "H": 10,
        "I": 13, "J": 13, "K": 13, "L": 20, "M": 13, "N": 22, "O": 13, "P": 20,
        "Q": 13, "R": 20, "S": 20, "T": 20, "U": 12, "V": 30,
    }.items():
        sheet.column_dimensions[column].width = width
    sheet.auto_filter.ref = sheet.dimensions

    output = BytesIO()
    workbook.save(output)
    output.seek(0)
    filename = f"batch_export_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    return StreamingResponse(
        output,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
