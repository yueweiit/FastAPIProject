from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from io import BytesIO
from typing import Literal
from types import SimpleNamespace
from xml.etree import ElementTree
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from database import get_db
from models import (
    InventoryBatch,
    Product,
    ProductImpairmentRule,
    ProductLine,
    Sale,
    SaleCostDetail,
    Store,
    StoreProduct,
    StoreProfitLossReport,
    SettlementEntry,
    SettlementEntryAllocation,
    User,
)
from schemas import (
    MonthlyReportItem,
    StoreProfitLossCell,
    StoreProfitLossResponse,
    StoreProfitLossRowResponse,
    StoreProfitLossUpdateRequest,
    StoreExchangeRateUpdateRequest,
)
from auth import RequireAnyRole, RequireOperator
from services.oa_office_expenses import (
    china_salary_totals_by_store_and_application_date,
    office_space_totals_by_application_date,
    shared_admin_expenses_by_store_and_month,
)
from services.oa_payroll import payroll_supplements_by_store
from services.oa_operating_expenses import (
    operating_expense_http_enabled, operating_expense_review_messages, read_operating_expenses,
)
from services.financial_facts import (
    COMPENSATION_TYPES, manual_period_values, unlinked_settlement_events, valid_rate,
)
from services.inventory_provision_data import load_inventory_provision_data
from services.cost_layers import fifo_cost_groups, load_cost_layers, unit_adjustment
from services.batch_store_allocations import (allocated_batch_amount, allocated_count_provision_period,
                                             allocated_provision_period, allocated_provision_balance,
                                             allocated_provision_transfers, unassigned_provision_amounts)
from services.batch_impairment_history import rule_at, rule_segments
from services.inventory_impairment import (
    InventoryLayer,
    ImpairmentRule,
    PRODUCT_TYPE_NO_IMPAIRMENT,
    IMPAIRMENT_STATUS_NAMES,
    batch_impairments,
)

from services.business_audit import BusinessAuditRoute
from services.sales_classification import CLASSIFICATION_TEXT, inventory_sales_condition, income_only_sale_ids

router = APIRouter(prefix="/reports", tags=["报表"], route_class=BusinessAuditRoute)

INVENTORY_IMPAIRMENT_SHEET = "07-存货跌价准备明细表"
INVENTORY_IMPAIRMENT_HEADERS = [
    "店铺",
    "SKU编码",
    "商品名称",
    "入库日期",
    "已入库天数",
    "单件到仓成本(元)",
    "原始入库数量",
    "原始入库成本金额(元)",
    "累计销售出库数量",
    "累计销售出库成本(元)",
    "现存库存数量",
    "期末计提数量",
    "现存库存成本金额(元)",
    "累计跌价比例",
    "期末累计跌价准备(元)",
    "账面价值(元)",
    "与上月末账面价值差额(元)",
    "本月计提（现存库存）(元)",
    "状态",
    "备注",
    "期初跌价准备余额(元)",
    "本月计提总额(元)",
    "本月销售转销(元)",
    "本月准备转入(元)",
    "本月准备转出(元)",
]
INVENTORY_IMPAIRMENT_SUMMARY_SHEET = "07-存货SKU汇总表"
INVENTORY_IMPAIRMENT_SUMMARY_COLUMNS = (
    ("store_name", "店铺"),
    ("sku", "SKU编码"),
    ("product_name", "商品名称"),
    ("batch_count", "入库批次数"),
    ("original_quantity", "原始入库数量"),
    ("original_inventory_amount", "原始入库成本金额(元)"),
    ("sold_quantity", "累计销售出库数量"),
    ("sold_cost_amount", "累计销售出库成本(元)"),
    ("quantity", "现存库存数量"),
    ("provision_quantity", "期末计提数量"),
    ("inventory_amount", "现存库存成本金额(元)"),
    ("impairment_amount", "期末累计跌价准备(元)"),
    ("monthly_impairment_amount", "本月计提（现存库存）(元)"),
    ("book_value", "账面价值(元)"),
    ("book_value_difference", "与上月末账面价值差额(元)"),
    ("comparison_note", "比较说明"),
    ("opening_impairment_amount", "期初跌价准备余额(元)"),
    ("monthly_total_impairment_amount", "本月计提总额(元)"),
    ("monthly_writeoff_amount", "本月销售转销(元)"),
    ("monthly_transfer_in_amount", "本月准备转入(元)"),
    ("monthly_transfer_out_amount", "本月准备转出(元)"),
)
_SHARED_IMPAIRMENT_STORE_SUFFIX = "（均分）"
_SKU_SUMMARY_STORE_PREFIXES = {
    "single": "单店归属：",
    "shared": "均分归属：",
    "historical": "历史归属：",
    "unassigned": "",
}
_SKU_SUMMARY_STORE_ID_SUFFIX = "（店铺 ID {store_ids}）"
_SKU_SUMMARY_SCOPED_GROUP_SUFFIX = "（组合 {number}）"

STORE_PROFIT_LOSS_POLICY = "order_created_fx_mxn8_accrual_profit_v6"
STORE_PROFIT_LOSS_IMPAIRMENT_NOTE = (
    "本表按内部管理口径扣减本期存货跌价计提。销售转销明细可在07存货跌价准备明细表核对。"
)

STORE_PROFIT_LOSS_ROWS = (
    ("operating_revenue", "一、营业收入", "formula", None),
    ("product_sales_revenue", "  商品销售收入", "auto", "销售记录中的净商品收入，不含物流、平台及物料赔付"),
    ("shipping_revenue", "  运费收入", "manual", None),
    ("compensation_revenue", "  其他收入（赔付）", "auto", "物流、平台及物料赔付按结算金额正负号及所属核算月末汇率换算；不重复填入其他手工收入"),
    ("other_revenue", "  其他收入（手工）", "manual", None),
    ("operating_cost", "减：营业成本（对应）", "formula", None),
    ("product_purchase_cost", "  商品采购成本", "auto", "按批次采购金额权重分配已保存的FIFO销售成本"),
    ("head_logistics_cost", "  头程尾程物流成本", "auto", "按批次头尾程费用权重分配已保存的FIFO销售成本"),
    ("inventory_other_cost", "  入库其他成本", "auto", "按批次其他费用权重分配已保存的FIFO销售成本"),
    ("customs_import_tax", "  关税及进口税费（正报）", "manual", None),
    ("local_logistics_cost", "  本地物流配送成本", "manual", None),
    ("fulfillment_cost", "  代发成本", "auto", "交易类型为订单的原始订单号按店铺去重，含赠品；按订单创建月每单8 MXN及月末汇率折算人民币"),
    ("other_direct_cost", "  其他直接成本", "auto", "销售记录中的其他费用"),
    ("gross_profit", "毛利", "formula", None),
    ("gross_margin", "毛利率", "formula", None),
    ("tax_surcharge", "减：税金及附加", "manual", None),
    ("selling_expenses", "减：销售费用（含样品）", "formula", None),
    ("salary", "  人员薪资", "manual", "按店铺汇总工资（含应归本月的提成/绩效）、个税和社保公积金公司部分。个税归发起月的上月，社保公积金归发起当月。人工填写本月薪资合计后覆盖 OA 默认值"),
    ("advertising", "  广告推广费", "manual", None),
    ("sample_expenses", "  样品", "manual", None),
    ("platform_subscription", "  平台月费/年费", "manual", None),
    ("warehousing", "  仓储费用", "manual", None),
    ("delivery", "  配送费", "manual", None),
    ("platform_fines", "  平台罚款/赔偿", "manual", None),
    ("admin_expenses", "减：管理费用", "formula", None),
    ("rent_utilities", "  房租+水电+网费", "auto", "OA 办公场地费用中 LatínGo 的租金和电费，均分至有效店铺"),
    ("shared_admin", "  平摊人事+财务管理费用", "manual", "按费用所属月份，审批明细中列出的店铺各取一份 OA 原金额；可人工填写本店本月总额，覆盖 OA 默认值"),
    ("research_development", "减：研发费用", "manual", None),
    ("finance_expenses", "减：财务费用", "manual", None),
    ("asset_impairment_loss", "减：存货跌价净影响", "formula", STORE_PROFIT_LOSS_IMPAIRMENT_NOTE),
    ("inventory_impairment", "  本期存货跌价计提", "auto", "期间每天实际持有库存的新增准备，含期间已售商品售出前增提"),
    ("inventory_writeoff", "  本期销售转销", "auto", "已售商品对应的跌价准备，供存货跌价准备核对"),
    ("credit_impairment_loss", "信用减值损失", "manual", None),
    ("operating_profit", "二、营业利润", "formula", None),
    ("non_operating_income", "加：营业外收入", "manual", None),
    ("non_operating_expense", "减：营业外支出", "manual", None),
    ("income_tax_expense", "减：所得税费用", "manual", None),
    ("net_profit", "三、净利润", "formula", None),
)
STORE_PROFIT_LOSS_NET_PROFIT_INPUTS = {"non_operating_income", "non_operating_expense", "income_tax_expense"}
STORE_PROFIT_LOSS_OA_DEFAULT_KEYS = {"salary", "shared_admin"}

STORE_PROFIT_LOSS_AUTO_KEYS = {
    key for key, _label, kind, _source in STORE_PROFIT_LOSS_ROWS if kind == "auto"
}
STORE_PROFIT_LOSS_FORMULA_KEYS = {
    key for key, _label, kind, _source in STORE_PROFIT_LOSS_ROWS if kind == "formula"
}
STORE_PROFIT_LOSS_MANUAL_KEYS = {
    key for key, _label, kind, _source in STORE_PROFIT_LOSS_ROWS if kind == "manual"
}
STORE_PROFIT_LOSS_ROW_KEYS = {
    key for key, _label, _kind, _source in STORE_PROFIT_LOSS_ROWS
}
STORE_PROFIT_LOSS_PERIODS = ("current", "previous", "ytd")
PROFIT_LOSS_PERIOD_LABELS = {"current": "本月", "previous": "上月", "ytd": "本年累计"}
PROFIT_LOSS_PROFIT_KEYS = ("operating_profit", "net_profit")
PROFIT_LOSS_PROVISION_KEYS = ("inventory_impairment", "inventory_writeoff")
PROFIT_LOSS_UNASSIGNED_LABEL = "待分配跌价"


def _previous_month_end(value: date) -> date:
    return value.replace(day=1) - timedelta(days=1)


def _excel_date(value: date) -> str:
    return f"DATE({value.year},{value.month},{value.day})"


def _next_month_start(value: date) -> date:
    if value.month == 12:
        return date(value.year + 1, 1, 1)
    return date(value.year, value.month + 1, 1)


def _month_periods(report_month: date) -> dict[str, tuple[date, date]]:
    month_start = report_month.replace(day=1)
    previous_start = _previous_month_end(month_start).replace(day=1)
    return {
        "current": (month_start, _next_month_start(month_start)),
        "previous": (previous_start, month_start),
        "ytd": (date(month_start.year, 1, 1), _next_month_start(month_start)),
    }


def _decimal_or_zero(value) -> Decimal:
    if value is None or value == "":
        return Decimal("0")
    return Decimal(str(value))


def _sum_known(values):
    items = list(values)
    return None if any(value is None for value in items) else sum(items, Decimal("0"))


def _subtract_known(left, right):
    return None if left is None or right is None else left - right


def _cost_units(unit_cost, units):
    return None if units is None else unit_cost * units


def _margin_known(gross, revenue):
    return None if gross is None or not revenue else gross / revenue


def _inventory_status(item):
    if (item["impairment_amount"] is None or item.get("monthly_total_impairment_amount") is None
        or any(item.get(key, Decimal(0)) is None for key in (
            "monthly_writeoff_amount", "monthly_transfer_in_amount", "monthly_transfer_out_amount"))):
        return "历史流水待核对"
    if not item["quantity"]:
        return "已售完"
    if item.get("impairment_product_type") == PRODUCT_TYPE_NO_IMPAIRMENT:
        key = "retained_provision" if item["impairment_amount"] else "no_impairment"
        return IMPAIRMENT_STATUS_NAMES[key]
    if not item["provision_quantity"]:
        return "安全库存内"
    if item["impairment_rate"] >= Decimal("0.9"):
        return "比例达到上限"
    return "比例接近上限" if item["impairment_rate"] >= Decimal("0.6") else "正常计提"


def _blank_profit_loss_cells() -> dict[str, dict[str, Decimal | None]]:
    return {
        key: {period: None for period in STORE_PROFIT_LOSS_PERIODS}
        for key, _label, _kind, _source in STORE_PROFIT_LOSS_ROWS
    }


def _pending_provision_totals(batches):
    return {
        "batch_count": len(batches),
        "batches": batches,
        **{key: _sum_known(batch[key] for batch in batches) for key in PROFIT_LOSS_PROVISION_KEYS},
        "affected_keys": tuple(key for key in PROFIT_LOSS_PROVISION_KEYS if any(batch[key] != 0 for batch in batches)),
    }


def _profit_loss_pending_accruals(pending):
    result = {}
    for period, amounts in pending.items():
        batches = [batch for batch in amounts["batches"] if batch["inventory_impairment"] != 0]
        if batches:
            result[period] = _pending_provision_totals(batches)
    return result


