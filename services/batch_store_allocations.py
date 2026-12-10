"""批次跌价归属：手工选择、整体更正、按金额均分；不参与FIFO扣库。"""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, localcontext
from hashlib import sha256
import json

from fastapi import HTTPException
from sqlalchemy import delete, select

from models import BatchImpairmentStore, BatchImpairmentRule, BatchImpairmentRuleStore, InventoryBatch, Store, User
from services.batch_impairment_history import load_effective_rules, rule_at, rule_segments


async def load_batch_store_allocations(db, batch_ids, *, lock=False, locked_stores=None):
    if not batch_ids:
        return {}
    if lock:
        # 只锁关联行；若连Store一起锁，互换两个批次的店铺时会产生反向锁序。
        pairs = (await db.execute(select(BatchImpairmentStore.batch_id, BatchImpairmentStore.store_id)
            .where(BatchImpairmentStore.batch_id.in_(batch_ids))
            .order_by(BatchImpairmentStore.batch_id, BatchImpairmentStore.store_id).with_for_update())).all()
        ids = {store_id for _batch, store_id in pairs}
        if locked_stores is None:
            stores = {s.id: {"id": s.id, "name": s.name, "is_active": s.is_active}
                      for s in (await db.execute(select(Store).where(Store.id.in_(ids)))).scalars().all()} if ids else {}
        else:
            stores = {sid: locked_stores.get(sid, {"id": sid, "name": "", "is_active": False}) for sid in ids}
        result = defaultdict(list)
        for batch_id, store_id in pairs:
            result[batch_id].append(stores[store_id])
        return dict(result)
    return await _read_batch_store_allocations(db, BatchImpairmentStore.batch_id.in_(batch_ids))


async def _read_batch_store_allocations(db, condition):
    stmt = select(BatchImpairmentStore.batch_id, Store.id, Store.name, Store.is_active).join(
        Store, Store.id == BatchImpairmentStore.store_id).where(condition).order_by(BatchImpairmentStore.batch_id, Store.id)
    result = defaultdict(list)
    for batch_id, store_id, name, active in (await db.execute(stmt)).all():
        result[batch_id].append({"id": store_id, "name": name, "is_active": active})
    return dict(result)


def with_batch_default_store(statement):
    return (statement.add_columns(Store.id.label("default_store_id"), Store.name.label("default_store_name"))
        .outerjoin(User, User.id == InventoryBatch.user_id)
        .outerjoin(Store, Store.id == User.store_id))


def batch_default_stores(row):
    if row.default_store_id is None:
        return []
    return [{"id": row.default_store_id, "name": row.default_store_name}]


def require_store_selection(stores):
    if not stores:
        raise HTTPException(422, detail={"code": "batch_impairment_store_required",
            "message": "请至少选择一家跌价归属店铺后再保存。"})


async def load_stores_by_id(db, ids, *, lock):
    if not ids:
        return {}
    stmt = select(Store).where(Store.id.in_(sorted(set(ids)))).order_by(Store.id).execution_options(populate_existing=True)
    stores = (await db.execute(stmt.with_for_update(read=True) if lock else stmt)).scalars().all()
    return {store.id: store for store in stores}


def validate_selected_stores(stores_by_id, ids, *, existing=()):
    ids = sorted(set(ids))
    stores = [stores_by_id[store_id] for store_id in ids if store_id in stores_by_id]
    if len(stores) != len(ids) or any(not store.is_active and store.id not in existing for store in stores):
        raise HTTPException(422, detail={"code": "batch_impairment_store_invalid", "message": "请选择存在且启用的跌价归属店铺。"})
    return [{"id": store.id, "name": store.name, "is_active": store.is_active} for store in stores]


async def validate_stores(db, ids, *, existing=(), required=True, lock=True):
    ids = sorted(set(ids))
    if required:
        require_store_selection(ids)
    stores_by_id = await load_stores_by_id(db, ids, lock=lock)
    return validate_selected_stores(stores_by_id, ids, existing=existing)


