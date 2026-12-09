"""按实际持有期间重建新增准备、销售转销及截止日余额；不读写数据库。"""

from bisect import bisect_left
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from decimal import Decimal

from services.inventory_impairment import (
    ImpairmentRule, InventoryLayer, MAX_IMPAIRMENT_RATE,
    daily_impairment_rate, effective_product_type, protected_stock_quantity,
)

ZERO = Decimal("0")


@dataclass(frozen=True)
class ProvisionSale:
    detail_id: int
    sale_id: int
    batch_id: int
    sold_at: datetime
    quantity: int
    store_id: int | None = None
    is_opening_deduction: bool = False


@dataclass(frozen=True)
class ProvisionAdjustment:
    adjustment_id: int
    batch_id: int
    occurred_at: datetime
    quantity_delta: int
    reversal_of_id: int | None = None
    sale_detail_watermark: int | None = None


@dataclass(frozen=True)
class ProvisionBalance:
    quantity: int
    provision_quantity: int | None
    rate: Decimal | None
    impairment_units: Decimal | None
    period_impairment_units: Decimal | None = ZERO


@dataclass(frozen=True)
class ProvisionAccrual:
    batch_id: int
    day: date
    units: Decimal | None


@dataclass(frozen=True)
class ProvisionWriteoff:
    sale: ProvisionSale
    units: Decimal | None


@dataclass(frozen=True)
class ProvisionAdjustmentRelease:
    adjustment: ProvisionAdjustment
    units: Decimal | None  # 盘亏转出为正，盘亏冲回原准备为负。


@dataclass(frozen=True)
class _PeriodTotals:
    days: tuple[date, ...]
    totals: tuple[Decimal, ...]
    unknown_counts: tuple[int, ...]

    def total(self, start: date, end: date) -> Decimal | None:
        if start >= end:
            return ZERO
        left, right = bisect_left(self.days, start), bisect_left(self.days, end)
        if self.unknown_counts[right] != self.unknown_counts[left]:
            return None
        return self.totals[right] - self.totals[left]


def _build_period_totals(events: Iterable[tuple[int, date, Decimal | None]]) -> dict[int, _PeriodTotals]:
    """按批次/日期汇总并建立前缀和；未知次数独立累计，不能把未知金额当0。"""
    grouped: defaultdict[int, dict[date, Decimal | None]] = defaultdict(dict)
    for batch_id, day, units in events:
        previous = grouped[batch_id].get(day, ZERO)
        grouped[batch_id][day] = None if previous is None or units is None else previous + units
    indexes = {}
    for batch_id, daily in grouped.items():
        days = tuple(sorted(daily))
        totals, unknown_counts = [ZERO], [0]
        for day in days:
            units = daily[day]
            totals.append(totals[-1] + (units if units is not None else ZERO))
            unknown_counts.append(unknown_counts[-1] + (units is None))
        indexes[batch_id] = _PeriodTotals(days, tuple(totals), tuple(unknown_counts))
    return indexes


@dataclass
class ProvisionReplay:
    balances: dict[date, dict[int, ProvisionBalance]]
    accruals: list[ProvisionAccrual]
    writeoffs: list[ProvisionWriteoff]
    notes: dict[int, str]
    product_types: dict[int, str] = field(default_factory=dict)
    adjustment_releases: list[ProvisionAdjustmentRelease] = field(default_factory=list)
    _accrual_totals: dict[int, _PeriodTotals] = field(init=False, repr=False, compare=False)
    _writeoff_totals: dict[int, _PeriodTotals] = field(init=False, repr=False, compare=False)
    _adjustment_totals: dict[int, _PeriodTotals] = field(init=False, repr=False, compare=False)
    writeoffs_by_batch: dict[int, list[ProvisionWriteoff]] = field(init=False, repr=False, compare=False)

    def __post_init__(self):
        # 回放完成后供报表只读复用，逐批期间查询不再遍历全局流水。
        self._accrual_totals = _build_period_totals(
            (item.batch_id, item.day, item.units) for item in self.accruals
        )
        self._writeoff_totals = _build_period_totals(
            (item.sale.batch_id, item.sale.sold_at.date(), item.units) for item in self.writeoffs
        )
        self._adjustment_totals = _build_period_totals((item.adjustment.batch_id,
            item.adjustment.occurred_at.date(), item.units) for item in self.adjustment_releases)
        self.writeoffs_by_batch = defaultdict(list)
        for item in self.writeoffs:
            self.writeoffs_by_batch[item.sale.batch_id].append(item)

    def accrued_units(self, batch_id: int, start: date, end: date) -> Decimal | None:
        writeoffs = self._writeoff_totals.get(batch_id)
        if writeoffs is not None and writeoffs.total(start, end) is None:
            return None
        accruals = self._accrual_totals.get(batch_id)
        return accruals.total(start, end) if accruals is not None else ZERO

    def written_off_units(self, batch_id: int, start: date, end: date) -> Decimal | None:
        writeoffs = self._writeoff_totals.get(batch_id)
        return writeoffs.total(start, end) if writeoffs is not None else ZERO

    def adjustment_units(self, batch_id: int, start: date, end: date) -> Decimal | None:
        totals = self._adjustment_totals.get(batch_id)
        return totals.total(start, end) if totals is not None else ZERO


