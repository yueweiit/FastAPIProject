"""店铺/月不可变结果版本；后续补录只产生新版本，不锁死业务月份。"""
import re
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

from sqlalchemy import select

from models import (FinancialExpense, FinancialExpenseSource, FinancialReportVersion, StoreProfitLossReport,
                    InventoryCostAdjustment, InventoryCostAdjustmentLine, SaleCostDetail, Sale)
from services.financial_controls import (audit, digest, fail, json_safe, month_bounds,
                                         reconciliation, require_enabled, scoped_store, today)


async def collect_payload(db, user, store, report_month, *, oa_values=None, active_store_count=None):
    from routers.reports import (_store_profit_loss_response, _load_inventory_impairment_report_rows,
                                 _product_line_profit_data)
    end = month_bounds(report_month)[1]
    cutoff = min(end - timedelta(days=1), today())
    source_start = min(date(report_month.year, 1, 1), (report_month-timedelta(days=1)).replace(day=1))
    report = await db.scalar(select(StoreProfitLossReport).where(
        StoreProfitLossReport.store_id == store.id, StoreProfitLossReport.report_month == report_month))
    response = await _store_profit_loss_response(
        db, user, store, report_month, report,
        oa_values=oa_values, active_store_count=active_store_count,
    )
    response.can_edit = False
    inventory = await _load_inventory_impairment_report_rows(db, cutoff, store.id)
    lines = await _product_line_profit_data(db, {store.id}, report_month, cutoff)
    reconciliation_data = await reconciliation(db, store.id, report_month)
    warnings = [*response.warnings, *reconciliation_data["warnings"]]
    unchecked = sum(row.get("cost_status") != "actual" for row in inventory)
    if unchecked:
        warnings.append(f"{unchecked}个历史或当前批次尚未全部完成采购/头程/尾程/其他成本核对，结果包含未核对成本。")
    if any(row.get("monthly_transfer_in_amount") is None or row.get("monthly_transfer_out_amount") is None
           for row in inventory):
        warnings.append("归属变更时准备余额或店铺缺失，准备转移待核对，未以0代替。")
    expenses = (await db.execute(select(FinancialExpense).where(
        FinancialExpense.store_id == store.id, FinancialExpense.expense_date >= source_start,
        FinancialExpense.expense_date < end).order_by(FinancialExpense.id))).scalars().all()
    sources = (await db.execute(select(FinancialExpenseSource).where(
        FinancialExpenseSource.store_id == store.id, FinancialExpenseSource.report_month >= source_start,
        FinancialExpenseSource.report_month < end).order_by(FinancialExpenseSource.id))).scalars().all()
    if any(row.status == "draft" for row in expenses):
        warnings.append("本年存在待确认费用凭证，请核对当前人工/明细来源是否已覆盖，避免遗漏或重复。")
    values = {row.key: row.value.current for row in response.rows}
    # 保存涉及批次的调整来源，金额回到原值时仍能区分已发生的补差/反向单。
    batch_ids = {row["batch_id"] for row in inventory}
    batch_ids.update((await db.execute(select(SaleCostDetail.batch_id).join(
        Sale, Sale.id == SaleCostDetail.sale_id).where(
        Sale.store_id == store.id, Sale.sold_at < end))).scalars().all())
    cost_sources = (await db.execute(select(InventoryCostAdjustmentLine, InventoryCostAdjustment).join(
        InventoryCostAdjustment, InventoryCostAdjustment.id == InventoryCostAdjustmentLine.adjustment_id
    ).where(InventoryCostAdjustmentLine.batch_id.in_(batch_ids)).order_by(InventoryCostAdjustmentLine.id))).all() if batch_ids else []
    def subtract(value, keys):
        parts = [values[key] for key in keys]
        return None if value is None or any(x is None for x in parts) else value - sum(parts, Decimal(0))
    product_margin = subtract(values["product_sales_revenue"], ("product_purchase_cost", "head_logistics_cost", "inventory_other_cost"))
    platform_margin = None if product_margin is None or values["other_direct_cost"] is None else product_margin-values["other_direct_cost"]
    profit_loss = response.model_dump(mode="json", exclude=None if response.provisional_values else {"provisional_values"})
    return json_safe({"store": {"id": store.id, "name": store.name, "platform": store.platform},
        "report_month": report_month, "report_date": cutoff, "profit_loss": profit_loss,
        "inventory": inventory, "product_lines": lines, "reconciliation": reconciliation_data,
        "cost_manifest": [{"line_id": line.id, "batch_id": line.batch_id, "quantity": line.quantity,
                           "amount_cny": line.amount_cny, "adjustment_id": header.id,
                           "category": header.category, "source_ref": header.source_ref,
                           "is_final": header.is_final, "reverses_id": header.reverses_id}
                          for line, header in cost_sources],
        "expense_sources": [{"month": row.report_month, "category": row.category, "mode": row.mode} for row in sources],
        "expense_manifest": [{"id": row.id, "category": row.category, "amount": row.amount_cny,
                              "status": row.status, "source_ref": row.source_ref} for row in expenses],
        "profit_layers": {"after_inventory_cost": product_margin, "after_platform_cost": platform_margin,
                          "net_profit": values["net_profit"]},
        "warnings": list(dict.fromkeys(warnings)), "calculation_version": "restated-cost-ownership-v2"})