async def lock_edit_stores(db, batch_ids, requested_ids):
    """批次归属重写前先锁涉及店铺，避免批次→Store与销售导入反向。

    包含日规则重写涉及的旧店铺及无规则旧批次的创建人回退店铺。
    这里只发现范围；调用方在批次当前读后还须检查版本及锁覆盖范围。
    """
    ids = set(requested_ids)
    ids.update((await db.execute(select(BatchImpairmentStore.store_id).where(
        BatchImpairmentStore.batch_id.in_(batch_ids)))).scalars().all())
    ids.update((await db.execute(select(BatchImpairmentRuleStore.store_id).join(
        BatchImpairmentRule, BatchImpairmentRule.id == BatchImpairmentRuleStore.rule_id).where(
        BatchImpairmentRule.batch_id.in_(batch_ids)))).scalars().all())
    ids.update((await db.execute(select(User.store_id).join(InventoryBatch, InventoryBatch.user_id == User.id).where(
        InventoryBatch.id.in_(batch_ids), User.store_id.is_not(None)))).scalars().all())
    if not ids:
        return {}
    rows = (await db.execute(select(Store.id, Store.name, Store.is_active).where(Store.id.in_(sorted(ids)))
        .order_by(Store.id).with_for_update(read=True))).all()
    return {store_id: {"id": store_id, "name": name, "is_active": active} for store_id, name, active in rows}


async def replace_stores(db, batch_id, stores):
    # 调用方已锁定批次；与批次资料、日志同事务提交。遗漏字段不调用本函数。
    await db.execute(delete(BatchImpairmentStore).where(BatchImpairmentStore.batch_id == batch_id))
    for store in stores:
        db.add(BatchImpairmentStore(batch_id=batch_id, store_id=store["id"]))
    await db.flush()
    from services.cost_layers import invalidate_finance_cache
    if isinstance(getattr(db, "info", None), dict):
        invalidate_finance_cache(db)


class AssignedBatch:
    def __init__(self, batch, stores=(), rules=(), default_stores=(), *, ownership_date: date | None = None):
        self.original = batch
        self.impairment_stores = list(stores)
        self.impairment_store_ids = [store["id"] for store in stores]
        self.impairment_store_names = [store["name"] for store in stores]
        self.allocation_rules = list(rules)
        self.default_stores = list(default_stores)
        self._ownership_date = ownership_date

    @property
    def effective_impairment(self):
        if self._ownership_date is None:
            return None
        rule = rule_at(self, self._ownership_date)
        return {"status": rule.status, "store_names": rule.store_names}

    @property
    def impairment_store_history(self):
        return [{"effective_date": r.effective_date, "store_ids": [s["id"] for s in r.stores],
                 "store_names": [s["name"] for s in r.stores], "is_explicit": r.is_explicit}
                for r in self.allocation_rules]

    @property
    def edit_version(self):
        base = self.original.edit_version
        if self.impairment_store_ids:
            base = sha256(f"{base}:impairment:{','.join(map(str, self.impairment_store_ids))}".encode()).hexdigest()
        if self.allocation_rules:
            value = [(r.effective_date.isoformat(), r.is_explicit, [s["id"] for s in r.stores])
                     for r in self.allocation_rules]
            base = sha256(f"{base}:history:{json.dumps(value)}".encode()).hexdigest()
        return base

    def __getattr__(self, key):
        return getattr(self.original, key)


async def load_impairment_groups(db, product_ids, as_of: date):
    """按店铺组合汇总当前页商品的未作废批次，包括已售完批次。"""
    if not product_ids:
        return {}
    batch_scope = select(InventoryBatch.id).where(
        InventoryBatch.product_id.in_(product_ids), InventoryBatch.voided_at.is_(None))
    statement = with_batch_default_store(batch_scope.add_columns(InventoryBatch.product_id))
    rows = (await db.execute(statement)).all()
    if not rows:
        return {}
    rules = await load_effective_rules(db, batch_scope, as_of)
    # 旧手工关系只在没有日规则时使用；通过商品页限定范围，无需传回全部批次 ID。
    has_history = select(BatchImpairmentRule.id).where(BatchImpairmentRule.batch_id == InventoryBatch.id).exists()
    assignments = await _read_batch_store_allocations(db, BatchImpairmentStore.batch_id.in_(batch_scope.where(~has_history)))

    grouped = defaultdict(dict)
    for row in rows:
        batch = AssignedBatch(row, assignments.get(row.id, []), rules.get(row.id, []), batch_default_stores(row))
        rule = rule_at(batch, as_of)
        key = (rule.status, tuple(store["id"] for store in rule.stores))
        group = grouped[row.product_id].setdefault(key, {
            "status": rule.status, "store_names": rule.store_names, "batch_count": 0,
        })
        group["batch_count"] += 1
    return {product: [groups[key] for key in sorted(groups)] for product, groups in grouped.items()}