@dataclass(frozen=True)
class _Part:
    quantity: int
    rate: Decimal = ZERO
    period_rate: Decimal = ZERO
    start: int = 0


def _merge(parts: list[_Part]) -> list[_Part]:
    merged: list[_Part] = []
    for part in parts:
        if not part.quantity:
            continue
        if (merged and merged[-1].start + merged[-1].quantity == part.start
                and (merged[-1].rate, merged[-1].period_rate) == (part.rate, part.period_rate)):
            previous = merged.pop()
            merged.append(replace(previous, quantity=previous.quantity + part.quantity))
        else:
            merged.append(part)
    return merged


def _take_parts(parts, quantity):
    taken, leftover = [], []
    for part in parts:
        size = min(quantity, part.quantity)
        quantity -= size
        if size:
            taken.append(replace(part, quantity=size))
        if part.quantity > size:
            leftover.append(replace(part, quantity=part.quantity - size, start=part.start + size))
    return taken, leftover


def replay_inventory_provisions(
    original_layers: list[InventoryLayer], sales: list[ProvisionSale], as_of: date,
    *, balance_dates: list[date] | None = None, batch_balance_dates: dict[int, list[date]] | None = None,
    adjustments: Iterable[ProvisionAdjustment] = (),
) -> ProvisionReplay:
    """入库日0天；按日先增提再出库，批内按整数数量层FIFO转销。

    安全库存保护最新批次、批内靠后的数量层。各层保留已经形成的比例，
    只有当天未保护部分增加比例。日期/数量异常传播未知金额，不修改事实。
    """
    requested = {day for day in (balance_dates or []) if day <= as_of} | {as_of}
    partial_dates = defaultdict(set)
    for batch_id, dates in (batch_balance_dates or {}).items():
        for day in dates:
            if day <= as_of:
                partial_dates[day].add(batch_id)
    month_start = as_of.replace(day=1)
    notes: defaultdict[int, set[str]] = defaultdict(set)
    invalid_from: dict[int, date] = {}
    # 经明确确认的期初扣减已消耗实物，保留原凭据，但不是销售/准备转销。
    # 基线随真实入库生效，不把8月1日占位日期当作实际销售日期。
    opening = defaultdict(int)
    invalid_opening = set()
    for sale in sales:
        if sale.is_opening_deduction and sale.sold_at.date() <= as_of:
            opening[sale.batch_id] += sale.quantity
            if sale.quantity <= 0:
                invalid_opening.add(sale.batch_id)
    adjusted_layers = []
    for layer in original_layers:
        deducted = opening[layer.batch_id]
        if deducted or layer.batch_id in invalid_opening:
            notes[layer.batch_id].add(f"经确认的期初扣减{deducted}件，保留原记录及成本，不计销售转销")
        if deducted < 0 or deducted > layer.quantity or layer.batch_id in invalid_opening:
            raise ValueError(f"opening_deduction_quantity_invalid:{layer.batch_id}")
        adjusted_layers.append(replace(layer, quantity=layer.quantity - deducted))
    original_layers = adjusted_layers
    layers = {layer.batch_id: layer for layer in original_layers}
    invalid_sale_days: set[tuple[int, date]] = set()
    by_product: defaultdict[int, list[InventoryLayer]] = defaultdict(list)
    for layer in original_layers:
        by_product[layer.product_id].append(layer)
    movements = [(sale.sold_at, sale.batch_id, sale.detail_id, 0, sale.sale_id, sale) for sale in sales
                 if not sale.is_opening_deduction and sale.sold_at.date() <= as_of and sale.batch_id in layers]
    # 同批同秒先回放过账时已存在的销售，再回放调整和之后写入的销售。旧单沿用销售优先。
    movements.extend((item.occurred_at, item.batch_id,
                      item.sale_detail_watermark if item.sale_detail_watermark is not None else float("inf"),
                      1, item.adjustment_id, item) for item in adjustments
                     if item.occurred_at.date() <= as_of and item.batch_id in layers)
    movements.sort(key=lambda event: event[:-1])
    totals: defaultdict[int, int] = defaultdict(int)
    adjustment_quantities = {}
    by_day = defaultdict(list)
    for at, _batch_id, _watermark, is_adjustment, _id, event in movements:
        day = at.date()
        layer = layers[event.batch_id]
        by_day[day].append(event)
        if is_adjustment:
            delta = event.quantity_delta
            expected = adjustment_quantities.get((event.reversal_of_id, event.batch_id))
            bad_reversal = delta >= 0 and expected != -delta
            adjustment_quantities[(event.adjustment_id, event.batch_id)] = delta
            totals[event.batch_id] -= delta
            reason = ("盘点调整数量或日期异常，准备金额待核对" if bad_reversal or day < layer.arrived_at
                      or not 0 <= totals[event.batch_id] <= layer.quantity else "")
        else:
            totals[event.batch_id] += event.quantity
            reason = ("销售日期早于批次入库日期，准备金额待核对" if day < layer.arrived_at
                      else "FIFO出库数量异常，准备金额待核对"
                      if event.quantity <= 0 or totals[event.batch_id] > layer.quantity else "")
        if reason:
            invalid_sale_days.add((layer.batch_id, day))
            invalid_from[layer.batch_id] = min(invalid_from.get(layer.batch_id, day), day)
            notes[layer.batch_id].add(reason)
    # 直接异常影响数量可信度；被共享安全库存影响的准备未知，不是新的数量异常源。
    source_invalid_from = invalid_from.copy()

    rules_by_product: dict[int, list[ImpairmentRule]] = {}
    for product_id, group in by_product.items():
        earliest = min(layer.arrived_at for layer in group)
        rules = sorted(
            {rule.effective_date: rule for layer in group for rule in layer.rules
             if rule.effective_date <= as_of}.values(), key=lambda rule: rule.effective_date,
        )
        if not rules:
            rules = [ImpairmentRule(group[0].product_type, group[0].safe_stock_quantity, earliest)]
            message = "历史规则缺失，按当前配置推定，历史待核对"
        elif rules[0].effective_date > earliest:
            rules.insert(0, ImpairmentRule(rules[0].product_type, rules[0].safe_stock_quantity, earliest))
            message = "首条规则晚于入库，按首条已知规则向前推定，历史待核对"
        else:
            message = ""
        rules_by_product[product_id] = rules
        if message:
            for layer in group:
                notes[layer.batch_id].add(message)

    arrivals: defaultdict[date, list[InventoryLayer]] = defaultdict(list)
    for layer in original_layers:
        if layer.arrived_at <= as_of:
            arrivals[layer.arrived_at].append(layer)
    parts: dict[int, list[_Part]] = {batch_id: [] for batch_id in layers}
    deducted: defaultdict[int, int] = defaultdict(int)
    accruals: list[ProvisionAccrual] = []
    writeoffs: list[ProvisionWriteoff] = []
    adjustment_releases: list[ProvisionAdjustmentRelease] = []
    removed_layers = {}
    balances: dict[date, dict[int, ProvisionBalance]] = {}
    first_day = min([as_of, *requested, *partial_dates, *arrivals, *by_day])
    day = first_day
    while day <= as_of:
        for layer in arrivals.get(day, []):
            offset = deducted[layer.batch_id]
            parts[layer.batch_id] = [_Part(max(0, layer.quantity - offset), start=offset)]
        for product_id, group in by_product.items():
            active_rules = [rule for rule in rules_by_product[product_id] if rule.effective_date <= day]
            if not active_rules:
                continue
            rule = active_rules[-1]
            safe = protected_stock_quantity(rule.product_type, rule.safe_stock_quantity)
            daily_rate = daily_impairment_rate(day, rule.product_type)
            quantities = {layer.batch_id: sum(part.quantity for part in parts[layer.batch_id]) for layer in group}
            if safe and any(
                layer.batch_id in source_invalid_from and day >= source_invalid_from[layer.batch_id]
                and (day < layer.arrived_at or quantities[layer.batch_id] > 0
                     or (layer.batch_id, day) in invalid_sale_days)
                for layer in group
            ):
                # 只影响规则生效后当日已在库的批次；不倒改旧日，也不预先污染后续入库。
                for related in group:
                    if day <= related.arrived_at or not quantities[related.batch_id]:
                        continue
                    invalid_from[related.batch_id] = min(invalid_from.get(related.batch_id, day), day)
                    if not (related.batch_id in source_invalid_from and day >= source_invalid_from[related.batch_id]):
                        notes[related.batch_id].add("同商品异常批次影响共享安全库存，准备金额待核对")
            for layer in sorted(group, key=lambda item: (item.arrived_at, item.batch_id), reverse=True):
                batch_parts = parts[layer.batch_id]
                quantity = quantities[layer.batch_id]
                protected = min(quantity, safe)
                safe -= protected
                if not quantity or day <= layer.arrived_at:
                    continue
                if layer.batch_id in invalid_from and day >= invalid_from[layer.batch_id]:
                    accruals.append(ProvisionAccrual(layer.batch_id, day, None))
                    continue
                excess = quantity - protected
                updated: list[_Part] = []
                added = ZERO
                for part in batch_parts:
                    eligible = min(part.quantity, excess)
                    excess -= eligible
                    if eligible:
                        increment = min(daily_rate, MAX_IMPAIRMENT_RATE - part.rate)
                        updated.append(_Part(eligible, part.rate + increment,
                                             part.period_rate + (increment if day >= month_start else ZERO), part.start))
                        added += Decimal(eligible) * increment
                    if part.quantity > eligible:
                        updated.append(replace(part, quantity=part.quantity - eligible, start=part.start + eligible))
                parts[layer.batch_id] = _merge(updated)
                if added:
                    accruals.append(ProvisionAccrual(layer.batch_id, day, added))
        for event in by_day.get(day, []):
            batch_id = event.batch_id
            unknown = batch_id in invalid_from and day >= invalid_from[batch_id]
            if isinstance(event, ProvisionSale):
                removed, parts[batch_id] = _take_parts(parts[batch_id], max(0, event.quantity))
                deducted[batch_id] += event.quantity
                units = None if unknown else sum((p.quantity * p.rate for p in removed), ZERO)
                writeoffs.append(ProvisionWriteoff(event, units))
            elif event.quantity_delta < 0:
                removed, parts[batch_id] = _take_parts(parts[batch_id], -event.quantity_delta)
                deducted[batch_id] -= event.quantity_delta
                removed_layers[(event.adjustment_id, batch_id)] = removed
                units = None if unknown else sum((p.quantity * p.rate for p in removed), ZERO)
                adjustment_releases.append(ProvisionAdjustmentRelease(event, units))
            else:
                restored = removed_layers.pop((event.reversal_of_id, batch_id), [])
                parts[batch_id] = _merge(sorted([*parts[batch_id], *restored], key=lambda part: part.start))
                units = None if unknown else -sum((p.quantity * p.rate for p in restored), ZERO)
                adjustment_releases.append(ProvisionAdjustmentRelease(event, units))
        if day in requested or day in partial_dates:
            snapshot = {}
            for batch_id in layers if day in requested else partial_dates[day]:
                layer = layers[batch_id]
                batch_parts = parts[batch_id]
                quantity = sum(part.quantity for part in batch_parts)
                unknown = quantity > 0 and batch_id in invalid_from and day >= invalid_from[batch_id]
                units = sum((Decimal(part.quantity) * part.rate for part in batch_parts), ZERO)
                provision_quantity = sum(part.quantity for part in batch_parts if part.rate)
                snapshot[batch_id] = ProvisionBalance(
                    quantity=quantity,
                    provision_quantity=None if unknown else provision_quantity,
                    rate=None if unknown else units / provision_quantity if provision_quantity else ZERO,
                    impairment_units=None if unknown else units,
                    period_impairment_units=None if unknown else sum(
                        (Decimal(part.quantity) * part.period_rate for part in batch_parts), ZERO
                    ),
                )
            balances[day] = snapshot
        day += timedelta(days=1)
    return ProvisionReplay(
        balances, accruals, writeoffs,
        {batch_id: "；".join(sorted(messages)) for batch_id, messages in notes.items()},
        {product_id: effective_product_type(rules[-1].product_type, rules[-1].safe_stock_quantity)
         for product_id, rules in rules_by_product.items()},
        adjustment_releases,
    )