def _build_store_profit_loss_values(
    auto_values: dict[str, dict[str, Decimal]],
    manual_values: dict,
) -> dict[str, dict[str, Decimal | None]]:
    """Combine generated/manual cells and apply the template's formulas."""
    values = _blank_profit_loss_cells()
    for key in STORE_PROFIT_LOSS_AUTO_KEYS:
        for period in STORE_PROFIT_LOSS_PERIODS:
            values[key][period] = auto_values.get(key, {}).get(period, Decimal("0"))
    for key in STORE_PROFIT_LOSS_MANUAL_KEYS:
        stored = manual_values.get(key, {}) if isinstance(manual_values, dict) else {}
        for period in STORE_PROFIT_LOSS_PERIODS:
            value = stored.get(period) if isinstance(stored, dict) else None
            if value in (None, ""):
                values[key][period] = auto_values.get(key, {}).get(period)
            else:
                values[key][period] = Decimal(str(value))
            if key in manual_values.get("_unknown", {}).get(period, []):
                values[key][period] = None

    for period in STORE_PROFIT_LOSS_PERIODS:
        get = lambda key: _decimal_or_zero(values[key][period])
        values["operating_revenue"][period] = sum(
            (get(key) for key in ("product_sales_revenue", "shipping_revenue", "compensation_revenue", "other_revenue")),
            Decimal("0"),
        )
        values["operating_cost"][period] = sum(
            (get(key) for key in (
                "product_purchase_cost", "head_logistics_cost", "inventory_other_cost", "customs_import_tax",
                "local_logistics_cost", "fulfillment_cost", "other_direct_cost",
            )),
            Decimal("0"),
        )
        values["gross_profit"][period] = (
            get("operating_revenue") - get("operating_cost")
        )
        revenue = get("operating_revenue")
        values["gross_margin"][period] = (
            get("gross_profit") / revenue if revenue else None
        )
        values["selling_expenses"][period] = sum(
            (get(key) for key in (
                "salary", "advertising", "sample_expenses", "platform_subscription", "warehousing",
                "delivery", "platform_fines",
            )),
            Decimal("0"),
        )
        values["admin_expenses"][period] = get("rent_utilities") + get("shared_admin")
        values["asset_impairment_loss"][period] = values["inventory_impairment"][period]
        values["operating_profit"][period] = (
            get("gross_profit")
            - get("tax_surcharge")
            - get("selling_expenses")
            - get("admin_expenses")
            - get("research_development")
            - get("finance_expenses")
            - get("asset_impairment_loss")
            - get("credit_impairment_loss")
        )
        revenue_keys = ("product_sales_revenue", "shipping_revenue", "compensation_revenue", "other_revenue")
        cost_keys = ("product_purchase_cost", "head_logistics_cost", "inventory_other_cost",
                     "customs_import_tax", "local_logistics_cost", "fulfillment_cost",
                     "other_direct_cost")
        # 人工空白沿用未填按0；自动项未知必须贯穿所有衍生金额及Excel汇总。
        unknown = lambda keys: any((key in STORE_PROFIT_LOSS_AUTO_KEYS or key in manual_values.get("_unknown", {}).get(period, []))
                                   and values[key][period] is None for key in keys)
        if unknown(revenue_keys):
            values["operating_revenue"][period] = None
        if unknown(cost_keys):
            values["operating_cost"][period] = None
        if values["operating_revenue"][period] is None or values["operating_cost"][period] is None:
            values["gross_profit"][period] = values["gross_margin"][period] = None
        if unknown(("rent_utilities", "shared_admin")):
            values["admin_expenses"][period] = None
        if unknown(("salary", "advertising", "sample_expenses", "platform_subscription", "warehousing", "delivery", "platform_fines")):
            values["selling_expenses"][period] = None
        if any(values[key][period] is None for key in
               ("gross_profit", "admin_expenses", "selling_expenses", "asset_impairment_loss")) or unknown((
                   "tax_surcharge", "research_development", "finance_expenses", "credit_impairment_loss")):
            values["operating_profit"][period] = None
        if values["operating_profit"][period] is not None and not unknown(STORE_PROFIT_LOSS_NET_PROFIT_INPUTS):
            values["net_profit"][period] = (
                get("operating_profit") + get("non_operating_income")
                - get("non_operating_expense") - get("income_tax_expense")
            )
    pending = auto_values.get("_pending_impairment", {})
    accrual_pending = _profit_loss_pending_accruals(pending)
    provisional = defaultdict(dict)
    for period, amounts in pending.items():
        affected = ("inventory_writeoff",) if "inventory_writeoff" in amounts["affected_keys"] else ()
        if period in accrual_pending:
            affected += ("inventory_impairment", "asset_impairment_loss", *PROFIT_LOSS_PROFIT_KEYS)
        for key in affected:
            if values[key][period] is not None:
                provisional[key][period] = values[key][period]
            values[key][period] = None
    values["_provisional_values"] = dict(provisional)
    values["_pending_impairment"] = accrual_pending
    values["_warnings"] = [*auto_values.get("_warnings", []), *manual_values.get("_warnings", [])]
    values["_exchange_rates"] = auto_values.get("_exchange_rates", [])
    values["_fulfillment_counts"] = auto_values.get("_fulfillment_counts", {})
    values["_calculation_policy"] = STORE_PROFIT_LOSS_POLICY
    values["_unknown"] = manual_values.get("_unknown", {})
    return values


def _profit_loss_pending_warnings(pending):
    return [
        f"{PROFIT_LOSS_PERIOD_LABELS[period]}有 {amounts['batch_count']} 个批次跌价待分配。"
        "跌价金额按已归属部分列示，可计算的相关利润为暂算。管理员可在各店铺损益汇总核对批次。"
        for period, amounts in pending.items()
    ]


def _store_sale_scope(store_id: int):
    return or_(
        Sale.store_id == store_id,
        and_(Sale.store_id.is_(None), User.store_id == store_id),
    )


def _add_period_value(
    target: dict[str, Decimal], sold_at: date, amount: Decimal,
    periods: dict[str, tuple[date, date]],
) -> None:
    for period, (start, end) in periods.items():
        if start <= sold_at < end:
            target[period] += amount


def _fifo_cost_components(detail: SaleCostDetail, batch: InventoryBatch, layers=()) -> tuple[Decimal, Decimal, Decimal]:
    return fifo_cost_groups(detail, batch, layers)


async def _load_profit_loss_oa_values(report_month: date, active_store_count: int,
                                      include_salary: bool) -> dict:
    periods = _month_periods(report_month)
    read_start = min(start for start, _end in periods.values())
    ytd_end = periods["ytd"][1]
    if operating_expense_http_enabled():
        return await read_operating_expenses(read_start, ytd_end)
    office = {}
    if active_store_count:
        office = await office_space_totals_by_application_date(read_start, ytd_end)
    shared_admin, unresolved = await shared_admin_expenses_by_store_and_month(read_start, ytd_end)
    values = {
        "office": office, "shared_admin": shared_admin, "salaries": {},
        "shared_admin_unresolved": unresolved,
    }
    if include_salary:
        values["salaries"] = await china_salary_totals_by_store_and_application_date(read_start, ytd_end)
        values.update(await payroll_supplements_by_store(read_start, ytd_end))
    return values


async def _prepare_profit_loss_oa_values(db: AsyncSession, report_month: date,
                                          include_salary: bool) -> tuple[int, dict]:
    active_store_count = await db.scalar(
        select(func.count()).select_from(Store).where(Store.is_active.is_(True))
    )
    # Callers have completed writes, if any. Release their read transaction
    # before waiting on the external OA database.
    await db.commit()
    return active_store_count, await _load_profit_loss_oa_values(
        report_month, active_store_count, include_salary
    )


async def _store_profit_loss_auto_values(
    db: AsyncSession, store_id: int, report_month: date, store_name: str | None = None,
    *, oa_values: dict | None = None, active_store_count: int | None = None,
) -> dict[str, dict[str, Decimal]]:
    periods = _month_periods(report_month)
    _year_start, ytd_end = periods["ytd"]
    read_start = min(start for start, _end in periods.values())
    sales = list((await db.execute(select(Sale).outerjoin(User, User.id == Sale.user_id).where(
        inventory_sales_condition(),
        _store_sale_scope(store_id), Sale.sold_at >= datetime.combine(read_start, time.min),
        Sale.sold_at < datetime.combine(ytd_end, time.min),
    ))).scalars().all())
    from routers.sales import _sale_import_context
    from services.report_exchange_rates import (monthly_report_rates, rate_key, convert_report_amount,
                                                load_fulfillment_orders, rate_warnings)
    contexts, _ = await _sale_import_context(db, sales) if sales else ({}, {})
    cost_rows = (await db.execute(select(SaleCostDetail, InventoryBatch, Sale.sold_at)
        .join(Sale, Sale.id == SaleCostDetail.sale_id)
        .join(InventoryBatch, InventoryBatch.id == SaleCostDetail.batch_id)
        .where(SaleCostDetail.sale_id.in_([sale.id for sale in sales])))).all() if sales else []
    events = await unlinked_settlement_events(db, {store_id}, read_start, ytd_end)
    orders = await load_fulfillment_orders(db, {store_id}, read_start, ytd_end, sales, contexts,
                                          {sale.id: store_id for sale in sales})
    income_only_review_ids = set()
    income_only_ids = await income_only_sale_ids(db, [sale.id for sale in sales], review_ids=income_only_review_ids)
    if income_only_ids:
        cost_rows = [row for row in cost_rows if row[0].sale_id not in income_only_ids]
    requirements = {("MXN", month) for month in orders}
    for sale in sales:
        context = contexts.get(sale.id, {})
        if (context.get("source_net_product_sales", sale.selling_price * sale.quantity)
                or context.get("source_other_expense", sale.platform_fee) or context.get("source_compensation_income")):
            requirements.add(rate_key(context.get("currency"), sale.sold_at.date()))
    requirements.update(rate_key(event.currency, event.occurred_at.date()) for event in events
                        if event.original_revenue or event.original_expense)
    rates = await monthly_report_rates(db, requirements, store_id=store_id)
    auto_values = {key: {period: Decimal(0) for period in STORE_PROFIT_LOSS_PERIODS}
                   for key in STORE_PROFIT_LOSS_AUTO_KEYS | STORE_PROFIT_LOSS_OA_DEFAULT_KEYS}
    warnings = rate_warnings(rates)
    auto_values["_exchange_rates"] = list(rates.values())
    auto_values["_fulfillment_counts"] = {period: sum(len(ids) for month, ids in orders.items() if start <= month < end)
                                          for period, (start, end) in periods.items()}
    def add(key, day, amount):
        for period, (start, end) in periods.items():
            if start <= day < end:
                current = auto_values[key][period]
                auto_values[key][period] = None if amount is None or current is None else current + amount
    def convert(amount, currency, day):
        return convert_report_amount(amount, rates.get(rate_key(currency, day), {"rate_to_cny": None}))
    for sale in sales:
        context = contexts.get(sale.id, {})
        day = sale.sold_at.date()
        compensation = context.get("source_compensation_income", Decimal(0))
        revenue = context.get("source_net_product_sales", sale.selling_price * sale.quantity)
        add("product_sales_revenue", day, convert(revenue - compensation, context.get("currency"), day))
        add("compensation_revenue", day, convert(compensation, context.get("currency"), day))
        add("other_direct_cost", day, convert(context.get("source_other_expense", sale.platform_fee), context.get("currency"), day))
    for month, ids in orders.items():
        add("fulfillment_cost", month, convert(Decimal(8) * len(ids), "MXN", month))
    for event in events:
        day = event.occurred_at.date()
        revenue_key = "compensation_revenue" if event.transaction_type in COMPENSATION_TYPES else "product_sales_revenue"
        add(revenue_key, day, convert(event.original_revenue, event.currency, day))
        add("other_direct_cost", day, convert(event.original_expense, event.currency, day))
        if event.uses_import_date:
            warnings.append(f"结算行{event.entry_id}缺少业务日期，暂按导入日期归月，需核对。")
    layers = await load_cost_layers(db, {batch.id for _detail, batch, _date in cost_rows})
    voided_dates = []
    for detail, batch, sold_at in cost_rows:
        if getattr(batch, "voided_at", None) is not None:
            voided_dates.append(sold_at.date())
            continue
        purchase, logistics, other = _fifo_cost_components(detail, batch, layers.get(batch.id, []))
        for key, amount in (("product_purchase_cost", purchase), ("head_logistics_cost", logistics), ("inventory_other_cost", other)):
            add(key, sold_at.date(), amount)
    for sale in sales:
        if sale.id in income_only_review_ids:
            for key in ("product_purchase_cost", "head_logistics_cost", "inventory_other_cost"):
                add(key, sale.sold_at.date(), None)
    if income_only_review_ids:
        warnings.append(CLASSIFICATION_TEXT["zh-CN"]["income_only_conflict"])
    auto_values.update(await _store_provision_financial_values(db, store_id, periods))
    warnings.extend(auto_values.get("_warnings", []))
    auto_values["_warnings"] = warnings
    for period, (start, end) in periods.items():
        count = sum(start <= day < end for day in voided_dates)
        if count:
            for key in ("product_purchase_cost", "head_logistics_cost", "inventory_other_cost", "inventory_impairment", "inventory_writeoff"):
                auto_values[key][period] = None
            label = PROFIT_LOSS_PERIOD_LABELS[period]
            warnings.append(f"{label}有{count}条销售成本明细引用已作废批次，相关成本、跌价准备及利润待核对。")
    if active_store_count is None:
        active_store_count = await db.scalar(
            select(func.count()).select_from(Store).where(Store.is_active.is_(True))
        )
    if oa_values is None:
        oa_values = await _load_profit_loss_oa_values(report_month, active_store_count or 0, bool(store_name))
    if active_store_count:
        office_totals = oa_values["office"]
        for application_date, total in office_totals.items():
            _add_period_value(
                auto_values["rent_utilities"],
                application_date,
                total / Decimal(active_store_count),
                periods,
            )
    if store_name:
        store_name = store_name.strip()
        shared_admin_totals = oa_values.get("shared_admin_by_store", oa_values.get("shared_admin", {}))
        unresolved = oa_values.get("shared_admin_unresolved", {})
        monthly_defaults = {"salary": defaultdict(Decimal), "shared_admin": defaultdict(Decimal)}
        for expense_month, total in shared_admin_totals.get(store_name, {}).items():
            monthly_defaults["shared_admin"][expense_month.replace(day=1).isoformat()] += total
            _add_period_value(
                auto_values["shared_admin"],
                expense_month,
                total,
                periods,
            )
        if unresolved_count := unresolved.get(store_name):
            warnings.append(
                f"{unresolved_count} 张 OA 审批的平摊人事+财务管理费用所属年月待核对，"
                "金额未纳入损益计算。"
            )
        breakdown = {}
        for component, amounts in (
            ("china_salary", oa_values["salaries"]),
            ("individual_income_tax", oa_values.get("individual_income_tax", {})),
            ("employer_contributions", oa_values.get("employer_contributions", {})),
        ):
            component_values = dict.fromkeys(periods, Decimal(0))
            for day, amount in amounts.get(store_name, {}).items():
                _add_period_value(component_values, day, amount, periods)
                monthly_defaults["salary"][day.replace(day=1).isoformat()] += amount
            breakdown[component] = component_values
        auto_values["salary"] = {p: sum(component[p] for component in breakdown.values()) for p in periods}
        auto_values["_salary_oa_breakdown"] = {**breakdown, "total": auto_values["salary"]}
        auto_values["_monthly_defaults"] = monthly_defaults
    warnings.extend(operating_expense_review_messages(oa_values, store_name, active_store_count or 0))
    return auto_values


def month_start_cutoff(value: date) -> datetime:
    return datetime.combine(value + timedelta(days=1), time.min)


async def _store_inventory_impairment_total(
    db: AsyncSession, store_id: int, cutoff: datetime
) -> Decimal:
    return (await _store_inventory_impairment_totals(db, store_id, [cutoff]))[cutoff]