_VERSION_ROW_LABELS = {
    ("inventory_writeoff", "  本期销售转销"): "  减：本期销售转销",
    ("credit_impairment_loss", "信用减值损失"): "减：信用减值损失",
}
_PENDING_IMPAIRMENT_WARNING = re.compile(
    r"\A(?P<period_count>(?:本月|上月|本年累计)有 [0-9]+ 个批次跌价待分配。)"
    r"跌价金额按已归属部分列示，可计算的相关利润为暂算。"
    r"(?P<review>管理员可在各店铺损益汇总核对批次。)\Z"
)


def _version_warnings(warnings):
    """摘要沿用已存版本的提示文案，保留期间和批次数。"""
    if not isinstance(warnings, list):
        return warnings
    return [
        _PENDING_IMPAIRMENT_WARNING.sub(
            r"\g<period_count>显示已归属金额，可计算的利润标为暂算。\g<review>", warning
        ) if isinstance(warning, str) else warning
        for warning in warnings
    ]


def _version_financial_payload(payload):
    """用兼容旧版的名称和字段计算财务摘要。"""
    normalized = {}
    warnings = payload.get("warnings")
    canonical_warnings = _version_warnings(warnings)
    if canonical_warnings != warnings:
        normalized["warnings"] = canonical_warnings
    profit_loss = payload.get("profit_loss", {})
    loss_warnings = profit_loss.get("warnings")
    canonical_loss_warnings = _version_warnings(loss_warnings)
    loss_warnings_changed = canonical_loss_warnings != loss_warnings
    rows = profit_loss.get("rows", [])
    canonical_rows = []
    for row in rows:
        label = _VERSION_ROW_LABELS.get((row.get("key"), row.get("label")))
        canonical_rows.append({**row, "label": label} if label is not None else row)
    labels_changed = canonical_rows != rows
    if "evidence" in profit_loss or labels_changed or loss_warnings_changed:
        normalized["profit_loss"] = {key: value for key, value in profit_loss.items() if key != "evidence"}
        if labels_changed:
            normalized["profit_loss"]["rows"] = canonical_rows
        if loss_warnings_changed:
            normalized["profit_loss"]["warnings"] = canonical_loss_warnings
    for section in ("inventory", "product_lines"):
        rows = payload.get(section, [])
        if any("_evidence" in row for row in rows):
            normalized[section] = [{key: value for key, value in row.items() if key != "_evidence"} for row in rows]
    return {**payload, **normalized} if normalized else payload


def version_source_digest(payload, *, stored_digest=None):
    """计算财务总览与月度版本共用的来源摘要。"""
    normalized = _version_financial_payload(payload)
    if normalized is payload and stored_digest is not None:
        return stored_digest
    return digest(normalized)


def _version_matches(version, fingerprint):
    if version.source_digest == fingerprint:
        return True
    return version_source_digest(version.payload, stored_digest=version.source_digest) == fingerprint


async def _find_matching_legacy_version(db, versions, fingerprint):
    # 旧摘要可能包含退役字段或不同展示文案，按本店本月分批核对原快照。
    ordered = versions.order_by(FinancialReportVersion.version.desc())
    query = ordered
    while snapshots := (await db.execute(query.limit(8))).scalars().all():
        for snapshot in snapshots:
            if _version_matches(snapshot, fingerprint):
                return snapshot
        if len(snapshots) < 8:
            break
        query = ordered.where(FinancialReportVersion.version < snapshots[-1].version)
    return None


async def save_version(db, user, payload, *, oa_values=None, active_store_count=None):
    require_enabled()
    if db.get_bind().dialect.name == "mysql":
        connection = await db.connection()
        if await connection.get_isolation_level() != "REPEATABLE READ":
            fail("snapshot_isolation_required", "保存月度版本需要REPEATABLE READ一致性快照，请先核验数据库隔离级别。", 503)
    month_bounds(payload.report_month)
    if payload.report_month >= today().replace(day=1):
        fail("month_not_complete", "月度版本只能保存已结束的完整自然月。")
    store = await scoped_store(db, user, payload.store_id, lock=True)
    existing = await db.scalar(select(FinancialReportVersion).where(FinancialReportVersion.request_key == payload.request_key))
    if existing:
        if existing.store_id != store.id or existing.report_month != payload.report_month or existing.note != payload.note:
            fail("idempotency_conflict", "相同请求标识的店铺、月份或备注已改变。", 409)
        return existing
    result = await collect_payload(
        db, user, store, payload.report_month,
        oa_values=oa_values, active_store_count=active_store_count,
    )
    fingerprint = version_source_digest(result)
    versions = select(FinancialReportVersion).where(
        FinancialReportVersion.store_id == store.id, FinancialReportVersion.report_month == payload.report_month,
    )
    duplicate = await db.scalar(versions.where(FinancialReportVersion.source_digest == fingerprint))
    if duplicate is None:
        duplicate = await _find_matching_legacy_version(db, versions, fingerprint)
    if duplicate:
        return duplicate
    latest = await db.scalar(versions.order_by(FinancialReportVersion.version.desc()).limit(1).with_for_update())
    row = FinancialReportVersion(request_key=payload.request_key, store_id=store.id,
        report_month=payload.report_month, version=(latest.version+1 if latest else 1), source_digest=fingerprint,
        payload=result, note=payload.note, created_by=user.id,
        status="needs_review" if result["warnings"] else "confirmed")
    db.add(row)
    await db.flush()
    await audit(db, user, row, "capture_version", store_id=store.id)
    return row