def allocated_amount(amount, stores, store_id, *, quantum=Decimal("0.01")):
    """按固定精度均分，余下最小金额单位从末ID依次分配；未知不补0。"""
    ids = sorted({store["id"] for store in stores})
    if store_id not in ids:
        return Decimal(0)
    if amount is None:
        return None
    if len(ids) == 1:
        return amount
    # 每增加一个最小单位，只增加一家份额，不重新集中尾差导致其他份额下降。
    # 批次调用使用覆盖成本/日比例的固定精度，金额均为该精度的整数倍。
    with localcontext() as context:
        parts = amount.as_tuple()
        context.prec = max(context.prec, len(parts.digits)
                           + max(0, parts.exponent - quantum.as_tuple().exponent) + 3)
        units, remainder = divmod(amount.copy_abs(), quantum)
        average, extra = divmod(int(units), len(ids))
        rank = ids.index(store_id)
        share = (average + (rank >= len(ids) - extra)) * quantum
        # 不足一个单位的部分留给下一家，跨过精度边界时原有份额也不减少。
        if rank == len(ids) - extra - 1:
            share += remainder
        return share.copy_sign(amount)


def allocated_batch_amount(amount, batch, store_id, *, stores=None):
    # 当前比例按整数数量层递增1%或0.5%，成本小数位再留3位即可完整表示。
    # 库存成本和准备共用此精度，避免小额成本先截至分位而准备仍有小数。
    quantum = Decimal(1).scaleb(min(-2, batch.unit_cost.as_tuple().exponent - 3))
    return allocated_amount(amount, batch.impairment_stores if stores is None else stores, store_id, quantum=quantum)


def _segment_start(batch, rule):
    return rule.effective_date if batch.allocation_rules and rule != batch.allocation_rules[0] else date.min


def _opening_units(replay, batch, rule):
    start = _segment_start(batch, rule)
    if start == date.min:
        return Decimal(0)
    balance = replay.balances.get(start - timedelta(days=1), {}).get(batch.id)
    if balance is not None:
        return balance.impairment_units
    accrued = replay.accrued_units(batch.id, date.min, start)
    written = replay.written_off_units(batch.id, date.min, start)
    counted = replay.adjustment_units(batch.id, date.min, start)
    return None if None in (accrued, written, counted) else accrued - written - counted


def _ambiguous_writeoff(replay, batch, store_id, start, end, *, separate_unassigned=False):
    if all(rule.is_explicit for _a, _b, rule in rule_segments(batch, start, end)):
        return False
    for item in replay.writeoffs_by_batch.get(batch.id, []):
        sale = item.sale
        if sale.batch_id != batch.id or not start <= sale.sold_at.date() < end:
            continue
        rule = rule_at(batch, sale.sold_at.date())
        if rule.is_explicit or item.units == 0:
            continue
        owner = rule.stores[0]["id"] if rule.stores else None
        if owner is None and separate_unassigned:
            continue
        if owner != sale.store_id and store_id in (owner, sale.store_id):
            return True
    return False