async def _store_inventory_impairment_totals(
    db: AsyncSession, store_id: int, cutoffs: list[datetime]
) -> dict[datetime, Decimal]:
    """历史静态余额辅助；现行损益使用_store_provision_financial_values。"""
    unique_cutoffs = list(dict.fromkeys(cutoffs))
    if not unique_cutoffs:
        return {}
    maximum_cutoff = max(unique_cutoffs)
    batch_rows = (await db.execute(
        select(
            InventoryBatch,
            User.store_id,
            Product.product_type,
            Product.safe_stock_quantity,
        )
        .join(Product, Product.id == InventoryBatch.product_id)
        .outerjoin(User, User.id == InventoryBatch.user_id)
        .where(InventoryBatch.arrived_at < maximum_cutoff, InventoryBatch.voided_at.is_(None))
    )).all()
    if not batch_rows:
        return {cutoff: Decimal("0") for cutoff in unique_cutoffs}
    batch_ids = [batch.id for batch, *_ in batch_rows]
    product_ids = {batch.product_id for batch, *_ in batch_rows}
    rule_rows = (await db.execute(
        select(ProductImpairmentRule).where(
            ProductImpairmentRule.product_id.in_(product_ids)
        )
    )).scalars().all()
    rules_by_product: defaultdict[int, list[ImpairmentRule]] = defaultdict(list)
    for rule in rule_rows:
        rules_by_product[rule.product_id].append(ImpairmentRule(
            product_type=rule.product_type,
            safe_stock_quantity=rule.safe_stock_quantity,
            effective_date=rule.effective_date,
        ))
    deductions = (await db.execute(
        select(
            SaleCostDetail.batch_id,
            SaleCostDetail.quantity,
            Sale.sold_at,
        )
        .join(Sale, Sale.id == SaleCostDetail.sale_id)
        .where(
            SaleCostDetail.batch_id.in_(batch_ids),
            Sale.sold_at < maximum_cutoff,
        )
    )).all()
    results = {}
    for cutoff in unique_cutoffs:
        deducted_by_batch: defaultdict[int, int] = defaultdict(int)
        for batch_id, quantity, sold_at in deductions:
            if sold_at < cutoff:
                deducted_by_batch[batch_id] += int(quantity or 0)
        eligible_rows = [
            row for row in batch_rows if row[0].arrived_at < cutoff
        ]
        layers = [
            InventoryLayer(
                batch_id=batch.id,
                product_id=batch.product_id,
                store_id=batch_store_id,
                arrived_at=batch.arrived_at.date(),
                quantity=max(0, batch.quantity - deducted_by_batch[batch.id]),
                product_type=product_type,
                safe_stock_quantity=safe_stock_quantity,
                rules=tuple(rules_by_product[batch.product_id]),
            )
            for batch, batch_store_id, product_type, safe_stock_quantity in eligible_rows
        ]
        impairments = batch_impairments(layers, (cutoff - timedelta(days=1)).date())
        results[cutoff] = sum(
            (
                batch.unit_cost * impairments[batch.id].impairment_units
                for batch, batch_store_id, *_ in eligible_rows
                if batch_store_id == store_id and batch.id in impairments
            ),
            Decimal("0"),
        )
    return results


async def _resolve_report_store(
    db: AsyncSession, user: User, store_id: int | None
) -> Store:
    if user.role != "admin":
        if user.store_id is None:
            raise HTTPException(status_code=403, detail="当前账号未绑定店铺，无法查看店铺敏感数据")
        if store_id is not None and store_id != user.store_id:
            raise HTTPException(status_code=403, detail="非管理员只能查看绑定店铺")
        store_id = user.store_id
    if store_id is None:
        store_id = await db.scalar(
            select(Store.id).where(Store.is_active.is_(True)).order_by(Store.id).limit(1)
        )
    if store_id is None:
        raise HTTPException(status_code=404, detail="暂无可用店铺")
    store = await db.get(Store, store_id)
    if not store:
        raise HTTPException(status_code=404, detail="店铺不存在")
    return store


async def _store_profit_loss_response(
    db: AsyncSession, user: User, store: Store, report_month: date,
    report: StoreProfitLossReport | None,
    *, oa_values: dict | None = None, active_store_count: int | None = None,
) -> StoreProfitLossResponse:
    auto_values = await _store_profit_loss_auto_values(
        db, store.id, report_month, store.name,
        oa_values=oa_values, active_store_count=active_store_count,
    )
    saved_manual_values = report.manual_values if report else {}
    manual_values = saved_manual_values
    if db is not None:
        manual_values = await manual_period_values(
            db, store.id, report_month, STORE_PROFIT_LOSS_MANUAL_KEYS,
            auto_values.get("_monthly_defaults"), force_monthly=True,
        )
    values = _build_store_profit_loss_values(auto_values, manual_values)
    if any(_decimal_or_zero(value) for value in (saved_manual_values or {}).get("fulfillment_cost", {}).values()):
        values["_warnings"].append("历史人工代发金额保留；当前代发按交易类型为订单的原始订单号去重，每单8 MXN及订单创建月月末汇率重新计算。")
    saved_manual_values = saved_manual_values if isinstance(saved_manual_values, dict) else {}
    remarks = report.remarks if report else {}
    rows = [
        StoreProfitLossRowResponse(
            key=key,
            label=label,
            kind=kind,
            is_auto=kind == "auto",
            is_formula=kind == "formula",
            source=source,
            value=StoreProfitLossCell(**values[key]),
            manual_value=StoreProfitLossCell(**saved_manual_values.get(key, {}))
            if kind == "manual" and isinstance(saved_manual_values.get(key), dict) else None,
            input_source=manual_values.get("_sources", {}).get(key, "manual"),
            remark=str(remarks.get(key, "")),
        )
        for key, label, kind, source in STORE_PROFIT_LOSS_ROWS
    ]
    from services.report_exchange_rates import FX_OVERRIDE_KEY, fx_setting
    settings = (getattr(report, "report_metadata", None) or {}).get(FX_OVERRIDE_KEY, {})
    settings = settings if isinstance(settings, dict) else {}
    currencies = set(settings) | {getattr(store, "settlement_currency", None) or "CNY"}
    currencies.update(item["currency"] for item in auto_values.get("_exchange_rates", [])
                      if item["report_month"] == report_month.isoformat()[:7])
    return StoreProfitLossResponse(
        store_id=store.id,
        store_name=store.name,
        store_platform=store.platform,
        report_month=report_month.strftime("%Y-%m"),
        period_label=f"{report_month.year}年{report_month.month}月",
        can_edit=user.role in ("admin", "operator"),
        updated_at=report.updated_at if report else None,
        rows=rows,
        provisional_values=values["_provisional_values"],
        salary_oa_breakdown=auto_values.get("_salary_oa_breakdown"),
        exchange_rates=auto_values.get("_exchange_rates", []),
        exchange_rate_settings=[fx_setting(currency, settings.get(currency))
                                for currency in sorted(currencies - {"CNY"})],
        fulfillment_order_counts=auto_values.get("_fulfillment_counts", {}),
        calculation_policy=STORE_PROFIT_LOSS_POLICY,
        warnings=[*values["_warnings"], *_profit_loss_pending_warnings(values["_pending_impairment"])],
    )


@router.get("/store-profit-loss", response_model=StoreProfitLossResponse)
async def get_store_profit_loss(
    report_month: date = Query(..., description="核算月份，传入该月第一天"),
    store_id: int | None = Query(default=None, ge=1),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(RequireAnyRole),
):
    """获取单店单月损益表，自动项由系统数据生成，其他项保留人工输入。"""
    if report_month.day != 1:
        raise HTTPException(status_code=400, detail="核算月份必须传入该月第一天")
    store = await _resolve_report_store(db, user, store_id)
    active_store_count, oa_values = await _prepare_profit_loss_oa_values(db, report_month, bool(store.name))
    report = await db.scalar(
        select(StoreProfitLossReport).where(
            StoreProfitLossReport.store_id == store.id,
            StoreProfitLossReport.report_month == report_month,
        )
    )
    return await _store_profit_loss_response(
        db, user, store, report_month, report,
        oa_values=oa_values, active_store_count=active_store_count,
    )


async def _load_active_store_profit_loss_values(db, report_month, active_store_count, oa_values, *, cached_values=None):
    stores = (await db.execute(select(Store).where(Store.is_active.is_(True)).order_by(Store.name, Store.id))).scalars().all()
    store_reports = []
    for store in stores:
        values = (cached_values or {}).get(store.id)
        if values is None:
            auto = await _store_profit_loss_auto_values(
                db, store.id, report_month, store.name, oa_values=oa_values, active_store_count=active_store_count,
            )
            manual = await manual_period_values(
                db, store.id, report_month, STORE_PROFIT_LOSS_MANUAL_KEYS,
                auto.get("_monthly_defaults"), force_monthly=True,
            )
            values = _build_store_profit_loss_values(auto, manual)
        store_reports.append((store, values))
    return store_reports


@router.get("/store-profit-loss-summary")
async def get_profit_loss_summary(
    report_month: date, db: AsyncSession = Depends(get_db), user: User = Depends(RequireAnyRole),
):
    if user.role != "admin":
        raise HTTPException(403, detail="跨店损益汇总仅管理员可见")
    if report_month.day != 1:
        raise HTTPException(400, detail="核算月份必须传入该月第一天")
    count, oa_values = await _prepare_profit_loss_oa_values(db, report_month, True)
    store_reports = await _load_active_store_profit_loss_values(db, report_month, count, oa_values)
    _, _, pending_periods = await _load_store_provision_context(db, _month_periods(report_month))
    pending = _profit_loss_pending_accruals(pending_periods).get("current")
    return jsonable_encoder({
        "report_month": report_month.strftime("%Y-%m"),
        "stores": [{"id": store.id, "name": store.name, "warnings": values.get("_warnings", [])}
                   for store, values in store_reports],
        "unassigned_batch_count": pending["batch_count"] if pending else 0,
        "unassigned_batches": pending["batches"] if pending else [],
        "rows": _store_profit_loss_summary_rows(store_reports, pending_periods.get("current")),
    }, custom_encoder={Decimal: str})


@router.put("/store-profit-loss", response_model=StoreProfitLossResponse)
async def update_store_profit_loss(
    data: StoreProfitLossUpdateRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(RequireOperator),
):
    """保存单店单月损益表中的人工输入。"""
    if data.report_month.day != 1:
        raise HTTPException(status_code=400, detail="核算月份必须传入该月第一天")
    store = await _resolve_report_store(db, user, data.store_id)
    from services.finance_config import financial_controls_enabled
    from services.financial_controls import scoped_store
    # Serialize creation of the shared store/month row with exchange-rate updates.
    await scoped_store(db, user, store.id, lock=True)
    manual_values = {}
    for key, cell in data.manual_values.items():
        if key not in STORE_PROFIT_LOSS_MANUAL_KEYS:
            continue
        manual_values[key] = {
            period: (
                None
                if getattr(cell, period) is None
                else str(getattr(cell, period))
            )
            for period in STORE_PROFIT_LOSS_PERIODS
        }
    remarks = {
        key: str(value).strip()[:500]
        for key, value in data.remarks.items()
        if key in STORE_PROFIT_LOSS_ROW_KEYS and str(value).strip()
    }
    report = await db.scalar(
        select(StoreProfitLossReport).where(
            StoreProfitLossReport.store_id == store.id,
            StoreProfitLossReport.report_month == data.report_month,
        ).with_for_update().execution_options(populate_existing=True)
    )
    if data.update_scope == "current_visible_remarks":
        remarks.pop("inventory_writeoff", None)
        saved_remarks = (report.remarks or {}) if report else {}
        if "inventory_writeoff" in saved_remarks:
            remarks["inventory_writeoff"] = saved_remarks["inventory_writeoff"]
    current_month_only = data.update_scope != "all"
    saved_values = report.manual_values if report else {}
    if current_month_only:
        # 页面仅编辑本月；不能把未提交的上月/年累计人工值清空或固化OA默认值。
        keys = (set(saved_values) | set(manual_values)) & STORE_PROFIT_LOSS_MANUAL_KEYS
        manual_values = {
            key: {
                "current": manual_values.get(key, {}).get("current"),
                "previous": saved_values.get(key, {}).get("previous"),
                "ytd": saved_values.get(key, {}).get("ytd"),
            }
            for key in keys
        }
    # 兼容未提交新科目的旧客户端，显式提交空值仍可清除手填金额。
    preserved_keys = {"fulfillment_cost"} | (STORE_PROFIT_LOSS_NET_PROFIT_INPUTS - data.manual_values.keys())
    for key in preserved_keys:
        if key in saved_values:
            manual_values[key] = saved_values[key]
    if financial_controls_enabled():
        from models import FinancialExpenseSource
        ledger_keys = (await db.execute(select(FinancialExpenseSource.category).where(
            FinancialExpenseSource.store_id == store.id,
            FinancialExpenseSource.report_month == data.report_month,
            FinancialExpenseSource.mode == "ledger").with_for_update())).scalars().all()
        for key in ledger_keys:
            if key in saved_values:
                manual_values[key] = saved_values[key]
            else:
                manual_values.pop(key, None)
    if report is None:
        report = StoreProfitLossReport(
            store_id=store.id,
            report_month=data.report_month,
            manual_values=manual_values,
            remarks=remarks,
            updated_by_user_id=user.id,
        )
        db.add(report)
    else:
        report.manual_values = manual_values
        report.remarks = remarks
        report.updated_by_user_id = user.id
    metadata = dict(getattr(report, "report_metadata", None) or {})
    metadata["manual_period_mode"] = "monthly" if current_month_only else "legacy"
    report.report_metadata = metadata
    await db.commit()
    active_store_count, oa_values = await _prepare_profit_loss_oa_values(db, data.report_month, bool(store.name))
    await db.refresh(report)
    return await _store_profit_loss_response(
        db, user, store, data.report_month, report,
        oa_values=oa_values, active_store_count=active_store_count,
    )


@router.get("/store-exchange-rate/reference")
async def store_exchange_rate_reference(
    store_id: int = Query(..., ge=1), report_month: date = Query(...),
    currency: str = Query(..., pattern=r"^[A-Z]{3}$"),
    db: AsyncSession = Depends(get_db), user: User = Depends(RequireAnyRole),
):
    from services.report_exchange_rates import monthly_report_rates, rate_key, report_today
    await _resolve_report_store(db, user, store_id)
    if report_month.day != 1 or report_month > report_today().replace(day=1):
        raise HTTPException(400, detail={"code": "report_fx_month_invalid", "message": "请选择当前或历史核算月份的第一天"})
    # Scope is verified; release the read transaction before external I/O.
    await db.commit()
    rates = await monthly_report_rates(db, {(currency, report_month)})
    return rates[rate_key(currency, report_month)]