def _profit_loss_changes(rows, before, after):
    changes = []
    for row in rows:
        key = row["key"]
        for period in ("current", "previous", "ytd"):
            previous = before.get(key, {}).get(period)
            latest = after.get(key, {}).get(period)
            if previous == latest:
                continue
            difference = Decimal(latest) - Decimal(previous) if previous is not None and latest is not None else None
            if difference != 0:
                changes.append({"key": key, "label": row["label"], "period": period,
                                "previous": previous, "current": latest, "difference": difference})
    return changes


async def compare_version(db, user, version, *, oa_values=None, active_store_count=None):
    store = await scoped_store(db, user, version.store_id)
    current = await collect_payload(
        db, user, store, version.report_month,
        oa_values=oa_values, active_store_count=active_store_count,
    )
    before = version.payload["profit_loss"]
    after = current["profit_loss"]
    rows = after["rows"]
    changes = _profit_loss_changes(rows, {row["key"]: row["value"] for row in before["rows"]},
                                  {row["key"]: row["value"] for row in rows})
    provisional_changes = _profit_loss_changes(rows, before.get("provisional_values", {}),
                                                after.get("provisional_values", {}))
    fingerprint = version_source_digest(current)
    return {"version": version.version, "changed": not _version_matches(version, fingerprint),
            "changes": changes, "provisional_changes": provisional_changes,
            "warnings": current["warnings"], "profit_layers": current["profit_layers"]}


def version_workbook(version):
    from schemas import StoreProfitLossResponse
    from routers.reports import (_build_inventory_impairment_workbook, _build_inventory_impairment_summary_sheet,
        _summarize_inventory_impairment_rows, _build_store_profit_loss_sheet, _build_product_line_profit_sheet,
        _workbook_bytes_with_formula_cache, STORE_PROFIT_LOSS_PERIODS)
    payload = version.payload
    rows = []
    decimal_fields = {"unit_cost", "base_unit_cost", "cost_adjustment_per_unit", "original_inventory_amount",
        "sold_cost_amount", "previous_book_value", "impairment_rate", "impairment_amount", "monthly_impairment_amount",
        "opening_impairment_amount", "monthly_total_impairment_amount", "monthly_writeoff_amount",
        "inventory_amount", "original_quantity", "sold_quantity", "quantity", "previous_month_quantity", "provision_quantity",
        "monthly_transfer_in_amount", "monthly_transfer_out_amount", "monthly_count_provision_transfer"}
    for raw in payload["inventory"]:
        item = dict(raw)
        item["arrived_at"] = date.fromisoformat(item["arrived_at"])
        for key in decimal_fields:
            if item.get(key) is not None:
                item[key] = Decimal(str(item[key]))
        rows.append(item)
    workbook, cache = _build_inventory_impairment_workbook(rows, date.fromisoformat(payload["report_date"]))
    report = StoreProfitLossResponse.model_validate(payload["profit_loss"])
    values = {row.key: {period: getattr(row.value, period) for period in STORE_PROFIT_LOSS_PERIODS} for row in report.rows}
    values["_provisional_values"] = {key: cell.model_dump(exclude_none=True)
                                     for key, cell in report.provisional_values.items()}
    values["_warnings"] = payload["warnings"]
    values["_exchange_rates"] = report.exchange_rates
    values["_fulfillment_counts"] = report.fulfillment_order_counts
    _build_store_profit_loss_sheet(workbook, SimpleNamespace(**payload["store"]), version.report_month,
                                  values, {row.key: row.remark for row in report.rows},
                                  row_definitions=[(row.key, row.label, row.kind, row.source) for row in report.rows])
    lines = []
    for raw in payload["product_lines"]:
        item = {**raw, "sku_ids": set(raw["sku_ids"])}
        for period in STORE_PROFIT_LOSS_PERIODS:
            item[period] = {key: Decimal(value) if value is not None else None for key, value in raw[period].items()}
        lines.append(item)
    _build_product_line_profit_sheet(workbook, lines, version.report_month)
    _build_inventory_impairment_summary_sheet(workbook, _summarize_inventory_impairment_rows(rows), date.fromisoformat(payload["report_date"]))
    sheet = workbook.create_sheet("版本及核对说明")
    sheet.append(["月份", str(version.report_month), "版本", version.version, "状态", version.status])
    for warning in payload["warnings"]:
        sheet.append(["待核对", warning])
    for row in sheet:
        for cell in row:
            if isinstance(cell.value, str):
                cell.data_type = "s"
    return _workbook_bytes_with_formula_cache(workbook, cache)