def allocated_provision_period(replay, batch, store_id, start, end, *, writeoff=False, explicit_only=False,
                               separate_unassigned=False):
    """分摊累计值后取期间差，避免本月/上月/YTD各自舍入造成尾差不勾稽。"""
    totals = replay.written_off_units if writeoff else replay.accrued_units
    if writeoff and not explicit_only and _ambiguous_writeoff(
        replay, batch, store_id, start, end, separate_unassigned=separate_unassigned,
    ):
        return None
    values = []
    for left, right, rule in rule_segments(batch, start, end):
        if explicit_only and not rule.is_explicit:
            continue
        share = lambda value: allocated_batch_amount(value, batch, store_id, stores=rule.stores)
        units = totals(batch.id, left, right)
        if units is None:
            values.append(share(None))
            continue
        baseline = _segment_start(batch, rule)
        before, after = totals(batch.id, baseline, left), totals(batch.id, baseline, right)
        opening = Decimal(0) if writeoff else _opening_units(replay, batch, rule)
        if before is None or after is None or opening is None:
            values.append(share(batch.unit_cost * units))
        else:
            values.append(share(batch.unit_cost * (opening + after))
                          - share(batch.unit_cost * (opening + before)))
    return None if None in values else sum(values, Decimal(0))


def unassigned_provision_amounts(replay, batch, start, end):
    """汇总没有生效店铺的期间计提和转销，保留未知金额及原始精度。"""
    periods = [(left, right) for left, right, rule in rule_segments(batch, start, end)
               if not rule.stores]

    def amount_for(units_between):
        total = Decimal(0)
        for left, right in periods:
            units = units_between(batch.id, left, right)
            if units is None:
                return None
            total += batch.unit_cost * units
        return total

    return amount_for(replay.accrued_units), amount_for(replay.written_off_units)


def allocated_count_provision_period(replay, batch, store_id, start, end):
    """从合计准备转出中分离盘点份额，与销售转销和期末余额使用同一累计分摊。"""
    total = Decimal(0)
    for left, right, rule in rule_segments(batch, start, end):
        if store_id not in {store["id"] for store in rule.stores}:
            continue
        baseline = _segment_start(batch, rule)
        share = lambda units: allocated_batch_amount(batch.unit_cost * units, batch, store_id, stores=rule.stores)
        written_before = replay.written_off_units(batch.id, baseline, left)
        written_after = replay.written_off_units(batch.id, baseline, right)
        count_before = replay.adjustment_units(batch.id, baseline, left)
        count_after = replay.adjustment_units(batch.id, baseline, right)
        if None in (written_before, written_after, count_before, count_after):
            segment = replay.adjustment_units(batch.id, left, right)
            if segment is None:
                return None
            total += share(segment)
        else:
            total += (share(written_after + count_after) - share(written_after)
                      - share(written_before + count_before) + share(written_before))
    return total


def allocated_provision_balance(replay, batch, store_id, day, units):
    rule = rule_at(batch, day)
    share = lambda value: allocated_batch_amount(value, batch, store_id, stores=rule.stores)
    if units is None:
        return share(None)
    end = day + timedelta(days=1)
    start = _segment_start(batch, rule)
    accrued = replay.accrued_units(batch.id, start, end)
    written = replay.written_off_units(batch.id, start, end)
    counted = replay.adjustment_units(batch.id, start, end)
    opening = _opening_units(replay, batch, rule)
    if None in (accrued, written, counted, opening):
        return share(batch.unit_cost * units)
    return share(batch.unit_cost * (opening + accrued)) - share(batch.unit_cost * (written + counted))


def allocated_provision_transfers(replay, batch, store_id, start, end):
    """变更日开始前转移尚未转销的准备，不进入计提费用或销售转销。"""
    incoming, outgoing = [], []
    for rule in batch.allocation_rules[1:]:
        day = rule.effective_date
        if not start <= day < end:
            continue
        previous = rule_at(batch, day - timedelta(days=1))
        ids = sorted({s["id"] for s in previous.stores + rule.stores})
        if store_id is not None and store_id not in ids:
            continue
        units = _opening_units(replay, batch, rule)
        if units is None or (units != 0 and (not previous.stores or not rule.stores)):
            return None, None
        for owner in ids if store_id is None else [store_id]:
            before = allocated_provision_balance(replay, batch, owner, day - timedelta(days=1), units)
            after = allocated_batch_amount(batch.unit_cost * units, batch, owner, stores=rule.stores)
            delta = after - before
            incoming.append(max(delta, Decimal(0)))
            outgoing.append(max(-delta, Decimal(0)))
    return sum(incoming, Decimal(0)), sum(outgoing, Decimal(0))