@router.put("/store-exchange-rate")
async def update_store_exchange_rate(
    data: StoreExchangeRateUpdateRequest,
    db: AsyncSession = Depends(get_db), user: User = Depends(RequireOperator),
):
    from services.financial_controls import scoped_store
    from services.report_exchange_rates import FX_OVERRIDE_KEY, fx_setting, invalidate_report_rates, manual_rate_text, report_today
    store = await _resolve_report_store(db, user, data.store_id)
    if data.report_month.day != 1 or data.report_month > report_today().replace(day=1):
        raise HTTPException(400, detail={"code": "report_fx_month_invalid", "message": "请选择当前或历史核算月份"})
    await scoped_store(db, user, store.id, lock=True)
    report = await db.scalar(select(StoreProfitLossReport).where(
        StoreProfitLossReport.store_id == store.id,
        StoreProfitLossReport.report_month == data.report_month,
    ).with_for_update().execution_options(populate_existing=True))
    metadata = dict(report.report_metadata or {}) if report else {"manual_period_mode": "monthly"}
    settings = dict(metadata.get(FX_OVERRIDE_KEY) or {})
    previous = fx_setting(data.currency, settings.get(data.currency))
    if previous["revision"] != data.expected_revision:
        raise HTTPException(409, detail={"code": "report_fx_conflict", "message": "汇率已被其他操作修改，请刷新报表后重试"})
    setting = {
        "mode": data.mode, "manual_rate": manual_rate_text(data.manual_rate),
        "revision": previous["revision"] + 1, "note": data.note.strip(),
        "updated_by_user_id": user.id, "updated_by": user.username,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    settings[data.currency] = setting
    metadata[FX_OVERRIDE_KEY] = settings
    if report is None:
        report = StoreProfitLossReport(store_id=store.id, report_month=data.report_month,
                                      manual_values={}, remarks={})
        db.add(report)
    report.report_metadata = metadata
    report.updated_by_user_id = user.id
    await db.commit()
    invalidate_report_rates(db)
    return {"store_id": store.id, "report_month": data.report_month.isoformat()[:7],
            "setting": fx_setting(data.currency, setting)}


def _build_inventory_impairment_workbook(rows: list[dict], report_date: date) -> tuple[Workbook, dict]:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = INVENTORY_IMPAIRMENT_SHEET
    sheet.append(INVENTORY_IMPAIRMENT_HEADERS)
    cache = {}
    records = []
    for number, item in enumerate(rows, 2):
        inventory = item.get("inventory_amount", item["unit_cost"] * item["quantity"])
        book = _subtract_known(inventory, item["impairment_amount"])
        difference = _subtract_known(book, item["previous_book_value"])
        previous_note = "待核对" if item["previous_book_value"] is None else f"{item['previous_book_value']:.4f}"
        record = [item["store_name"], item["sku"], item["product_name"], item["arrived_at"],
                  max(0, (report_date - item["arrived_at"]).days), item["unit_cost"], item["original_quantity"],
                  item["original_inventory_amount"], item["sold_quantity"], item["sold_cost_amount"], item["quantity"],
                  item["provision_quantity"], inventory, item["impairment_rate"], item["impairment_amount"], book,
                  difference, item["monthly_impairment_amount"], _inventory_status(item),
                  f"批次号：{item['batch_no']}；上月末库存：{item['previous_month_quantity']}；上月末账面价值：{previous_note}；{item['comparison_note']}",
                  item["opening_impairment_amount"], item["monthly_total_impairment_amount"], item["monthly_writeoff_amount"],
                  item.get("monthly_transfer_in_amount", Decimal(0)), item.get("monthly_transfer_out_amount", Decimal(0))]
        records.append(record)
        sheet.append(record)
        formulas = {
            5: f'=IF(D{number}="","",{_excel_date(report_date)}-D{number})',
            8: f'=IF(OR(F{number}="",G{number}=""),"",F{number}*G{number})',
            13: f'=IF(OR(F{number}="",K{number}=""),"",F{number}*K{number})',
            16: f'=IF(OR(M{number}="",O{number}=""),"",M{number}-O{number})',
        }
        if item.get("impairment_allocation_applied"):
            # 店铺金额保留分摊精度；Excel重算不能用折算数量乘单价覆盖已分摊值。
            formulas.pop(8)
            formulas.pop(13)
        for column, formula in formulas.items():
            cell = sheet.cell(number, column, formula)
            if record[column - 1] is not None:
                cache[cell.coordinate] = record[column - 1]
        for column in (1, 2, 3, 19, 20):
            sheet.cell(number, column).data_type = "s"
        sheet.cell(number, 4).number_format = "yyyy-mm-dd"
    total_row = len(rows) + 2
    sheet.cell(total_row, 1, "合计")
    sum_columns = (7, 8, 9, 10, 11, 12, 13, 15, 16, 17, 18, 21, 22, 23, 24, 25)
    for column in sum_columns:
        total = _sum_known(record[column - 1] for record in records)
        if total is None:
            continue
        cell = sheet.cell(total_row, column)
        if records:
            letter = cell.column_letter
            cell.value = f"=SUM({letter}2:{letter}{total_row - 1})"
            cache[cell.coordinate] = total
        else:
            cell.value = 0
    _style_financial_sheet(sheet, INVENTORY_IMPAIRMENT_HEADERS, "C00000")
    allocated_quantities = any(item.get("impairment_allocation_applied") for item in rows)
    for row in sheet.iter_rows(min_row=2, max_row=total_row):
        for column in (6, 8, 10, 13, 15, 16, 17, 18, 21, 22, 23, 24, 25):
            row[column - 1].number_format = '¥#,##0.00'
        for column in (7, 9, 11, 12):
            row[column - 1].number_format = '#,##0.####' if allocated_quantities else '#,##0'
        row[13].number_format = '0.00%'
    for cell in sheet[total_row]:
        cell.fill = PatternFill("solid", fgColor="F2F2F2")
        cell.font = Font(name="等线", size=10, bold=True)
    sheet.append(["报告截止日", report_date.isoformat(), "上月末", _previous_month_end(report_date).isoformat()])
    widths = [18,18,28,13,12,18,14,22,18,24,15,12,23,16,25,23,25,24,18,62,24,24,24,24,24]
    for column, width in enumerate(widths, 1):
        sheet.column_dimensions[sheet.cell(1,column).column_letter].width = width
    sheet.auto_filter.ref = f"A1:Y{max(1,total_row - 1)}"
    sheet.print_title_rows = "1:1"
    sheet.print_area = f"A1:Y{sheet.max_row}"
    sheet.page_setup.orientation = "landscape"
    sheet.page_setup.fitToWidth = 1
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    return workbook, cache


def _workbook_bytes_with_formula_cache(
    workbook: Workbook, formula_cache: dict[str, int | Decimal | str]
) -> BytesIO:
    """Save formulas and their last-calculated values for Excel Protected View."""
    raw_output = BytesIO()
    workbook.save(raw_output)
    raw_output.seek(0)

    spreadsheet_namespace = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    output = BytesIO()
    with ZipFile(raw_output, "r") as source, ZipFile(output, "w", ZIP_DEFLATED) as target:
        for member in source.infolist():
            content = source.read(member.filename)
            if member.filename == "xl/worksheets/sheet1.xml":
                root = ElementTree.fromstring(content)
                for cell in root.findall(f".//{{{spreadsheet_namespace}}}c"):
                    coordinate = cell.attrib.get("r")
                    if coordinate not in formula_cache:
                        continue
                    formula = cell.find(f"{{{spreadsheet_namespace}}}f")
                    if formula is None:
                        continue
                    cached_value = formula_cache[coordinate]
                    value = cell.find(f"{{{spreadsheet_namespace}}}v")
                    if value is None:
                        value = ElementTree.SubElement(cell, f"{{{spreadsheet_namespace}}}v")
                    if isinstance(cached_value, str):
                        cell.set("t", "str")
                        value.text = cached_value
                    else:
                        cell.attrib.pop("t", None)
                        value.text = (
                            format(cached_value, "f")
                            if isinstance(cached_value, Decimal)
                            else str(cached_value)
                        )
                # 使用序列化器生成的命名空间前缀，避免导出线程修改全局注册表。
                content = ElementTree.tostring(root, encoding="utf-8", xml_declaration=True)
            target.writestr(member, content)
    output.seek(0)
    return output


FINANCIAL_ATTACHMENT_SHEET = "09-店铺损益表"
STORE_PROFIT_LOSS_SUMMARY_SHEET = "10-各店铺损益汇总表"
PRODUCT_LINE_PROFIT_SHEET = "12-各产品线毛利分析表"
PRODUCT_PROFIT_TEXT = {"zh-CN": {
    "product": "商品编码 / 名称", "quantity": "本月出库数量",
    "missing_product": "商品资料缺失，需核对本地商品编码与名称。",
    "settlement": "未分配商品（结算调整/赔付）",
    "settlement_note": "无可靠本地商品关联的结算调整和赔付单独列示，不根据平台SKU或标题推定商品。",
    "writeoff_note": "按批次跌价归属店铺抵减销售转销；出库数量仍按实际销售店铺统计。",
    "writeoff_pending": "批次跌价归属或历史流水待核对，相关成本和毛利暂缺。",
}}
PRODUCT_LINE_ALLOCATED_REVENUE_KEYS = ("shipping_revenue", "other_revenue")
PRODUCT_LINE_ALLOCATED_COST_KEYS = (
    "customs_import_tax", "local_logistics_cost", "fulfillment_cost",
)


def _excel_number(value: Decimal | int | float | None):
    if value is None:
        return None
    return float(value)


def _style_financial_sheet(sheet, headers: list[str], fill_color: str = "1F4E78") -> None:
    header_fill = PatternFill("solid", fgColor=fill_color)
    thin_gray = Side(style="thin", color="D9E1F2")
    border = Border(left=thin_gray, right=thin_gray, top=thin_gray, bottom=thin_gray)
    for cell in sheet[1]:
        cell.fill = header_fill
        cell.font = Font(name="等线", size=10, bold=True, color="FFFFFF")
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = border
    sheet.row_dimensions[1].height = 30
    sheet.freeze_panes = "B2"
    sheet.sheet_view.showGridLines = False
    for row in sheet.iter_rows(min_row=2, max_row=sheet.max_row, max_col=len(headers)):
        for cell in row:
            cell.alignment = Alignment(vertical="center")
            cell.border = border


def _build_inventory_impairment_summary_sheet(
    workbook: Workbook, rows: list[dict], report_date: date, *, use_active_sheet: bool = False,
) -> None:
    sheet = workbook.active if use_active_sheet else workbook.create_sheet()
    sheet.title = INVENTORY_IMPAIRMENT_SUMMARY_SHEET
    columns = INVENTORY_IMPAIRMENT_SUMMARY_COLUMNS
    sheet.append([label for _key, label in columns])
    for item in rows:
        sheet.append([item[key] for key, _label in columns])
    total = ["合计", "", ""]
    for key, _label in columns[3:]:
        total.append("" if key == "comparison_note" else _sum_known(item[key] for item in rows))
    sheet.append(total)
    _style_financial_sheet(sheet, [label for _key, label in columns], "C00000")
    quantity_keys = {"batch_count", "original_quantity", "sold_quantity", "quantity", "provision_quantity"}
    allocated_quantities = any(item.get("impairment_allocation_applied") for item in rows)
    wrapped_stores = False
    store_prefixes = tuple(prefix for prefix in _SKU_SUMMARY_STORE_PREFIXES.values() if prefix)
    store_alignment = Alignment(vertical="center", wrap_text=True)
    for row in sheet.iter_rows(min_row=2):
        store_cell = row[0]
        label = store_cell.value
        if isinstance(label, str) and ("\n" in label or label.startswith(store_prefixes)):
            store_cell.alignment = store_alignment
            wrapped_stores = True
        for column, (key, _label) in enumerate(columns, 1):
            cell = row[column - 1]
            if key in {"store_name", "sku", "product_name", "comparison_note"}:
                cell.data_type = "s"
            elif column >= 4:
                cell.number_format = ('#,##0.####' if allocated_quantities and key != "batch_count" else '#,##0') if key in quantity_keys else '¥#,##0.00'
    total_row = len(rows) + 2
    for cell in sheet[total_row]:
        cell.fill = PatternFill("solid", fgColor="F2F2F2")
        cell.font = Font(name="等线", size=10, bold=True)
    sheet.append(["报告截止日", report_date.isoformat()])
    for number in range(1, len(columns) + 1):
        sheet.column_dimensions[sheet.cell(1,number).column_letter].width = 36 if number in (3,16) else 23
    if wrapped_stores:
        sheet.column_dimensions["A"].width = 48
    last_column = sheet.cell(1, len(columns)).column_letter
    sheet.auto_filter.ref = f"A1:{last_column}{max(1,total_row - 1)}"
    sheet.print_title_rows = "1:1"
    sheet.print_area = f"A1:{last_column}{sheet.max_row}"
    sheet.page_setup.orientation = "landscape"
    sheet.page_setup.fitToWidth = 1
    sheet.sheet_properties.pageSetUpPr.fitToPage = True


def _format_profit_loss_sheet(sheet, first_data_row: int, last_data_row: int, row_definitions=None) -> None:
    row_definitions = row_definitions or STORE_PROFIT_LOSS_ROWS
    for row_number in range(first_data_row, last_data_row + 1):
        key = row_definitions[row_number - first_data_row][0]
        for column in range(2, 5):
            sheet.cell(row_number, column).number_format = "0.00%" if key == "gross_margin" else '¥#,##0.00'
        kind = row_definitions[row_number - first_data_row][2]
        if kind == "formula":
            for cell in sheet[row_number]:
                cell.fill = PatternFill("solid", fgColor="EEF3F8")
                cell.font = Font(name="等线", size=10, bold=True)
        elif kind == "auto":
            for cell in sheet[row_number][1:4]:
                cell.fill = PatternFill("solid", fgColor="FFF2CC")


def _profit_loss_provisional_format(key):
    label = "暂算" if key in PROFIT_LOSS_PROFIT_KEYS else "已归属"
    return f'¥#,##0.00"（{label}）"'


def _build_store_profit_loss_sheet(
    workbook: Workbook,
    store: Store,
    report_month: date,
    values: dict[str, dict[str, Decimal | None]],
    remarks: dict,
    *, row_definitions=None,
) -> None:
    sheet = workbook.create_sheet(FINANCIAL_ATTACHMENT_SHEET)
    headers = ["项目", "本月金额", "上月金额", "本年累计", "备注"]
    sheet.append(headers)
    # 固定月度版本传入归档行定义，实时附件采用当前展示行。
    if row_definitions is None:
        row_definitions = [row for row in STORE_PROFIT_LOSS_ROWS if row[0] != "inventory_writeoff"]
    definitions = [row for row in row_definitions if row[0] in values]
    provisional_cells = []
    for key, label, _kind, _source in definitions:
        amounts = []
        provisional = values.get("_provisional_values", {}).get(key, {})
        for column, period in enumerate(STORE_PROFIT_LOSS_PERIODS, 2):
            amount = values[key].get(period)
            if amount is None and provisional.get(period) is not None:
                amount = provisional[period]
                provisional_cells.append((sheet.max_row + 1, column, key))
            amounts.append(_excel_number(amount))
        sheet.append([
            label, *amounts,
            str(remarks.get(key, "")) if isinstance(remarks, dict) else "",
        ])
        sheet.cell(sheet.max_row, 5).data_type = "s"
    first_data_row = 2
    last_data_row = 1 + len(definitions)
    _style_financial_sheet(sheet, headers)
    _format_profit_loss_sheet(sheet, first_data_row, last_data_row, definitions)
    for row_number, column, key in provisional_cells:
        sheet.cell(row_number, column).number_format = _profit_loss_provisional_format(key)
    metadata = [
        ["店铺", store.name, None, None, None],
        ["所属平台", store.platform, None, None, None],
        ["核算期间", f"{report_month.year}年{report_month.month}月", None, None, None],
    ]
    from services.report_exchange_rates import rate_evidence_text
    metadata.extend([["月度汇率", rate_evidence_text(item), None, None, None]
                     for item in values.get("_exchange_rates", [])])
    counts = values.get("_fulfillment_counts", {})
    if counts:
        metadata.append(["履约订单数", f"本月{counts.get('current', 0)}单，上月{counts.get('previous', 0)}单，本年累计{counts.get('ytd', 0)}单", None, None, None])
    warnings = [*values.get("_warnings", []), *_profit_loss_pending_warnings(values.get("_pending_impairment", {}))]
    metadata.extend([["待核对", note, None, None, None] for note in warnings])
    for row in metadata:
        sheet.append(row)
    for row_number in range(last_data_row + 1, sheet.max_row + 1):
        if sheet.cell(row_number, 1).value in ("月度汇率", "履约订单数"):
            sheet.merge_cells(start_row=row_number, start_column=2, end_row=row_number, end_column=5)
            sheet.row_dimensions[row_number].height = 30
        sheet.cell(row_number, 1).font = Font(name="等线", size=10, bold=row_number == last_data_row + 1)
        sheet.cell(row_number, 2).font = Font(name="等线", size=10, color="666666")
        for column in range(1, 6):
            sheet.cell(row_number, column).alignment = Alignment(vertical="center", wrap_text=True)
    widths = {"A": 28, "B": 16, "C": 16, "D": 16, "E": 42}
    for column, width in widths.items():
        sheet.column_dimensions[column].width = width
    for column in {column for _row, column, _key in provisional_cells}:
        sheet.column_dimensions[sheet.cell(1, column).column_letter].width = 22
    sheet.auto_filter.ref = f"A1:E{last_data_row}"
    sheet.print_title_rows = "1:1"
    sheet.print_area = f"A1:E{sheet.max_row}"
    sheet.page_setup.orientation = "landscape"
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0
    sheet.sheet_properties.pageSetUpPr.fitToPage = True


def _store_profit_loss_summary_rows(store_reports, pending=None):
    rows = []
    revenue_total = _sum_known(values["operating_revenue"].get("current") for _store, values in store_reports)
    pending_amounts = {}
    if pending:
        pending_amounts["inventory_writeoff"] = pending["inventory_writeoff"]
        if "inventory_impairment" in pending["affected_keys"]:
            accrued = pending["inventory_impairment"]
            pending_amounts.update(inventory_impairment=accrued, asset_impairment_loss=accrued)
            pending_amounts.update(dict.fromkeys(PROFIT_LOSS_PROFIT_KEYS, None if accrued is None else -accrued))
    for key, label, _kind, _source in STORE_PROFIT_LOSS_ROWS:
        store_values = [
            (values[key].get("current") if key in STORE_PROFIT_LOSS_AUTO_KEYS | STORE_PROFIT_LOSS_FORMULA_KEYS
             or key in values.get("_unknown", {}).get("current", [])
             else _decimal_or_zero(values[key].get("current"))) for _store, values in store_reports
        ]
        if key == "gross_margin":
            total = _margin_known(_sum_known(values["gross_profit"].get("current") for _store, values in store_reports), revenue_total)
            ratio = None
        else:
            total = _sum_known(store_values)
            ratio = _margin_known(total, revenue_total)
        row = {"key": key, "label": label, "kind": _kind,
               "values": store_values, "total": total, "ratio": ratio}
        if key in pending_amounts:
            provisional = [values.get("_provisional_values", {}).get(key, {}).get("current")
                           for _store, values in store_reports]
            shown_store_values = [value if value is not None else fallback
                                  for value, fallback in zip(store_values, provisional)]
            pending_amount = pending_amounts[key]
            combined = _sum_known([*shown_store_values, pending_amount])
            row.update(provisional_values=provisional, unassigned_value=pending_amount,
                       total_including_unassigned=combined,
                       ratio_including_unassigned=_margin_known(combined, revenue_total))
        rows.append(row)
    return rows


def _build_store_profit_loss_summary_sheet(
    workbook: Workbook,
    store_reports: list[tuple[Store, dict[str, dict[str, Decimal | None]]]],
    report_month: date, pending=None,
) -> None:
    sheet = workbook.create_sheet(STORE_PROFIT_LOSS_SUMMARY_SHEET)
    headers = ["项目", *(store.name for store, _values in store_reports)]
    if pending:
        headers.append(PROFIT_LOSS_UNASSIGNED_LABEL)
    headers.extend(("合计", "占比"))
    sheet.append(headers)
    rows = [row for row in _store_profit_loss_summary_rows(store_reports, pending)
            if row["key"] != "inventory_writeoff"]
    for row in rows:
        provisional = row.get("provisional_values", [None] * len(store_reports))
        amounts = [_excel_number(value if value is not None else fallback)
                   for value, fallback in zip(row["values"], provisional)]
        if pending:
            pending_value = row.get("unassigned_value")
            amounts.append("待核对" if "unassigned_value" in row and pending_value is None else _excel_number(pending_value))
        total = row.get("total_including_unassigned", row["total"])
        ratio = row.get("ratio_including_unassigned", row["ratio"])
        sheet.append([row["label"], *amounts, _excel_number(total), _excel_number(ratio)])
    last_data_row = 1 + len(rows)
    _style_financial_sheet(sheet, headers)
    for row_number, row in enumerate(rows, start=2):
        key = row["key"]
        for column in range(2, len(headers) + 1):
            sheet.cell(row_number, column).number_format = "0.00%" if key == "gross_margin" or column == len(headers) else '¥#,##0.00'
        for column, value in enumerate(row.get("provisional_values", []), 2):
            if value is not None:
                sheet.cell(row_number, column).number_format = _profit_loss_provisional_format(key)
        if key == "gross_margin":
            sheet.cell(row_number, len(headers)).number_format = "General"
        if row["kind"] == "formula":
            for cell in sheet[row_number]:
                cell.fill = PatternFill("solid", fgColor="EEF3F8")
                cell.font = Font(name="等线", size=10, bold=True)
    sheet.append(["店铺数量", len(store_reports)] + [None] * (len(headers) - 2))
    sheet.append(["核算期间", f"{report_month.year}年{report_month.month}月"] + [None] * (len(headers) - 2))
    if pending:
        for note in _profit_loss_pending_warnings({"current": pending}):
            sheet.append(["待核对", note])
    for store, values in store_reports:
        for note in values.get("_warnings", []):
            sheet.append(["待核对", f"{store.name}：{note}"] + [None] * (len(headers) - 2))
    if pending and (batches := pending.get("batches")):
        sheet.append(["待分配跌价明细", report_month.strftime("%Y-%m")])
        sheet.append(["批次号", "SKU", "待分配计提（元）", "待分配转销（元）"])
        for cell in sheet[sheet.max_row]:
            cell.fill = PatternFill("solid", fgColor="EEF3F8")
            cell.font = Font(name="等线", size=10, bold=True)
        for batch in batches:
            amounts = ["待核对" if batch[key] is None else _excel_number(batch[key])
                       for key in PROFIT_LOSS_PROVISION_KEYS]
            sheet.append([batch["batch_no"], batch["sku"], *amounts])
            batch_no_cell, sku_cell, accrual_cell, writeoff_cell = sheet[sheet.max_row][:4]
            batch_no_cell.data_type = sku_cell.data_type = "s"
            accrual_cell.number_format = writeoff_cell.number_format = '¥#,##0.00'
    for row_number in range(last_data_row + 1, sheet.max_row + 1):
        for column in range(1, len(headers) + 1):
            sheet.cell(row_number, column).alignment = Alignment(vertical="center", wrap_text=True)
    sheet.column_dimensions["A"].width = 28
    for column in range(2, len(headers) + 1):
        sheet.column_dimensions[sheet.cell(1, column).column_letter].width = 22 if pending else 16
    sheet.column_dimensions[sheet.cell(1, len(headers)).column_letter].width = 14
    sheet.auto_filter.ref = f"A1:{sheet.cell(last_data_row, len(headers)).coordinate}"
    sheet.print_title_rows = "1:1"
    sheet.print_area = f"A1:{sheet.cell(sheet.max_row, len(headers)).coordinate}"
    sheet.page_setup.orientation = "landscape"
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0
    sheet.sheet_properties.pageSetUpPr.fitToPage = True


def _mapping_effective_on(mapping: StoreProduct, as_of: date) -> bool:
    if not mapping.is_active or mapping.effective_from > as_of:
        return False
    return mapping.effective_to is None or as_of <= mapping.effective_to


def _lookup_key(value) -> str:
    return " ".join(str(value or "").casefold().split())


def _product_line_mapping_for_sale(
    mappings_by_store_product: dict[tuple[int, int], list[tuple[StoreProduct, ProductLine, Product]]],
    store_id: int | None,
    product_id: int,
    as_of: date,
    source_skus: set[str] | None = None,
) -> tuple[StoreProduct, ProductLine, Product] | None:
    if store_id is None:
        return None
    candidates = [
        item for item in mappings_by_store_product.get((store_id, product_id), [])
        if _mapping_effective_on(item[0], as_of)
    ]
    if not source_skus:
        return None
    normalized_source_skus = {_lookup_key(value) for value in source_skus if value}
    if not normalized_source_skus:
        return None
    matched = [
        item for item in candidates
        if _lookup_key(item[0].platform_sku_id) in normalized_source_skus
        or _lookup_key(item[0].store_sku) in normalized_source_skus
    ]
    if not matched:
        return None
    candidates = matched
    product_line_ids = {item[1].id for item in candidates}
    if len(product_line_ids) != 1:
        return None
    return max(candidates, key=lambda item: item[0].effective_from) if candidates else None


def _allocate_store_profit_loss_to_product_lines(
    line_data: dict[int | None, dict],
    revenue_by_store_line: dict[int, dict[int | None, dict[str, Decimal]]],
    manual_values_by_store: dict[int, dict],
    unknown_store_periods=None,
) -> None:
    """Allocate store-level revenue and direct costs by product-line sales share."""
    for store_id, line_revenues in revenue_by_store_line.items():
        manual_values = manual_values_by_store.get(store_id, {})
        for period in STORE_PROFIT_LOSS_PERIODS:
            unknown_keys = set(manual_values.get("_unknown", {}).get(period, []))
            if unknown_keys & (set(PRODUCT_LINE_ALLOCATED_REVENUE_KEYS) | set(PRODUCT_LINE_ALLOCATED_COST_KEYS)):
                for line_id in line_revenues:
                    if unknown_keys & set(PRODUCT_LINE_ALLOCATED_REVENUE_KEYS):
                        line_data[line_id].setdefault("_unknown_revenue_periods", set()).add(period)
                    if unknown_keys & set(PRODUCT_LINE_ALLOCATED_COST_KEYS):
                        line_data[line_id].setdefault("_unknown_cost_periods", set()).add(period)
                    line_data[line_id]["note"] += "；分摊费用明细尚未确认，相关金额待核对。"
                continue
            period_total = sum(
                (values[period] for values in line_revenues.values()), Decimal("0")
            )
            if not period_total:
                continue
            revenue_to_allocate = sum(
                (
                    _decimal_or_zero(manual_values.get(key, {}).get(period))
                    for key in PRODUCT_LINE_ALLOCATED_REVENUE_KEYS
                ),
                Decimal("0"),
            )
            cost_to_allocate = sum(
                (
                    _decimal_or_zero(manual_values.get(key, {}).get(period))
                    for key in PRODUCT_LINE_ALLOCATED_COST_KEYS
                ),
                Decimal("0"),
            )
            if period in (unknown_store_periods or {}).get(store_id, set()):
                for line_id in line_revenues:
                    item = line_data[line_id]
                    if revenue_to_allocate:
                        item.setdefault("_unknown_revenue_periods", set()).add(period)
                    if cost_to_allocate:
                        item.setdefault("_unknown_cost_periods", set()).add(period)
                    if revenue_to_allocate or cost_to_allocate:
                        item["note"] += "；店铺收入不完整，人工金额分摊待核对。"
                continue
            for line_id, values in line_revenues.items():
                share = values[period] / period_total
                line_data[line_id][period]["revenue"] += revenue_to_allocate * share
                line_data[line_id][period]["cost"] += cost_to_allocate * share


def _allocate_monthly_fulfillment_cost(
    line_data, monthly_revenues, fulfillment, monthly_rates, periods, unknown_store_months,
) -> None:
    """代发费先按各店各月收入分摊，再加至本月/上月/YTD，避免累计比例重分历史费用。"""
    from services.report_exchange_rates import convert_report_amount

    for month, orders in fulfillment.items():
        counts = defaultdict(int)
        for store_id, _order in orders:
            counts[store_id] += 1
        selected_periods = {period for period, (start, end) in periods.items() if start <= month < end}
        for store_id, count in counts.items():
            amount = convert_report_amount(Decimal(8) * count, monthly_rates[(store_id, "MXN", month)])
            if amount == 0:
                continue
            revenues = monthly_revenues[store_id][month]
            revenue_unknown = (store_id, month) in unknown_store_months
            if not revenue_unknown:
                revenues = {line_id: revenue for line_id, revenue in revenues.items() if revenue != 0}
            if not revenues or (not sum(revenues.values(), Decimal(0)) and not revenue_unknown):
                item = line_data.setdefault("unallocated_fulfillment", {
                    "name": "未分配产品线（代发成本）", "sku_ids": set(),
                    "row_type": "unallocated_fulfillment", "current_quantity": 0,
                    **{p: {"revenue": Decimal(0), "cost": Decimal(0)} for p in periods},
                    "note": "交易类型为订单的记录产生代发成本，但该店铺当月收入为0，未按收入分摊。"})
                for period in selected_periods:
                    if amount is None:
                        item.setdefault("_unknown_cost_periods", set()).add(period)
                    else:
                        item[period]["cost"] += amount
                continue
            # 复用分摊规则，但分母只包含这一个月；YTD直接累加同一笔月度分摊结果。
            inputs = {"fulfillment_cost": {
                period: amount if period in selected_periods else Decimal(0) for period in periods}}
            if amount is None or revenue_unknown:
                inputs["_unknown"] = {period: ["fulfillment_cost"] for period in selected_periods}
            _allocate_store_profit_loss_to_product_lines(line_data, {
                store_id: {line_id: {period: revenue if period in selected_periods else Decimal(0)
                                     for period in periods} for line_id, revenue in revenues.items()}
            }, {store_id: inputs})


async def _product_line_profit_data(
    db: AsyncSession,
    store_ids: set[int],
    report_month: date,
    report_date: date,
) -> list[dict]:
    periods = _month_periods(report_month)
    ytd_start, ytd_end = periods["ytd"]
    read_start = min(start for start, _end in periods.values())
    # 路由/报表名称保留；分组以已保存的本地商品ID为准，不再依赖店铺SKU产品线映射。
    line_data: dict[int | str, dict] = {}
    labels = PRODUCT_PROFIT_TEXT["zh-CN"]

    def product_item(product_id: int | None) -> dict:
        key = product_id if product_id is not None else "unallocated_settlement"
        return line_data.setdefault(key, {
            "name": "" if product_id is not None else labels["settlement"],
            "product_id": product_id, "sku": None, "product_name": None,
            "row_type": "product" if product_id is not None else "unallocated_settlement",
            "current_quantity": 0, "sku_ids": {product_id} if product_id is not None else set(),
            **{period: {"revenue": Decimal(0), "cost": Decimal(0)} for period in periods},
            "note": "" if product_id is not None else labels["settlement_note"],
        })
    revenue_by_store_line: defaultdict[
        int, defaultdict[int | None, dict[str, Decimal]]
    ] = defaultdict(lambda: defaultdict(
        lambda: {period: Decimal("0") for period in STORE_PROFIT_LOSS_PERIODS}
    ))
    unknown_store_periods = defaultdict(set)
    monthly_revenues = defaultdict(lambda: defaultdict(lambda: defaultdict(lambda: Decimal(0))))
    unknown_store_months = set()
    sales = list((await db.execute(
        select(Sale, User.store_id)
        .outerjoin(User, User.id == Sale.user_id)
        .where(
            inventory_sales_condition(),
            Sale.sold_at >= datetime.combine(read_start, time.min),
            Sale.sold_at < datetime.combine(ytd_end, time.min),
            or_(
                Sale.store_id.in_(store_ids),
                and_(Sale.store_id.is_(None), User.store_id.in_(store_ids)),
            ),
        )
    )).all()) if store_ids else []
    import_context_by_sale: dict[int, dict] = {}
    if sales:
        from routers.sales import _sale_import_context

        import_context_by_sale, _ = await _sale_import_context(db, [sale for sale, _user_store_id in sales])

    from services.report_exchange_rates import monthly_store_report_rates, store_rate_key, convert_report_amount, load_fulfillment_orders
    fulfillment = await load_fulfillment_orders(db, store_ids, read_start, ytd_end,
                                     [sale for sale, _ in sales], import_context_by_sale,
                                     {sale.id: sale.store_id or owner for sale, owner in sales})
    income_only_review_ids = set()
    income_only_ids = await income_only_sale_ids(db, [sale.id for sale, _ in sales], review_ids=income_only_review_ids)
    requirements = {store_rate_key(sale.store_id or owner, import_context_by_sale.get(sale.id, {}).get("currency"), sale.sold_at.date()) for sale, owner in sales}
    requirements.update((owner, "MXN", month) for month, orders in fulfillment.items() for owner, _ in orders)
    monthly_rates = await monthly_store_report_rates(db, requirements)
    sale_line_by_id: dict[int, int | None] = {}
    for sale, user_store_id in sales:
        sale_store_id = sale.store_id or user_store_id
        line_id = sale.product_id
        item = product_item(line_id)
        if periods["current"][0] <= sale.sold_at.date() < periods["current"][1]:
            item["current_quantity"] += sale.quantity
        sale_line_by_id[sale.id] = line_id
        context = import_context_by_sale.get(sale.id, {})
        rate = monthly_rates[store_rate_key(sale_store_id, context.get("currency"), sale.sold_at.date())]
        revenue = convert_report_amount(context.get("source_net_product_sales", sale.selling_price * sale.quantity), rate)
        other_expense = convert_report_amount(context.get("source_other_expense", sale.platform_fee), rate)
        month = sale.sold_at.date().replace(day=1)
        monthly_revenues[sale_store_id][month][line_id] += revenue if revenue is not None else Decimal(0)
        if revenue is None:
            unknown_store_months.add((sale_store_id, month))
        for period, (start, end) in periods.items():
            if not start <= sale.sold_at.date() < end:
                continue
            if sale.id in income_only_review_ids:
                item.setdefault("_unknown_cost_periods", set()).add(period)
            if revenue is None:
                unknown_store_periods[sale_store_id].add(period)
                item.setdefault("_unknown_revenue_periods", set()).add(period)
            else:
                item[period]["revenue"] += revenue
                if sale_store_id is not None:
                    revenue_by_store_line[sale_store_id][line_id][period] += revenue
            if other_expense is None:
                item.setdefault("_unknown_cost_periods", set()).add(period)
            else:
                item[period]["cost"] += other_expense
        if revenue is None or other_expense is None:
            item["note"] += "；销售月末汇率缺失，相关收入、费用及毛利待核对。"
        if sale.id in income_only_review_ids:
            note = CLASSIFICATION_TEXT["zh-CN"]["income_only_conflict"]
            if note not in item["note"]:
                item["note"] = f"{item['note']}；{note}".strip("；")

    if sales:
        cost_rows = (await db.execute(
            select(SaleCostDetail, InventoryBatch, Sale)
            .join(Sale, Sale.id == SaleCostDetail.sale_id)
            .join(InventoryBatch, InventoryBatch.id == SaleCostDetail.batch_id)
            .where(SaleCostDetail.sale_id.in_([sale.id for sale, _user_store_id in sales]))
        )).all()
        cost_layers = await load_cost_layers(db, {batch.id for _detail, batch, _sale in cost_rows})
        adjustments = await _sale_provision_adjustments(db, ytd_end - timedelta(days=1))
        for detail, batch, sale in cost_rows:
            line_id = sale_line_by_id.get(sale.id)
            if line_id not in line_data:
                continue
            if getattr(batch, "voided_at", None) is not None:
                note = f"销售引用已作废批次{batch.batch_no}，相关成本及毛利待核对"
                for period, (start, end) in periods.items():
                    if start <= sale.sold_at.date() < end:
                        line_data[line_id].setdefault("_unknown_cost_periods", set()).add(period)
                if note not in line_data[line_id]["note"]:
                    line_data[line_id]["note"] = f"{line_data[line_id]['note']}；{note}".strip("；")
                continue
            # 赠品只免商品成本；库存准备转销及其未知状态仍按原规则处理。
            batch_cost = (Decimal(0) if sale.id in income_only_ids else
                (detail.unit_cost + unit_adjustment(cost_layers.get(batch.id, []))) * Decimal(detail.quantity))
            for period in STORE_PROFIT_LOSS_PERIODS:
                start, end = periods[period]
                if start <= sale.sold_at.date() < end:
                    line_data[line_id][period]["cost"] += batch_cost
                    adjustment, note = adjustments.get(detail.id, (None, "销售转销明细缺失，相关期间成本和毛利待核对"))
                    if adjustment is None:
                        line_data[line_id].setdefault("_unknown_cost_periods", set()).add(period)
                        if note not in line_data[line_id]["note"]:
                            line_data[line_id]["note"] = f"{line_data[line_id]['note']}；{note}".strip("；")
                    else:
                        line_data[line_id][period]["cost"] -= adjustment

    # 手工归属的销售转销按批次店铺均分，未销售的归属店铺也有该抵减。
    # 批次具有可靠本地商品ID，按同商品归集各授权店铺份额，不改变店铺承担额。
    if store_ids:
        assigned_rows, _assigned_sales, assigned_replay = await _load_inventory_provision_data(db, ytd_end - timedelta(days=1))
        for batch, *_ in assigned_rows:
            if not (batch.impairment_stores or batch.allocation_rules):
                continue
            owners = {s["id"] for r in ([rule_at(batch, date.min)] + batch.allocation_rules) for s in r.stores}
            shares = []
            for owner in owners:
                if owner not in store_ids:
                    continue
                shares.append({period: allocated_provision_period(assigned_replay, batch, owner, start, end,
                                                                  writeoff=True, explicit_only=True)
                    for period, (start, end) in periods.items()})
            amounts = {period: _sum_known(share[period] for share in shares) for period in periods}
            if not shares or all(amount == 0 for amount in amounts.values()):
                continue
            item = product_item(batch.product_id)
            if labels["writeoff_note"] not in item["note"]:
                item["note"] = f"{item['note']}；{labels['writeoff_note']}".strip("；")
            for period in periods:
                amount = amounts[period]
                if amount is None:
                    item.setdefault("_unknown_cost_periods", set()).add(period)
                    if labels["writeoff_pending"] not in item["note"]:
                        item["note"] = f"{item['note']}；{labels['writeoff_pending']}".strip("；")
                else:
                    item[period]["cost"] -= amount

    events = await unlinked_settlement_events(db, store_ids, read_start, ytd_end) if store_ids else []
    monthly_rates.update(await monthly_store_report_rates(db, {store_rate_key(event.store_id, event.currency, event.occurred_at.date()) for event in events}))
    for event in events:
        rate = monthly_rates[store_rate_key(event.store_id, event.currency, event.occurred_at.date())]
        event_revenue = convert_report_amount(event.original_revenue, rate)
        event_expense = convert_report_amount(event.original_expense, rate)
        line_id = event.product_id if event.product_id is not None else "unallocated_settlement"
        item = product_item(event.product_id)
        month = event.occurred_at.date().replace(day=1)
        monthly_revenues[event.store_id][month][line_id] += event_revenue if event_revenue is not None else Decimal(0)
        if event_revenue is None or event_expense is None:
            unknown_store_months.add((event.store_id, month))
        for period, (start, end) in periods.items():
            if not start <= event.occurred_at.date() < end:
                continue
            if event_revenue is None or event_expense is None:
                unknown_store_periods[event.store_id].add(period)
                item.setdefault("_unknown_revenue_periods", set()).add(period)
                item.setdefault("_unknown_cost_periods", set()).add(period)
                item["note"] += "；结算汇率缺失，相关收入、费用及毛利待核对。"
            else:
                item[period]["revenue"] += event_revenue
                item[period]["cost"] += event_expense
                if event.store_id is not None:
                    revenue_by_store_line[event.store_id][line_id][period] += event_revenue

    manual_by_store = {
        store_id: await manual_period_values(db, store_id, report_month, STORE_PROFIT_LOSS_MANUAL_KEYS, force_monthly=True)
        for store_id in sorted(store_ids)
    }
    _allocate_monthly_fulfillment_cost(
        line_data, monthly_revenues, fulfillment, monthly_rates, periods, unknown_store_months,
    )
    _allocate_store_profit_loss_to_product_lines(
        line_data,
        revenue_by_store_line,
        manual_by_store,
        unknown_store_periods,
    )

    product_ids = {key for key in line_data if isinstance(key, int)}
    products = {product.id: product for product in (await db.execute(
        select(Product.id, Product.sku, Product.name).where(Product.id.in_(product_ids))
    )).all()} if product_ids else {}
    for product_id in product_ids:
        item = line_data[product_id]
        product = products.get(product_id)
        if product is not None:
            item.update(sku=product.sku, product_name=product.name, name=f"{product.sku} · {product.name}")
        else:
            item["name"] = str(product_id)
            item["note"] = f"{item['note']}；{labels['missing_product']}".strip("；")
    rows = []
    for item in sorted(line_data.values(), key=lambda value: (value.get("product_id") is None, value.get("sku") or value["name"])):
        for period in item.get("_unknown_revenue_periods", set()):
            item[period]["revenue"] = None
        for period in item.get("_unknown_cost_periods", set()):
            item[period]["cost"] = None
        rows.append({
            "name": item["name"],
            **{key: item.get(key, 0 if key == "current_quantity" else None)
               for key in ("product_id", "sku", "product_name", "row_type", "current_quantity")},
            "sku_count": len(item["sku_ids"]),
            "sku_ids": item["sku_ids"],
            "current": item["current"],
            "previous": item["previous"],
            "ytd": item["ytd"],
            "note": item["note"],
        })
    return rows


def _build_product_line_profit_sheet(
    workbook: Workbook,
    rows: list[dict],
    report_month: date,
) -> None:
    sheet = workbook.create_sheet(PRODUCT_LINE_PROFIT_SHEET)
    labels = PRODUCT_PROFIT_TEXT["zh-CN"]
    headers = [labels["product"], labels["quantity"], "本月营业收入", "本月营业成本", "本月毛利", "本月毛利率", "上月毛利率", "环比变化", "本年累计收入", "本年累计毛利", "累计毛利率", "备注"]
    sheet.append(headers)
    totals = {
        period: {"revenue": _sum_known(row[period]["revenue"] for row in rows), "cost": _sum_known(row[period]["cost"] for row in rows)}
        for period in ("current", "previous", "ytd")
    }
    for row in rows:
        current_gross = _subtract_known(row["current"]["revenue"], row["current"]["cost"])
        previous_gross = _subtract_known(row["previous"]["revenue"], row["previous"]["cost"])
        ytd_gross = _subtract_known(row["ytd"]["revenue"], row["ytd"]["cost"])
        current_margin = _margin_known(current_gross, row["current"]["revenue"])
        previous_margin = _margin_known(previous_gross, row["previous"]["revenue"])
        ytd_margin = _margin_known(ytd_gross, row["ytd"]["revenue"])
        sheet.append([
            row["name"], row.get("current_quantity", 0), _excel_number(row["current"]["revenue"]), _excel_number(row["current"]["cost"]),
            _excel_number(current_gross), _excel_number(current_margin), _excel_number(previous_margin),
            _excel_number(current_margin - previous_margin if current_margin is not None and previous_margin is not None else None),
            _excel_number(row["ytd"]["revenue"]), _excel_number(ytd_gross), _excel_number(ytd_margin), row["note"],
        ])
    total_current_gross = _subtract_known(totals["current"]["revenue"], totals["current"]["cost"])
    total_previous_gross = _subtract_known(totals["previous"]["revenue"], totals["previous"]["cost"])
    total_ytd_gross = _subtract_known(totals["ytd"]["revenue"], totals["ytd"]["cost"])
    total_current_margin = _margin_known(total_current_gross, totals["current"]["revenue"])
    total_previous_margin = _margin_known(total_previous_gross, totals["previous"]["revenue"])
    total_ytd_margin = _margin_known(total_ytd_gross, totals["ytd"]["revenue"])
    sheet.append([
        "合计", sum(row.get("current_quantity", 0) for row in rows),
        _excel_number(totals["current"]["revenue"]), _excel_number(totals["current"]["cost"]), _excel_number(total_current_gross),
        _excel_number(total_current_margin), _excel_number(total_previous_margin),
        _excel_number(total_current_margin - total_previous_margin if total_current_margin is not None and total_previous_margin is not None else None),
        _excel_number(totals["ytd"]["revenue"]), _excel_number(total_ytd_gross), _excel_number(total_ytd_margin), "",
    ])
    _style_financial_sheet(sheet, headers)
    for row_number in range(2, sheet.max_row + 1):
        for column in (1, 12):
            sheet.cell(row_number, column).data_type = "s"
        for column in (3, 4, 5, 9, 10):
            sheet.cell(row_number, column).number_format = '¥#,##0.00'
        for column in (6, 7, 8, 11):
            sheet.cell(row_number, column).number_format = "0.00%"
        if row_number == sheet.max_row:
            for cell in sheet[row_number]:
                cell.font = Font(name="等线", size=10, bold=True)
                cell.fill = PatternFill("solid", fgColor="EEF3F8")
    total_row = sheet.max_row
    sheet.append(["核算期间", f"{report_month.year}年{report_month.month}月"])
    widths = {"A": 24, "B": 12, "C": 16, "D": 16, "E": 16, "F": 14, "G": 14, "H": 14, "I": 16, "J": 16, "K": 14, "L": 48}
    for column, width in widths.items():
        sheet.column_dimensions[column].width = width
    sheet.auto_filter.ref = f"A1:L{total_row}"
    sheet.print_title_rows = "1:1"
    sheet.print_area = f"A1:L{sheet.max_row}"
    sheet.page_setup.orientation = "landscape"
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0
    sheet.sheet_properties.pageSetUpPr.fitToPage = True


async def _load_inventory_provision_data(db: AsyncSession, report_date: date):
    return await load_inventory_provision_data(db, report_date)


async def _sale_provision_adjustments(db, as_of: date) -> dict:
    batch_rows, _sale_rows, replay = await _load_inventory_provision_data(db, as_of)
    batches = {row[0].id: row[0] for row in batch_rows}
    result = {}
    for item in replay.writeoffs:
        batch = batches[item.sale.batch_id]
        rule = rule_at(batch, item.sale.sold_at.date())
        cost = batch.unit_cost
        owner = rule.stores[0]["id"] if rule.stores else None
        if rule.is_explicit and not rule.stores and item.units != 0:
            result[item.sale.detail_id] = (None, "跌价归属待分配，销售转销待核对")
            continue
        if rule.is_explicit:
            # 显式归属的转销在产品线入口按归属店铺另行归集，不能全额抵到销售店铺。
            result[item.sale.detail_id] = (None, "历史流水异常，销售转销待核对") if item.units is None else (Decimal(0), "")
            continue
        ambiguous = item.units != 0 and (owner is None or item.sale.store_id is None or owner != item.sale.store_id)
        value = None if ambiguous else _cost_units(cost, item.units)
        note = "历史流水或跨店/缺失店铺归属影响销售转销，相关期间成本和毛利待核对" if value is None else ""
        result[item.sale.detail_id] = (value, note)
    return result


async def _load_store_provision_context(db, periods):
    as_of = max(end for _start, end in periods.values()) - timedelta(days=1)
    # 从各期回放排除作废批次。引用它们的实际出库由损益成本入口单独复核。
    batch_rows, _sale_rows, replay = await _load_inventory_provision_data(db, as_of)
    cache = getattr(db, "info", None)
    cache_key = ("holding_inventory_provisions", "unassigned", tuple(periods.items()))
    if isinstance(cache, dict) and cache_key in cache:
        return batch_rows, replay, cache[cache_key]

    batches = [(batch, sku) for batch, sku, *_ in batch_rows
               if any(not rule.stores for rule in (batch.allocation_rules or [rule_at(batch, date.min)]))]
    pending = {}
    for period, (start, end) in periods.items():
        details = []
        for batch, sku in batches:
            accrued, written_off = unassigned_provision_amounts(replay, batch, start, end)
            if (accrued, written_off) != (0, 0):
                details.append({"batch_no": batch.batch_no, "sku": sku,
                                "inventory_impairment": accrued, "inventory_writeoff": written_off})
        if details:
            pending[period] = _pending_provision_totals(details)
    if isinstance(cache, dict):
        cache[cache_key] = pending
    return batch_rows, replay, pending


async def _store_provision_financial_values(db, store_id: int, periods: dict) -> dict:
    batch_rows, replay, pending = await _load_store_provision_context(db, periods)
    batch_info = {row[0].id: (row[0].unit_cost, row[6]) for row in batch_rows}
    assignment_map = {row[0].id: bool(row[0].impairment_stores or row[0].allocation_rules) for row in batch_rows}
    result = {"inventory_impairment": {}, "inventory_writeoff": {}, "_pending_impairment": pending, "_warnings": []}
    for period, (start, end) in periods.items():
        accrued_parts = [_cost_units(batch_info[item.batch_id][0], item.units)
                            for item in replay.accruals
                            if not assignment_map[item.batch_id]
                            and batch_info[item.batch_id][1] == store_id and start <= item.day < end]
        for batch, *_ in batch_rows:
            if batch.impairment_stores or batch.allocation_rules:
                accrued_parts.append(allocated_provision_period(replay, batch, store_id, start, end))
        accrued = _sum_known(accrued_parts)
        transfers = []
        ambiguous = False
        for item in replay.writeoffs:
            sale = item.sale
            if not start <= sale.sold_at.date() < end:
                continue
            cost, owner = batch_info[sale.batch_id]
            # 无归属的转销统一进入待分配，已知归属但与销售店铺冲突时继续核对。
            if assignment_map[sale.batch_id] or owner is None:
                continue
            if store_id not in (owner, sale.store_id):
                continue
            if owner != sale.store_id and item.units != 0:
                ambiguous = True
            elif owner == store_id and sale.store_id == store_id:
                transfers.append(_cost_units(cost, item.units))
        transfers.extend(allocated_provision_period(
            replay, batch, store_id, start, end, writeoff=True, separate_unassigned=True,
        ) for batch, *_ in batch_rows if batch.impairment_stores or batch.allocation_rules)
        transferred = _sum_known(transfers)
        if ambiguous:
            transferred = None
        result["inventory_impairment"][period] = accrued
        result["inventory_writeoff"][period] = transferred
        if accrued is None:
            label = PROFIT_LOSS_PERIOD_LABELS[period]
            result["_warnings"].append(f"{label}的存货跌价计提及受影响利润待核对，未以0代替。")
    return result


async def _load_inventory_impairment_report_rows(
    db: AsyncSession, report_date: date, store_id: int | None = None,
) -> list[dict]:
    """持有期间增提及转销；金额未知传播null，原始入库和销售成本保留。"""
    batch_rows, sales, replay = await _load_inventory_provision_data(db, report_date)
    previous_end = _previous_month_end(report_date)
    month_start, end = report_date.replace(day=1), report_date + timedelta(days=1)
    sold, costs = defaultdict(int), defaultdict(lambda: Decimal("0"))
    opening_units = defaultdict(int)
    mismatched_cost = set()
    batch_costs = {row[0].id: row[0].unit_cost for row in batch_rows}
    for sale in sales:
        metadata = getattr(sale, "business_metadata", None)
        if isinstance(metadata, dict) and metadata.get("kind") == "opening_deduction":
            opening_units[sale.batch_id] += int(sale.report_quantity)
            continue
        sold[sale.batch_id] += int(sale.report_quantity)
        costs[sale.batch_id] += int(sale.report_quantity) * sale.saved_unit_cost
        if sale.saved_unit_cost != batch_costs[sale.batch_id]:
            mismatched_cost.add(sale.batch_id)
    result = []
    for batch, sku, name, store, kind, safe, owner in batch_rows:
        # A future-dated batch is selected above only when it already has a sale
        # by the cutoff. Keep that anomaly visible instead of dropping its sale.
        configured = bool(batch.impairment_stores or batch.allocation_rules)
        stores = rule_at(batch, report_date).stores
        previous_stores = rule_at(batch, previous_end).stores
        if store_id is not None:
            if configured:
                visible = any(store_id in {s["id"] for s in rule.stores}
                              for _a, _b, rule in rule_segments(batch, previous_end, end))
                if not visible:
                    continue
            elif owner != store_id:
                continue
        current = replay.balances[report_date][batch.id]
        previous = replay.balances[previous_end][batch.id]
        if batch.arrived_at.date() > report_date:
            note = "截至报告日尚未入库但已有销售，日期待核对"
        else:
            note = "本月新增批次，上月账面价值为0" if batch.arrived_at.date() > previous_end else ""
        note = "；".join(filter(None, [note, replay.notes.get(batch.id, "")]))
        if opening_units[batch.id]:
            note += f"；原入库数量减期初扣减{opening_units[batch.id]}件再减实际销售数量等于当前数量"
        if batch.id in mismatched_cost:
            note += "；销售成本与当前批次单价不同，保留保存成本，准备按批次成本计算"
        if configured:
            store = " / ".join(item["name"] for item in stores)
            if len(stores) > 1:
                store += _SHARED_IMPAIRMENT_STORE_SUFFIX
            if store_id is not None:
                names = {s["id"]: s["name"] for r in ([rule_at(batch, date.min)] + batch.allocation_rules)
                         for s in r.stores}
                store = names[store_id]
            note += "；按生效日归集归属，准备转移不重复计入费用，旧月度版本保留"
        if configured and not stores:
            owner = None
            note += "；跌价归属待分配，店铺分摊待核对"
        row = {
            "product_id": batch.product_id, "store_name": store or "未关联店铺", "store_id": owner,
            "sku": sku, "product_name": name, "product_type": kind, "safe_stock_quantity": safe,
            "impairment_product_type": replay.product_types.get(batch.product_id),
            "arrived_at": batch.arrived_at.date(), "unit_cost": batch.unit_cost, "batch_no": batch.batch_no,
            "batch_id": batch.id,
            "base_unit_cost": getattr(batch, "base_unit_cost", batch.unit_cost),
            "cost_adjustment_per_unit": getattr(batch, "cost_adjustment_per_unit", Decimal(0)),
            "cost_status": getattr(batch, "cost_status", "unverified"),
            "original_quantity": batch.quantity, "original_inventory_amount": batch.quantity * batch.unit_cost,
            "sold_quantity": sold[batch.id], "sold_cost_amount": costs[batch.id],
            "quantity": current.quantity, "previous_month_quantity": previous.quantity,
            "previous_book_value": _subtract_known(previous.quantity * batch.unit_cost,
                                                     _cost_units(batch.unit_cost, previous.impairment_units)),
            "comparison_note": note.strip("；"), "provision_quantity": current.provision_quantity,
            "impairment_rate": current.rate, "impairment_amount": _cost_units(batch.unit_cost, current.impairment_units),
            "monthly_impairment_amount": _cost_units(batch.unit_cost, current.period_impairment_units),
            "opening_impairment_amount": _cost_units(batch.unit_cost, previous.impairment_units),
            "monthly_total_impairment_amount": _cost_units(batch.unit_cost, replay.accrued_units(batch.id, month_start, end)),
            "monthly_writeoff_amount": _cost_units(batch.unit_cost, replay.written_off_units(batch.id, month_start, end)),
            "impairment_store_ids": [s["id"] for s in stores] if configured else [],
            "inventory_amount": current.quantity * batch.unit_cost,
            "impairment_allocation_applied": bool(configured and store_id is not None),
        }
        if configured and store_id is not None:
            row["store_id"] = store_id
            for field in ("original_quantity", "sold_quantity", "quantity", "previous_month_quantity", "provision_quantity"):
                if row[field] is not None:
                    selected = previous_stores if field == "previous_month_quantity" else stores
                    row[field] = Decimal(row[field]) / len(selected) if store_id in {s["id"] for s in selected} else Decimal(0)
            for field in ("original_inventory_amount", "sold_cost_amount", "inventory_amount", "previous_book_value",
                          "impairment_amount", "monthly_impairment_amount", "opening_impairment_amount",
                          "monthly_total_impairment_amount", "monthly_writeoff_amount"):
                row[field] = allocated_batch_amount(row[field], batch, store_id, stores=stores)
            row["impairment_amount"] = allocated_provision_balance(replay, batch, store_id, report_date, current.impairment_units)
            row["opening_impairment_amount"] = allocated_provision_balance(replay, batch, store_id, previous_end, previous.impairment_units)
            row["previous_book_value"] = _subtract_known(allocated_batch_amount(previous.quantity * batch.unit_cost, batch, store_id,
                                                                                 stores=previous_stores), row["opening_impairment_amount"])
            row["monthly_total_impairment_amount"] = allocated_provision_period(replay, batch, store_id, month_start, end)
            row["monthly_writeoff_amount"] = allocated_provision_period(replay, batch, store_id, month_start, end, writeoff=True)
            row["comparison_note"] += "；数量为归属折算，非店铺实际销售量；最小金额单位按店铺ID固定分配"
        incoming, outgoing = allocated_provision_transfers(replay, batch, store_id, month_start, end)
        row["monthly_transfer_in_amount"], row["monthly_transfer_out_amount"] = incoming, outgoing
        if incoming is None or outgoing is None:
            row["comparison_note"] += "；归属变更时准备余额或店铺缺失，准备转移待核对"
        if configured and store_id is not None:
            count_transfer = allocated_count_provision_period(replay, batch, store_id, month_start, end)
        else:
            count_transfer = _cost_units(batch.unit_cost, replay.adjustment_units(batch.id, month_start, end))
        if count_transfer is None:
            row["monthly_count_provision_transfer"] = None
            row["comparison_note"] += "；本月盘点调整转出准备待核对"
        elif count_transfer:
            row["monthly_count_provision_transfer"] = count_transfer
            row["comparison_note"] += f"；本月盘点调整净转出准备 {count_transfer:.2f} 元"
        result.append(row)
    return result


@router.get("/inventory-impairment")
async def inventory_impairment_report(
    report_date: date = Query(..., description="报告截止日"),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(RequireAnyRole),
):
    if report_date > date.today():
        raise HTTPException(status_code=400, detail="报告截止日不能晚于当天")
    rows = await _load_inventory_impairment_report_rows(db, report_date)
    result = []
    for item in rows:
        inventory_amount = item.get("inventory_amount", item["unit_cost"] * item["quantity"])
        book_value = _subtract_known(inventory_amount, item["impairment_amount"])
        previous_book_value = item["previous_book_value"]
        rate = item["impairment_rate"]
        status = _inventory_status(item)
        result.append({
            "store_name": item["store_name"],
            "sku": item["sku"],
            "product_name": item["product_name"],
            "batch_no": item["batch_no"],
            "arrived_at": item["arrived_at"],
            "age_days": max(0, (report_date - item["arrived_at"]).days),
            "unit_cost": item["unit_cost"],
            "original_quantity": item["original_quantity"],
            "original_inventory_amount": item["original_inventory_amount"],
            "sold_quantity": item["sold_quantity"],
            "sold_cost_amount": item["sold_cost_amount"],
            "quantity": item["quantity"],
            "provision_quantity": item["provision_quantity"],
            "inventory_amount": inventory_amount,
            "impairment_rate": rate,
            "impairment_amount": item["impairment_amount"],
            "monthly_impairment_amount": item["monthly_impairment_amount"],
            "book_value": book_value,
            "opening_impairment_amount": item["opening_impairment_amount"],
            "monthly_total_impairment_amount": item["monthly_total_impairment_amount"],
            "monthly_writeoff_amount": item["monthly_writeoff_amount"],
            "monthly_transfer_in_amount": item["monthly_transfer_in_amount"],
            "monthly_transfer_out_amount": item["monthly_transfer_out_amount"],
            "monthly_count_provision_transfer": item.get("monthly_count_provision_transfer", Decimal(0)),
            "book_value_difference": (
                _subtract_known(book_value, previous_book_value)
            ),
            "comparison_note": item["comparison_note"],
            "status": status,
        })
    return result


def _format_sku_summary_store_groups(items: list[dict]) -> str:
    names_by_group = defaultdict(dict)
    for item in items:
        store_name = item["store_name"]
        store_id = item.get("store_id")
        selected_ids = (store_id,) if store_id is not None else ()
        allocation_ids = tuple(sorted(set(item.get("impairment_store_ids") or ())))
        group_ids = allocation_ids or selected_ids
        store_scoped = item.get("impairment_allocation_applied")
        if store_scoped and store_id not in allocation_ids:
            # 单店报表也包含期内曾归属本店的批次，只使用本店显示名。
            group = "historical"
            group_ids = selected_ids
        elif len(allocation_ids) > 1:
            group = "shared"
            if not store_scoped:
                store_name = store_name.removesuffix(_SHARED_IMPAIRMENT_STORE_SUFFIX)
        elif group_ids:
            group = "single"
        else:
            group = "unassigned"
        names_by_group[group].setdefault(group_ids, store_name)

    scoped_view = any(item.get("impairment_allocation_applied") for item in items)
    needs_scope_label = scoped_view and ("shared" in names_by_group or "historical" in names_by_group)
    if sum(len(ownerships) for ownerships in names_by_group.values()) == 1 and not needs_scope_label:
        return items[0]["store_name"]

    lines = []
    for group, prefix in _SKU_SUMMARY_STORE_PREFIXES.items():
        names = names_by_group.get(group, {})
        counts = Counter(names.values())
        ordered_names = sorted(names.items(), key=lambda entry: (entry[1], entry[0]))
        for number, (ids, name) in enumerate(ordered_names, 1):
            if counts[name] > 1:
                if scoped_view:
                    name += _SKU_SUMMARY_SCOPED_GROUP_SUFFIX.format(number=number)
                else:
                    name += _SKU_SUMMARY_STORE_ID_SUFFIX.format(store_ids="、".join(map(str, ids)))
            lines.append(f"{prefix}{name}")
    return "\n".join(lines)


def _summarize_inventory_impairment_rows(
    rows: list[dict], *, separate_store_groups: bool = False,
) -> list[dict]:
    grouped = defaultdict(list)
    for item in rows:
        grouped[item["product_id"]].append(item)
    quantities = ("original_quantity", "sold_quantity", "quantity", "provision_quantity")
    amounts = ("original_inventory_amount", "sold_cost_amount", "inventory_amount", "impairment_amount",
               "monthly_impairment_amount", "book_value", "opening_impairment_amount",
               "monthly_total_impairment_amount", "monthly_writeoff_amount",
               "monthly_transfer_in_amount", "monthly_transfer_out_amount")
    result = []
    for items in grouped.values():
        calculated = [{**item, "monthly_transfer_in_amount": item.get("monthly_transfer_in_amount", Decimal(0)),
                       "monthly_transfer_out_amount": item.get("monthly_transfer_out_amount", Decimal(0)),
                       "inventory_amount": item.get("inventory_amount", item["unit_cost"] * item["quantity"]),
                       "book_value": _subtract_known(item.get("inventory_amount", item["unit_cost"] * item["quantity"]), item["impairment_amount"])}
                      for item in items]
        store_name = (_format_sku_summary_store_groups(items) if separate_store_groups
                      else " / ".join(sorted({item["store_name"] for item in items})))
        summary = {"store_name": store_name,
                   "sku": items[0]["sku"], "product_name": items[0]["product_name"], "batch_count": len(items),
                   "impairment_allocation_applied": any(item.get("impairment_allocation_applied") for item in items)}
        for key in quantities:
            values = [item[key] for item in items]
            summary[key] = None if None in values else sum(values)
        for key in amounts:
            summary[key] = _sum_known(item[key] for item in calculated)
        summary["monthly_count_provision_transfer"] = _sum_known(
            item.get("monthly_count_provision_transfer", Decimal(0)) for item in calculated)
        summary["book_value_difference"] = _sum_known(
            _subtract_known(item["book_value"], item["previous_book_value"]) for item in calculated)
        missing = sum(item["previous_book_value"] is None for item in items)
        notes = sorted({item.get("comparison_note", "") for item in items if item.get("comparison_note")})
        if missing:
            notes.append(f"{missing}个批次缺少比较基准，无法比较")
        summary["comparison_note"] = "；".join(notes)
        result.append(summary)
    return sorted(result, key=lambda item: item["sku"])


@router.get("/inventory-impairment/summary")
async def inventory_impairment_summary(
    report_date: date = Query(..., description="报告截止日"),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(RequireAnyRole),
):
    """按SKU汇总截止日前全部批次，包含已售完旧批次。"""
    if report_date > date.today():
        raise HTTPException(status_code=400, detail="报告截止日不能晚于当天")
    rows = await _load_inventory_impairment_report_rows(
        db, report_date
    )
    return _summarize_inventory_impairment_rows(rows)


@router.get("/product-line-profit")
async def product_line_profit_report(
    report_month: date = Query(..., description="核算月份第一天"),
    report_date: date | None = Query(default=None, description="兼容保留的报告截止日；核算期间按report_month"),
    store_id: int | None = Query(default=None, ge=1),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(RequireAnyRole),
):
    if report_month.day != 1:
        raise HTTPException(status_code=400, detail="核算月份必须传入该月第一天")
    report_date = report_date or _previous_month_end(_next_month_start(report_month))
    if user.role == "admin" and store_id is None:
        store_ids = set((await db.execute(
            select(Store.id).where(Store.is_active.is_(True))
        )).scalars().all())
    else:
        store = await _resolve_report_store(db, user, store_id)
        store_ids = {store.id}
    rows = await _product_line_profit_data(db, store_ids, report_month, report_date)
    result = []
    for item in rows:
        current_gross = _subtract_known(item["current"]["revenue"], item["current"]["cost"])
        previous_gross = _subtract_known(item["previous"]["revenue"], item["previous"]["cost"])
        ytd_gross = _subtract_known(item["ytd"]["revenue"], item["ytd"]["cost"])
        current_margin = (
            _margin_known(current_gross, item["current"]["revenue"])
        )
        previous_margin = (
            _margin_known(previous_gross, item["previous"]["revenue"])
        )
        result.append({
            "name": item["name"],
            "sku_count": item["sku_count"],
            "group_by": "product",
            **{key: item[key] for key in ("product_id", "sku", "product_name", "row_type", "current_quantity")},
            "current_revenue": item["current"]["revenue"],
            "current_cost": item["current"]["cost"],
            "current_gross": current_gross,
            "current_margin": current_margin,
            "previous_margin": previous_margin,
            "margin_change": (
                current_margin - previous_margin
                if current_margin is not None and previous_margin is not None else None
            ),
            "ytd_revenue": item["ytd"]["revenue"],
            "ytd_gross": ytd_gross,
            "ytd_margin": (
                _margin_known(ytd_gross, item["ytd"]["revenue"])
            ),
            "note": item["note"],
        })
    return result


def _render_inventory_impairment_export(report_rows, report_date, view):
    if view == "sku":
        workbook, formula_cache = Workbook(), {}
        _build_inventory_impairment_summary_sheet(
            workbook, _summarize_inventory_impairment_rows(report_rows, separate_store_groups=True), report_date,
            use_active_sheet=True,
        )
    else:
        workbook, formula_cache = _build_inventory_impairment_workbook(report_rows, report_date)
    return _workbook_bytes_with_formula_cache(workbook, formula_cache)


@router.get("/inventory-impairment/export")
async def export_inventory_impairment_report(
    report_date: date = Query(..., description="报告截止日"),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(RequireAnyRole),
    view: Literal["batch", "sku"] = Query(default="batch", description="批次明细或SKU汇总"),
):
    """按指定截止日导出批次明细或SKU汇总，默认保持批次导出。"""
    if report_date > date.today():
        raise HTTPException(status_code=400, detail="报告截止日不能晚于当天")
    report_rows = await _load_inventory_impairment_report_rows(db, report_date)
    output = await run_in_threadpool(_render_inventory_impairment_export, report_rows, report_date, view)
    suffix = "_sku" if view == "sku" else ""
    filename = f"inventory_impairment{suffix}_{report_date.strftime('%Y%m%d')}.xlsx"
    return StreamingResponse(
        output,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _render_financial_attachments_export(
    report_date, report_month, selected_store, selected_values, selected_remarks,
    inventory_rows, product_line_rows, store_reports,
):
    """用已取齐的报表值在工作线程中生成文件。"""
    workbook, formula_cache = _build_inventory_impairment_workbook(inventory_rows, report_date)
    _build_store_profit_loss_sheet(workbook, selected_store, report_month, selected_values, selected_remarks)
    if store_reports is not None:
        _build_store_profit_loss_summary_sheet(
            workbook, store_reports, report_month, selected_values["_pending_impairment"].get("current"),
        )
    _build_product_line_profit_sheet(workbook, product_line_rows, report_month)
    _build_inventory_impairment_summary_sheet(
        workbook, _summarize_inventory_impairment_rows(inventory_rows, separate_store_groups=True), report_date,
    )
    return _workbook_bytes_with_formula_cache(workbook, formula_cache)


@router.get("/financial-attachments/export")
async def export_financial_attachments(
    report_date: date = Query(..., description="存货报表截止日"),
    report_month: date | None = Query(default=None, description="损益报表月份第一天"),
    store_id: int | None = Query(default=None, ge=1),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(RequireAnyRole),
):
    """导出财务附件及存货SKU汇总，跨店损益汇总仅管理员可见。"""
    if report_date > date.today():
        raise HTTPException(status_code=400, detail="报告截止日不能晚于当天")
    report_month = report_month or report_date.replace(day=1)
    if report_month.day != 1:
        raise HTTPException(status_code=400, detail="核算月份必须传入该月第一天")

    selected_store = await _resolve_report_store(db, user, store_id)
    active_store_count, oa_values = await _prepare_profit_loss_oa_values(db, report_month, True)
    report = await db.scalar(
        select(StoreProfitLossReport).where(
            StoreProfitLossReport.store_id == selected_store.id,
            StoreProfitLossReport.report_month == report_month,
        )
    )
    selected_auto_values = await _store_profit_loss_auto_values(
        db, selected_store.id, report_month, selected_store.name,
        oa_values=oa_values, active_store_count=active_store_count,
    )
    selected_values = _build_store_profit_loss_values(
        selected_auto_values, await manual_period_values(
            db, selected_store.id, report_month, STORE_PROFIT_LOSS_MANUAL_KEYS,
            selected_auto_values.get("_monthly_defaults"), force_monthly=True,
        )
    )
    selected_remarks = report.remarks if report else {}

    inventory_store_id = None if user.role == "admin" else selected_store.id
    inventory_rows = await _load_inventory_impairment_report_rows(
        db, report_date, inventory_store_id
    )
    store_reports = None
    if user.role == "admin":
        active_reports = await _load_active_store_profit_loss_values(
            db, report_month, active_store_count, oa_values, cached_values={selected_store.id: selected_values},
        )
        store_reports = [(SimpleNamespace(id=store.id, name=store.name), values) for store, values in active_reports]
        product_line_store_ids = {store.id for store, _values in store_reports}
    else:
        product_line_store_ids = {selected_store.id}

    product_line_rows = await _product_line_profit_data(
        db, product_line_store_ids, report_month, report_date
    )
    selected_snapshot = SimpleNamespace(id=selected_store.id, name=selected_store.name, platform=selected_store.platform)
    output = await run_in_threadpool(
        _render_financial_attachments_export, report_date, report_month, selected_snapshot,
        selected_values, selected_remarks, inventory_rows, product_line_rows, store_reports,
    )
    filename = f"financial_attachments_{report_date.strftime('%Y%m%d')}.xlsx"
    return StreamingResponse(
        iter(lambda: output.read(64 * 1024), b""),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"',
                 "Content-Length": str(output.getbuffer().nbytes)},
    )


@router.get("/monthly", response_model=list[MonthlyReportItem])
async def monthly_report(
    start_date: date = Query(..., description="开始日期"),
    end_date: date = Query(..., description="结束日期"),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(RequireAnyRole),
):
    """月度报表 - 所有角色可查看，operator只看自己的数据"""
    month_expr = func.DATE_FORMAT(Sale.sold_at, "%Y-%m").label("month")
    start_at = datetime.combine(start_date, time.min)
    end_at = datetime.combine(end_date + timedelta(days=1), time.min)
    stmt = (
        select(
            month_expr,
            Sale.product_id,
            func.sum(Sale.quantity).label("sold_quantity"),
        )
        .where(
            inventory_sales_condition(),
            Sale.sold_at >= start_at,
            Sale.sold_at < end_at,
        )
        .group_by(month_expr, Sale.product_id)
        .order_by(month_expr, Sale.product_id)
    )
    if user.role != "admin":
        store = await _resolve_report_store(db, user, None)
        stmt = stmt.where(_store_sale_scope(store.id))

    result = await db.execute(stmt)
    sold_rows = result.all()

    # 库存信息
    inventory_stmt = select(
        InventoryBatch.product_id,
        func.sum(InventoryBatch.remaining_quantity).label("inventory_quantity"),
        func.sum(InventoryBatch.remaining_quantity * InventoryBatch.unit_cost).label("inventory_value"),
    ).where(InventoryBatch.voided_at.is_(None)).group_by(InventoryBatch.product_id)
    inv_result = await db.execute(inventory_stmt)
    inventory_map: dict[int, tuple[int, Decimal]] = {}
    for row in inv_result.all():
        inventory_map[row.product_id] = (
            row.inventory_quantity or 0,
            row.inventory_value or Decimal("0"),
        )

    products_result = await db.execute(select(Product))
    product_map = {p.id: p for p in products_result.scalars().all()}

    reports = []
    for row in sold_rows:
        product = product_map.get(row.product_id)
        if not product:
            continue
        inv_qty, inv_val = inventory_map.get(row.product_id, (0, Decimal("0")))
        reports.append(MonthlyReportItem(
            month=row.month,
            product_id=row.product_id,
            sku=product.sku,
            product_name=product.name,
            sold_quantity=row.sold_quantity or 0,
            inventory_quantity=inv_qty,
            inventory_value=inv_val,
        ))

    return reports
