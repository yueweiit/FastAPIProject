import csv
import hashlib
import io
import json
import logging
import re
import unicodedata
from collections import Counter, defaultdict
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Annotated, Literal
from types import SimpleNamespace

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, selectinload, undefer

from database import get_db, async_session
from services.import_progress import ImportProgress
from models import (
    InventoryBatch,
    PlatformSkuComponent,
    PlatformSkuMapping,
    Product,
    Sale,
    SaleCostDetail,
    SalesImportBatch,
    SettlementEntry,
    SettlementEntryAllocation,
    Store,
    StoreProduct,
    User,
)
from schemas import (
    CostDetailResponse,
    MonthlySalesSummaryResponse,
    SaleCreate,
    ManualSettlementCreate,
    SalePageResponse,
    SaleResponse,
    SaleCostExplanationResponse,
    SalesOrderCostSummary,
    SalesImportError,
    SalesImportBatchResponse,
    SalesImportResultResponse,
    SalesImportRollbackResponse,
    SalesImportResponse,
    PendingConfirmationPageResponse,
    PendingConfirmationResponse,
    PendingReasonCode, PendingRetryRequest, PendingRetryResponse,
    SalesMappingCreate,
)
from services.sales_pending import (pending_conditions, reason_expression, reason_code, saved_components,
                                    retry_pending, REASON_CODES, REASON_LABELS)
from services.fifo import fifo_sell, lock_fifo_batches, InsufficientStockError
from services.inventory_adjustment_ledger import (adjustment_cutoffs, hold_sales_before_adjustment,
    load_reversal_stock_limits, precedes_adjustment, BACKDATED_ADJUSTMENT_MESSAGE, HISTORICAL_STOCK_MESSAGE)
from services.exchange_rates import ExchangeRateError, get_cny_rates
from services.financial_facts import (unlinked_settlement_events, count_unlinked_settlement_events,
                                      valid_rate, settlement_expense, settlement_amounts, COMPENSATION_TYPES,
                                      SETTLEMENT_ONLY_KEY, is_fulfillment_settlement)
from services.cost_layers import sale_cost_context, rounded_cost_components
from services.report_exchange_rates import convert_report_amount
from services.sales_report_currency import SALES_RATE_POLICY, sale_report_contexts, report_financial_events, sale_rate_fields
from services.sales_costs import SALES_IMPAIRMENT_POLICY, attach_sale_impairment
from services.sales_export import MAX_EXPORT_ROWS, MIME as SALES_EXPORT_MIME, build_sales_workbook
from services.sales_reconciliation import export_sources, reconciliation_rows, reconciliation_rates, check_export_limit
from services.sales_product_identity import source_local_specification
from services.product_specification import specification_export_text
from services import sales_mapping, sales_preview
from auth import RequireOperator, RequireAnyRole

from services.business_audit import BusinessAuditRoute
from services.sales_classification import (NON_INVENTORY, INCOME_ONLY_GIFT, inventory_sales_condition,
    is_opening_deduction, non_inventory_skus, is_income_only_order, settlement_store_id, FINANCIAL_CLASSIFICATION_KEY)

router = APIRouter(prefix="/sales", tags=["销售管理"], route_class=BusinessAuditRoute)

ORDER_DETAIL_SHEET = "订单详情"
ORDER_DETAIL_HEADERS = {
    "结算日期",
    "结算单 ID",
    "付款 ID",
    "状态",
    "货币",
    "交易类型",
    "订单ID/调整单ID",
    "数量",
}
ORDER_DETAIL_HEADER_ALIASES = {
    "结算日期": "结算日期",
    "结算单ID": "结算单 ID",
    "付款ID": "付款 ID",
    "状态": "状态",
    "货币": "货币",
    "交易类型": "交易类型",
    "订单ID/调整单ID": "订单ID/调整单ID",
    "SKUID": "SKU ID",
    "数量": "数量",
}
IMPORT_MESSAGES = {"zh-CN": {
    "duplicate_inventory_order": "文件内同一订单/SKU存在多条商品销售，请核对结算调整行",
    "failed": "导入失败，请核对导入历史后重试",
}}
def _clean_header(value) -> str:
    return str(value or "").strip().lstrip("\ufeff")


def _order_detail_header(value) -> str:
    """Normalize the required TikTok headers while preserving other columns."""
    header = _clean_header(value)
    compact = re.sub(r"\s+", "", header)
    return ORDER_DETAIL_HEADER_ALIASES.get(compact, header)


def _text_value(value) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _decimal_value(value, default: Decimal = Decimal("0")) -> Decimal:
    if value is None:
        return default
    text = str(value).strip().replace(",", "")
    if not text or text in {"/", "-", "—"}:
        return default
    if text.startswith("(") and text.endswith(")"):
        text = f"-{text[1:-1]}"
    try:
        return Decimal(text)
    except (InvalidOperation, ValueError):
        raise ValueError(f"金额不是有效数字: {value}")


def _quantity_value(value, allow_negative: bool = False) -> int:
    quantity = _decimal_value(value)
    if (not allow_negative and quantity < 0) or quantity != quantity.to_integral_value():
        raise ValueError(f"数量不是整数: {value}")
    return int(quantity)


def _order_settlement_only_reason(row: dict, net_sales: Decimal, settlement_total: Decimal,
                                  *, non_inventory: bool = False) -> str | None:
    """根据来源金额识别商品退款及其他仅结算调整。"""
    def amount(name):
        value = _decimal_value(row.get(name))
        if not value.is_finite():
            raise ValueError(f"金额不是有效数字: {row.get(name)}")
        return value

    if not net_sales.is_finite() or not settlement_total.is_finite():
        raise ValueError("金额不是有效数字，请核对净商品销售额及结算总金额")
    if non_inventory:
        return NON_INVENTORY
    if net_sales > 0:
        return None
    try:
        refund = amount("商品退款")
    except ValueError:
        # 负净额原本就只入账，缺少可用的退款依据时沿用该处理。
        if net_sales < 0:
            return None
        raise
    if refund < 0:
        return "goods_refund"
    if net_sales < 0:
        return None
    goods_fields = ("商品原价小计", "商家资助的折扣", "商品退款")
    if any(name not in row or _text_value(row[name]) in {"", "/", "-", "—"} for name in goods_fields):
        return None
    if any(amount(name) != 0 for name in goods_fields):
        return None
    if amount("净运费") != 0:
        return "shipping_adjustment"
    if settlement_total != 0 or amount("调整金额") != 0:
        return "amount_adjustment"
    return None


def _datetime_value(value) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime.combine(value, time.min)
    text = str(value).strip()
    if not text or text in {"/", "-", "—"}:
        return None
    for candidate in (text, text.replace("/", "-")):
        try:
            return datetime.fromisoformat(candidate.replace("Z", "+00:00")).replace(tzinfo=None)
        except ValueError:
            pass
        for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
            try:
                return datetime.strptime(candidate, fmt)
            except ValueError:
                pass
    raise ValueError(f"日期不是有效格式: {value}")


def _json_value(value):
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if value is None:
        return None
    return value


def _source_value(row: dict, *names: str):
    for name in names:
        if name in row:
            return row[name]
    return None


PRODUCT_MULTIPLIER_RE = re.compile(r"^(?P<name>.+?)\s*(?:\*|×|[xX])\s*(?P<count>\d+)$")


def _product_expression_parts(value: str) -> list[tuple[str, int]]:
    """Split bundle names such as A*3+B into component names and counts."""
    parts = re.split(r"\s*[+＋]\s*", _text_value(value))
    if not parts or any(not part.strip() for part in parts):
        raise ValueError(f"商品名称组合格式无效: {value}")

    result: list[tuple[str, int]] = []
    for part in parts:
        component = part.strip()
        multiplier = 1
        match = PRODUCT_MULTIPLIER_RE.match(component)
        if match:
            component = match.group("name").strip()
            multiplier = int(match.group("count"))
            if multiplier <= 0:
                raise ValueError(f"商品数量必须大于 0: {part}")
        if not component:
            raise ValueError(f"商品名称组合格式无效: {value}")
        result.append((component, multiplier))
    return result


def _read_import_file(filename: str, content: bytes) -> tuple[str, str | None, list[dict]]:
    suffix = Path(filename or "").suffix.lower()
    if suffix in {".xlsx", ".xlsm"}:
        try:
            # Some TikTok exports keep the worksheet dimension as A1 even when
            # the XML contains all rows. Normal mode reads the actual cells.
            workbook = load_workbook(io.BytesIO(content), read_only=False, data_only=True)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Excel 文件无法读取: {exc}")
        if ORDER_DETAIL_SHEET not in workbook.sheetnames:
            raise HTTPException(status_code=400, detail=f"Excel 中未找到“{ORDER_DETAIL_SHEET}”工作表")
        sheet = workbook[ORDER_DETAIL_SHEET]
        values = sheet.iter_rows(values_only=True)
        try:
            headers = [_order_detail_header(value) for value in next(values)]
        except StopIteration:
            raise HTTPException(status_code=400, detail="订单详情工作表为空")
        missing = sorted(ORDER_DETAIL_HEADERS - set(headers))
        if missing:
            raise HTTPException(status_code=400, detail=f"订单详情缺少必要列: {', '.join(missing)}")
        rows = []
        for row_number, values_row in enumerate(values, start=2):
            values_list = list(values_row)
            if not any(value not in (None, "") for value in values_list):
                continue
            rows.append({
                "_row_number": row_number,
                "_headers": headers,
                **{header: _json_value(values_list[index] if index < len(values_list) else None)
                   for index, header in enumerate(headers) if header},
            })
        workbook.close()
        return "order_detail", ORDER_DETAIL_SHEET, rows

    if suffix != ".csv":
        raise HTTPException(status_code=400, detail="只支持 CSV、XLSX 或 XLSM 文件")
    decoded = None
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            decoded = content.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if decoded is None:
        raise HTTPException(status_code=400, detail="CSV 文件编码无法识别")

    reader = csv.reader(io.StringIO(decoded))
    try:
        first_row = next(reader)
    except StopIteration:
        raise HTTPException(status_code=400, detail="CSV 文件为空")
    first_headers = [_order_detail_header(value) for value in first_row]
    is_order_detail = bool(ORDER_DETAIL_HEADERS & set(first_headers))
    rows = []
    if is_order_detail:
        missing = sorted(ORDER_DETAIL_HEADERS - set(first_headers))
        if missing:
            raise HTTPException(status_code=400, detail=f"订单详情 CSV 缺少必要列: {', '.join(missing)}")
        for row_number, values_row in enumerate(reader, start=2):
            if not any(value.strip() for value in values_row):
                continue
            rows.append({
                "_row_number": row_number,
                "_headers": first_headers,
                **{header: values_row[index].strip() if index < len(values_row) else ""
                   for index, header in enumerate(first_headers) if header},
            })
        return "order_detail", None, rows

    # 保留旧版无表头 CSV：SKU, 日期, 数量。
    legacy_rows = [first_row, *reader]
    for row_number, values_row in enumerate(legacy_rows, start=1):
        values_row = [value.strip() for value in values_row]
        if not any(values_row):
            continue
        if len(values_row) < 3:
            raise HTTPException(status_code=400, detail=f"第 {row_number} 行不是三列 CSV 格式")
        rows.append({
            "_row_number": row_number,
            "_headers": ["SKU", "日期", "数量"],
            "SKU": values_row[0],
            "日期": values_row[1],
            "数量": values_row[2],
        })
    return "legacy_csv", None, rows


def _lookup_key(value) -> str:
    return " ".join(_text_value(value).casefold().split())


def _mapping_is_effective(mapping: StoreProduct, as_of: date | None) -> bool:
    if not mapping.is_active:
        return False
    if as_of is None:
        return True
    if mapping.effective_from > as_of:
        return False
    return mapping.effective_to is None or as_of <= mapping.effective_to


def _resolve_product(
    row: dict,
    products: list[Product],
    store_products: list[StoreProduct],
    as_of: date | None = None,
) -> tuple[Product | None, str | None]:
    products_by_id = {product.id: product for product in products}
    by_sku: dict[str, list[Product]] = {}
    by_name: dict[str, list[Product]] = {}
    for product in products:
        by_sku.setdefault(_lookup_key(product.sku), []).append(product)
        by_name.setdefault(_lookup_key(product.name), []).append(product)

    sku_id = _text_value(_source_value(row, "SKU ID", "SKU"))
    platform_product_id = _text_value(
        _source_value(row, "商品 ID", "平台商品 ID", "平台商品ID")
    )
    product_name_values = [
        ("产品名称", _text_value(row.get("产品名"))),
        ("商品名称", _text_value(row.get("商品名称"))),
        ("SKU 名称", _text_value(row.get("SKU 名称"))),
    ]

    mapping_matches = []
    for value, field_name in (
        (sku_id, "platform_sku_id"),
        (platform_product_id, "platform_product_id"),
    ):
        lookup = _lookup_key(value)
        if not lookup:
            continue
        mapping_matches.extend(
            mapping
            for mapping in store_products
            if _lookup_key(getattr(mapping, field_name)) == lookup
        )
    if sku_id:
        lookup = _lookup_key(sku_id)
        mapping_matches.extend(
            mapping
            for mapping in store_products
            if _lookup_key(mapping.store_sku) == lookup
        )
    effective_matches = [
        mapping for mapping in mapping_matches if _mapping_is_effective(mapping, as_of)
    ]
    if mapping_matches and not effective_matches:
        return None, f"平台 SKU 映射在该订单日期无有效版本: {sku_id or platform_product_id}"
    mapped_product_ids = {mapping.product_id for mapping in effective_matches}
    if len(mapped_product_ids) > 1:
        return None, f"平台 SKU 映射到多个本地商品: {sku_id or platform_product_id}"
    if len(mapped_product_ids) == 1:
        return products_by_id[next(iter(mapped_product_ids))], None

    for value, label, lookup_mapping in (
        (sku_id, "SKU ID", by_sku),
        *[(value, label, by_name) for label, value in product_name_values],
    ):
        lookup = _lookup_key(value)
        if not lookup:
            continue
        matches = lookup_mapping.get(lookup, [])
        if len(matches) == 1:
            return matches[0], None
        if len(matches) > 1:
            return None, f"{label}匹配到多个本地商品: {value}"
    product_name = next((value for _, value in product_name_values if value), "")
    return None, f"未找到本地商品映射: SKU ID={sku_id or '-'}, 产品名={product_name or '-'}"


def _resolve_product_name(name: str, products: list[Product], specification: str = "") -> tuple[Product | None, str | None]:
    lookup = _lookup_key(unicodedata.normalize("NFKC", name))
    matches = [product for product in products if _lookup_key(unicodedata.normalize("NFKC", product.name)) == lookup]
    if specification:
        spec_key = _lookup_key(unicodedata.normalize("NFKC", specification))
        matches = [product for product in matches if
            _lookup_key(unicodedata.normalize("NFKC", getattr(product, "specification", None) or "")) == spec_key]
    identity = f"{name}, 规格/型号={specification}" if specification else name
    if len(matches) == 1:
        return matches[0], None
    if len(matches) > 1:
        return None, f"产品名称匹配到多个本地商品: {identity}"
    return None, f"未找到本地商品映射: 产品名={identity}"


def _resolve_platform_sku_components(
    row: dict,
    mappings_by_sku: dict[str, PlatformSkuMapping],
) -> tuple[list[dict] | None, str | None]:
    """Resolve an order-detail row strictly through its configured platform SKU ID."""
    sku_id = _text_value(row.get("SKU ID"))
    mapping = mappings_by_sku.get(sku_id)
    if not mapping:
        return None, f"未配置平台 SKU ID 映射: {sku_id or '-'}"
    if not mapping.components:
        return None, f"平台 SKU ID 未配置商品组件: {sku_id}"

    return [
        {
            "product": component.product,
            "component_name": component.product.name,
            "multiplier": component.quantity_per_sale,
        }
        for component in mapping.components
    ], None


def _resolve_product_components(
    row: dict,
    products: list[Product],
    store_products: list[StoreProduct],
    as_of: date | None,
    *, strict_names: bool = False,
) -> tuple[list[dict] | None, str | None]:
    """Resolve a platform product expression into local products and multipliers."""
    product_name = _text_value(row.get("产品名")) or _text_value(row.get("商品名称"))
    if not product_name:
        if strict_names:
            return None, "产品名为空，请填写本地商品名称或名称组合（例如商品A*2+商品B）"
        product, error = _resolve_product(row, products, store_products, as_of)
        return ([{"product": product, "component_name": product.name, "multiplier": 1}] if product else None), error

    try:
        parts = _product_expression_parts(product_name)
    except ValueError as exc:
        return None, str(exc)

    specification = source_local_specification(row)
    if specification and len(parts) > 1:
        return None, "商品名称组合格式无效: 一列规格无法指定多个组件，请在待确认区按本地SKU和规格逐项确认组合。"
    components: list[dict] = []
    for component_name, multiplier in parts:
        product, error = _resolve_product_name(component_name, products, specification)
        if not product:
            # A non-bundle row may still be resolved through platform SKU mapping.
            if len(parts) == 1 and not strict_names and not specification:
                product, error = _resolve_product(row, products, store_products, as_of)
            if not product:
                return None, error
        existing = next((item for item in components if item["product"].id == product.id), None)
        if existing:
            existing["multiplier"] += multiplier
        else:
            components.append({
                "product": product,
                "component_name": component_name,
                "multiplier": multiplier,
            })
    return components, None


def _component_allocation_shares(components: list[dict], item_quantity: int) -> list[Decimal]:
    total_cost_weight = sum(
        (component.get("cost_allocation_weight", Decimal("0")) for component in components),
        Decimal("0"),
    )
    if total_cost_weight > 0:
        return [
            component["cost_allocation_weight"] / total_cost_weight
            for component in components
        ]

    component_quantities = [item_quantity * component["multiplier"] for component in components]
    total_component_quantity = sum(component_quantities)
    if total_component_quantity <= 0:
        return [Decimal("0") for _ in components]
    return [
        Decimal(component_quantity) / Decimal(total_component_quantity)
        for component_quantity in component_quantities
    ]


def _allocate_available_stock(
    candidates: list[dict], stock_map: dict[int, int], *, batches: list[InventoryBatch] | None = None,
    reversal_limits=None,
) -> None:
    """Allocate stock in file order without partially fulfilling a row."""
    layers = defaultdict(list)
    if batches is None:
        for product_id, quantity in stock_map.items():
            layers[product_id].append([date.min, quantity, None])
    else:
        for batch in sorted(batches, key=lambda item: (item.product_id, item.arrived_at, item.id)):
            layers[batch.product_id].append([batch.arrived_at.date(), batch.remaining_quantity, batch.id])
    for item in candidates:
        if not item["is_inventory_sale"]:
            continue

        sold_at = (item.get("sold_at") or datetime.now()).replace(tzinfo=None)
        sold_on = sold_at.date()

        requirements = []
        demands = Counter()
        products = {}
        for component in item["components"]:
            required = item["quantity"] * component["multiplier"]
            product = component["product"]
            requirements.append((component, required))
            demands[product.id] += required
            products[product.id] = product

        available_by_product = {
            product_id: sum(quantity for arrived_on, quantity, _batch_id in layers[product_id] if arrived_on <= sold_on)
            for product_id in demands
        }
        for component, _required in requirements:
            component["available_quantity"] = available_by_product[component["product"].id]
        shortage_messages = [
            f"商品 {products[product_id].sku} 本行需要 {required} 件，销售日可用 {available_by_product[product_id]} 件"
            for product_id, required in demands.items()
            if available_by_product[product_id] < required
        ]
        if shortage_messages:
            item["mapping_error"] = "销售日可用库存不足：" + "；".join(shortage_messages)
            item["is_inventory_sale"] = False
            continue

        deductions = []
        for product_id, remaining in demands.items():
            for layer in layers[product_id]:
                if layer[0] > sold_on:
                    continue
                take = min(remaining, layer[1])
                if take:
                    deductions.append((layer, take))
                remaining -= take
                if not remaining:
                    break
        if reversal_limits and not reversal_limits.reserve({layer[2]: take for layer, take in deductions}, sold_at):
            item["mapping_error"] = HISTORICAL_STOCK_MESSAGE
            item["is_inventory_sale"] = False
            continue
        for layer, take in deductions:
            layer[1] -= take
        for component, required in requirements:
            component["sale_quantity"] = required


async def _allocate_stock_with_adjustments(db, candidates, product_ids, batches, *, lock):
    await hold_sales_before_adjustment(db, candidates, product_ids, lock=lock)
    earliest = min((item["sold_at"].replace(tzinfo=None) for item in candidates
                    if item["is_inventory_sale"] and item["sold_at"] is not None), default=None)
    limits = await load_reversal_stock_limits(db, batches, earliest, lock=lock)
    _allocate_available_stock(candidates, {}, batches=batches, reversal_limits=limits)


def _order_no(order_id: str, sku_id: str) -> str:
    value = f"{order_id}-{sku_id}" if sku_id else order_id
    if len(value) <= 64:
        return value
    return f"tt:{hashlib.sha256(value.encode('utf-8')).hexdigest()[:60]}"


ORDER_DETAIL_EVENT_KEY_FIELDS = (
    "结算单 ID",
    "付款 ID",
    "订单ID/调整单ID",
    "SKU ID",
    "交易类型",
    "结算日期",
    "数量",
    "结算总金额",
    "净商品销售额",
    "商品退款",
    "调整金额",
    "调整原因",
    "相关订单 ID",
    "客户付款",
    "客户退款",
)


def _legacy_source_key(row: dict, source_kind: str) -> str:
    if source_kind == "legacy_csv":
        value = f"legacy|{row.get('SKU','')}|{row.get('日期','')}|{row.get('数量','')}"
    else:
        value = "|".join(
            _text_value(row.get(name))
            for name in ("结算单 ID", "付款 ID", "订单ID/调整单ID", "SKU ID")
        )
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _source_key(row: dict, source_kind: str, products=None, *, historical=False) -> str:
    if source_kind == "legacy_csv":
        return _legacy_source_key(row, source_kind)

    # A TikTok order/SKU can legitimately have multiple settlement events,
    # such as the original sale followed by a refund or adjustment.
    value = "v2|" + "|".join(
        _text_value(row.get(name)) for name in ORDER_DETAIL_EVENT_KEY_FIELDS
    )
    if not _text_value(row.get("SKU ID")) and (key := sales_mapping.source_identity(row, products, historical=historical)):
        value += "|identity:" + key["kind"] + ":" + key["hash"]
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


COMPENSATION_TRANSACTION_TYPES = COMPENSATION_TYPES


def _require_bound_store(user: User) -> int:
    if user.store_id is None:
        raise HTTPException(status_code=403, detail="当前账号未绑定店铺，无法查看店铺敏感数据")
    return user.store_id


def _sales_read_store_id(user: User, requested_store_id: int | None = None) -> int | None:
    return requested_store_id if user.role == "admin" else _require_bound_store(user)


def _sale_store_scope(user: User, requested_store_id: int | None = None):
    store_id = _sales_read_store_id(user, requested_store_id)
    if store_id is None:
        return None
    return or_(
        Sale.store_id == store_id,
        and_(
            Sale.store_id.is_(None),
            Sale.user_id.in_(select(User.id).where(User.store_id == store_id)),
        ),
    )


def _other_expense_from_row(
    net_product_sales: Decimal,
    settlement_total: Decimal,
    transaction_type: str | None = None,
) -> Decimal:
    """Return the settlement difference shown as other expense."""
    return settlement_expense(net_product_sales, settlement_total, transaction_type)


def _is_missing_sku_id(value) -> bool:
    return _text_value(value).lower() in {"", "/", "-", "--", "n/a", "null"}


def _pending_confirmation_reason(entry) -> str:
    return entry.mapping_error or "待确认"


def _settlement_entry(
    row: dict,
    source_key: str,
    filename: str,
    sheet_name: str | None,
    product_id: int | None,
    sale_id: int | None,
    store_id: int | None,
    import_batch_id: int | None,
    exchange_rate: dict | None,
    mapping_error: str | None = None,
    *, settlement_only_reason: str | None = None, income_only: bool = False,
) -> SettlementEntry:
    def money(name: str) -> Decimal:
        return _decimal_value(row.get(name))

    raw_data = {str(key): _json_value(value) for key, value in row.items() if not key.startswith("_")}
    if settlement_only_reason:
        raw_data[SETTLEMENT_ONLY_KEY] = settlement_only_reason
    if income_only:
        raw_data[FINANCIAL_CLASSIFICATION_KEY] = INCOME_ONLY_GIFT
    return SettlementEntry(
        source_key=source_key,
        source_file=filename[:255] if filename else None,
        source_sheet=sheet_name,
        source_row_number=int(row["_row_number"]),
        settlement_id=_text_value(row.get("结算单 ID")) or None,
        payout_id=_text_value(row.get("付款 ID")) or None,
        order_id=_text_value(_source_value(row, "订单ID/调整单ID", "订单号", "SKU")),
        related_order_id=_text_value(row.get("相关订单 ID")) or None,
        platform_sku_id=_text_value(_source_value(row, "SKU ID", "SKU")),
        product_id=product_id,
        sale_id=sale_id,
        store_id=store_id,
        import_batch_id=import_batch_id,
        mapping_status="pending_confirmation" if mapping_error else "confirmed",
        mapping_error=mapping_error[:500] if mapping_error else None,
        status=_text_value(row.get("状态")) or None,
        currency=_text_value(row.get("货币")) or None,
        transaction_type=_text_value(row.get("交易类型")) or "订单",
        exchange_rate_to_cny=exchange_rate["rate"] if exchange_rate else None,
        exchange_rate_date=exchange_rate["rate_date"] if exchange_rate else None,
        exchange_rate_source=exchange_rate["source"] if exchange_rate else None,
        settlement_date=_datetime_value(row.get("结算日期")),
        order_created_at=_datetime_value(row.get("订单创建日期", row.get("日期"))),
        delivered_at=_datetime_value(row.get("订单送达日期")),
        quantity=_quantity_value(row.get("数量", 0), allow_negative=True) if _text_value(row.get("数量")) else 0,
        product_name=_text_value(_source_value(row, "产品名", "商品名称")) or None,
        sku_name=_text_value(row.get("SKU 名称")) or None,
        settlement_total=money("结算总金额"),
        net_product_sales=money("净商品销售额"),
        net_shipping=money("净运费"),
        taxes=money("税费"),
        platform_commission=money("平台佣金费"),
        service_fee=money("服务费"),
        sfp_service_fee=money("SFP 服务费"),
        per_item_fee=money("每件成交商品的费用"),
        tax_withholding=money("税款"),
        affiliate_commission=money("联盟佣金"),
        creator_commission=money("支付给达人的佣金"),
        creator_shop_ad_commission=money("支付给达人的店铺广告佣金"),
        affiliate_shop_ad_commission=money("支付给联盟服务商的店铺广告佣金"),
        gmv_max_ad_fee=money("GMV Max 广告费"),
        adjustment_amount=money("调整金额"),
        customer_payment=money("客户付款"),
        customer_refund=money("客户退款"),
        raw_data=raw_data,
    )


def _import_error_response(
    source_kind: str,
    sheet_name: str | None,
    total_rows: int,
    settlement_rows: int,
    errors: list[SalesImportError],
    warnings: list[str] | None = None,
):
    from fastapi.responses import JSONResponse

    response = SalesImportResponse(
        success=False,
        file_type=source_kind,
        sheet_name=sheet_name,
        total_rows=total_rows,
        settlement_rows=settlement_rows,
        sales_created=0,
        skipped_duplicates=0,
        failed_rows=len(errors),
        pending_confirmation=0,
        errors=errors,
        warnings=warnings or [],
    )
    return JSONResponse(status_code=400, content=response.model_dump(mode="json"))


async def _resolve_import_store(db, user, store_id):
    if user.role == "admin":
        if store_id is None:
            raise HTTPException(400, detail={"code": "import_store_required", "message": "请选择导入店铺"})
    else:
        if user.store_id is None:
            raise HTTPException(400, detail="当前账号未绑定店铺，请联系管理员")
        if store_id is not None and store_id != user.store_id:
            raise HTTPException(403, detail={"code": "import_store_forbidden", "message": "只能导入到账号绑定的店铺"})
        store_id = user.store_id
    store = await db.get(Store, store_id)
    if not store or not store.is_active:
        raise HTTPException(400, detail={"code": "import_store_unavailable", "message": "导入店铺不存在或已停用"})
    return store


@router.post("/import", response_model=SalesImportResponse)
async def import_sales_file(
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(RequireOperator),
    store_id: Annotated[int | None, Form(gt=0)] = None,
    preview_token: Annotated[str | None, Form(max_length=2048)] = None,
):
    """导入旧版三列 CSV 或 TikTok Shop“订单详情”工作表。"""
    return await _import_sales_file(file, db, user, store_id, preview_token=preview_token)


@router.post("/import-preview")
async def preview_sales_import(file: UploadFile = File(...), db: AsyncSession = Depends(get_db),
    user: User = Depends(RequireOperator), store_id: Annotated[int | None, Form(gt=0)] = None):
    try:
        return await _import_sales_file(file, db, user, store_id, preview=True)
    finally:
        await db.rollback()


@router.get("/product-mappings")
async def list_sales_product_mappings(store_id: Annotated[int, Query(gt=0)],
    db: AsyncSession = Depends(get_db), user: User = Depends(RequireAnyRole)):
    await _resolve_import_store(db, user, store_id)
    mappings = await sales_mapping.load_mappings(db, [store_id])
    latest = {}
    for mapping in mappings:
        key = (mapping.key_kind, mapping.key_hash)
        latest[key] = max(latest.get(key, 0), mapping.id)
    products = {p.id: p for p in (await db.execute(select(Product).where(Product.id.in_(
        {c.product_id for m in mappings for c in m.components})))).scalars().all()} if mappings else {}
    return [{"id": m.id, "store_id": m.store_id, "key_kind": m.key_kind, "key_value": m.key_value,
        "latest_version_id": latest[(m.key_kind, m.key_hash)],
        "effective_from": m.effective_from, "source_unit": m.source_unit, "is_active": m.is_active,
        "created_by": m.created_by, "created_at": m.created_at,
        "components": [{"product_id": c.product_id, "multiplier": c.multiplier,
            "sku": products[c.product_id].sku, "name": products[c.product_id].name,
            "specification": products[c.product_id].specification} for c in m.components]} for m in mappings]


@router.post("/product-mappings", status_code=201)
async def create_sales_product_mapping(data: SalesMappingCreate, db: AsyncSession = Depends(get_db),
    user: User = Depends(RequireOperator)):
    await _resolve_import_store(db, user, data.store_id)
    try:
        products = (await db.execute(select(Product).where(Product.id.in_([c.product_id for c in data.components])))).scalars().all()
        parts = sales_mapping.components_from_ids([c.model_dump() for c in data.components], products)
        if not parts:
            raise HTTPException(422, detail={"code": "sales_mapping_component_invalid", "message": "商品不存在或扣库倍数无效"})
        mapping = await sales_mapping.save_mapping(db, user, data.store_id, sales_mapping.identity(data.key_kind, data.key_value),
            data, parts, is_active=data.is_active)
        result = {"id": mapping.id, "effective_from": mapping.effective_from}
        await db.commit()
        return result
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, detail={"code": "sales_mapping_conflict", "message": "映射引用的商品或店铺已改变，请刷新后重试"}) from None
    except Exception:
        await db.rollback()
        raise


@router.post("/import-stream")
async def import_sales_stream(
    file: UploadFile = File(...),
    user: User = Depends(RequireOperator),
    store_id: Annotated[int | None, Form(gt=0)] = None,
    preview_token: Annotated[str | None, Form(max_length=2048)] = None,
):
    # FastAPI can close request-scoped dependencies before streaming finishes.
    # Capture only the authorization fields and bytes, then own a fresh session
    # for the entire existing atomic import (including rollback and commit).
    principal = SimpleNamespace(id=user.id, role=user.role, store_id=user.store_id)
    content = await file.read()
    filename = file.filename or ""

    async def run(progress):
        try:
            async with async_session() as db:
                upload = UploadFile(io.BytesIO(content), filename=filename)
                result = await _import_sales_file(upload, db, principal, store_id, progress, preview_token=preview_token)
                if hasattr(result, "body"):
                    status, data = result.status_code, json.loads(result.body)
                else:
                    status, data = 200, result.model_dump(mode="json")
            progress.publish({"type": "result", "status": status, "data": data})
        except HTTPException as exc:
            progress.publish({"type": "result", "status": exc.status_code,
                              "data": {"detail": exc.detail}})
        except Exception as exc:
            # SQL exception strings may contain source rows/connection details.
            logging.getLogger(__name__).error("Sales import failed (%s)", type(exc).__name__)
            progress.publish({"type": "result", "status": 500, "data": {"detail": {
                "code": "sales_import_failed", "message": IMPORT_MESSAGES["zh-CN"]["failed"]}}})

    return StreamingResponse(ImportProgress().stream(run), media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


async def _write_candidate_sales(db, item, *, user_id, store_id):
    """原文件导入与待确认重试共用FIFO及金额分摊；调用方先锁全量商品批次。"""
    sales_by_product = {}
    if not item["is_inventory_sale"]:
        return sales_by_product
    component_sales = []
    total_component_quantity = sum(
        item["quantity"] * component["multiplier"]
        for component in item["components"]
    )
    initial_share = (
        item["net_product_sales"] / Decimal(total_component_quantity)
        if total_component_quantity > 0 else Decimal("0")
    )
    for component in item["components"]:
        component_quantity = item["quantity"] * component["multiplier"]
        component_other_expense = item["other_expense"] * Decimal(component_quantity) / Decimal(total_component_quantity)
        try:
            sale, _ = await fifo_sell(
                db=db,
                product_id=component["product"].id,
                order_no=item["order_no"],
                quantity=component_quantity,
                selling_price=initial_share,
                platform_fee=component_other_expense,
                sold_at=item["sold_at"],
                user_id=user_id,
                store_id=store_id,
                commit=False,
                claim_order=not component_sales,
                adjustment_checked=True,
            )
        except InsufficientStockError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        sales_by_product[component["product"].id] = sale
        component_sales.append((component, sale, component_quantity))
    total_cost = sum((sale.total_cost for _, sale, *_ in component_sales), Decimal("0"))
    if total_cost > 0:
        for component, sale, _ in component_sales:
            component["cost_allocation_weight"] = sale.total_cost
        component_shares = _component_allocation_shares(
            item["components"], item["quantity"]
        )
        for (_, sale, component_quantity), component_share in zip(component_sales, component_shares):
            allocated_sales = item["net_product_sales"] * component_share
            allocated_other_expense = item["other_expense"] * component_share
            sale.selling_price = allocated_sales / Decimal(component_quantity)
            sale.platform_fee = allocated_other_expense
            sale.profit = allocated_sales - sale.total_cost - allocated_other_expense

    return sales_by_product


async def _import_sales_file(file, db, user, store_id, progress=None, *, preview=False, preview_token=None):
    async def report(stage, processed=None, total=None):
        if progress is not None:
            await progress.update(stage, processed, total)

    await report("parsing")
    import_store = await _resolve_import_store(db, user, store_id)
    if not preview:
        locked_stores = await sales_mapping.lock_stores(db, [import_store.id])
        if not locked_stores or not locked_stores[0].is_active:
            raise HTTPException(400, detail="导入店铺不存在或已停用")

    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="导入文件为空")
    source_kind, sheet_name, rows = await run_in_threadpool(_read_import_file, file.filename or "", content)
    if not rows:
        raise HTTPException(status_code=400, detail="文件中没有可导入的数据行")

    await report("validating", 0, len(rows))
    non_stock_skus = await non_inventory_skus(db, {import_store.id}) if source_kind == "order_detail" else set()
    products = list((await db.execute(select(Product).order_by(Product.id))).scalars().all())
    mappings = await sales_mapping.load_mappings(db, [import_store.id], locked=not preview) if source_kind == "order_detail" else []
    store_products: list[StoreProduct] = []
    if source_kind != "order_detail":
        store_products = list(
            (
                await db.execute(
                    select(StoreProduct).where(StoreProduct.is_active.is_(True), StoreProduct.store_id == import_store.id)
                )
            ).scalars().all()
        )
    source_keys = [_source_key(row, source_kind, products) for row in rows]
    legacy_source_keys = [_legacy_source_key(row, source_kind) for row in rows]
    existing_entries = {
        key
        for key in (
            await db.execute(
                select(SettlementEntry.source_key).where(SettlementEntry.source_key.in_(source_keys), SettlementEntry.store_id == import_store.id)
            )
        ).scalars()
    }
    if source_kind == "order_detail":
        # Preserve idempotency for records imported before the event key was
        # expanded. Compare their raw rows with the new key instead of treating
        # every sale/refund pair as the same legacy event.
        legacy_entries = (
            await db.execute(
                select(SettlementEntry).where(
                    SettlementEntry.source_key.in_(legacy_source_keys), SettlementEntry.store_id == import_store.id
                )
            )
        ).scalars().all()
        existing_entries.update(
            _source_key(entry.raw_data or {}, source_kind, products, historical=True)
            for entry in legacy_entries
        )
        # 旧本地SKU事件使用表达式原文哈希。只读取本次涉及的店铺/订单，
        # 按实际组件重算比较键；不回填旧source_key、order_no或库存。
        local_orders = {_text_value(row.get("订单ID/调整单ID")) for row in rows
                        if (key := sales_mapping.source_identity(row)) and key["kind"] == "local_sku"}
        if local_orders:
            local_entries = (await db.execute(select(SettlementEntry).where(
                SettlementEntry.store_id == import_store.id, SettlementEntry.order_id.in_(local_orders)))).scalars().all()
            existing_entries.update(_source_key(entry.raw_data or {}, source_kind, products, historical=historical)
                                    for entry in local_entries for historical in (False, True))
    errors: list[SalesImportError] = []
    warnings: list[str] = []
    candidates = []
    skipped_duplicates = 0
    source_key_counts = Counter(source_keys)

    for index, (row, source_key) in enumerate(zip(rows, source_keys)):
        if index and index % 50 == 0:
            await report("validating", index, len(rows))
        row_number = int(row["_row_number"])
        identifier = _text_value(_source_value(row, "订单ID/调整单ID", "SKU")) or None
        if source_key_counts[source_key] > 1:
            errors.append(SalesImportError(row=row_number, message="文件内存在重复的订单详情行", identifier=identifier))
            continue
        if source_key in existing_entries:
            skipped_duplicates += 1
            continue
        try:
            quantity = _quantity_value(row.get("数量"), allow_negative=source_kind == "order_detail")
        except ValueError as exc:
            errors.append(SalesImportError(row=row_number, message=str(exc), identifier=identifier))
            continue

        transaction_type = _text_value(row.get("交易类型")) or "订单"
        is_inventory_sale = source_kind == "legacy_csv" or (
            transaction_type == "订单" and quantity > 0
        )
        settlement_only_reason = None
        income_only = False
        if source_kind == "legacy_csv":
            try:
                sold_at = _datetime_value(row.get("日期"))
            except ValueError as exc:
                errors.append(SalesImportError(row=row_number, message=str(exc), identifier=identifier))
                continue
            if sold_at is None:
                errors.append(SalesImportError(row=row_number, message="销售日期不能为空", identifier=identifier))
                continue
            order_created_at = None
            settlement_date = None
            net_product_sales = Decimal("0")
            settlement_total = Decimal("0")
            other_expense = Decimal("0")
        else:
            try:
                order_created_at = _datetime_value(row.get("订单创建日期"))
                settlement_date = _datetime_value(row.get("结算日期"))
                net_product_sales = _decimal_value(row.get("净商品销售额"))
                settlement_total = _decimal_value(row.get("结算总金额"))
                if transaction_type == "订单":
                    income_only = is_income_only_order(import_store, row.get("订单ID/调整单ID"), row.get("SKU ID"), order_created_at)
                    settlement_only_reason = _order_settlement_only_reason(row, net_product_sales, settlement_total,
                        non_inventory=not income_only and (import_store.id, _text_value(row.get("SKU ID"))) in non_stock_skus)
                    # 负净额普通订单仍在原有的日期与来源校验后转为仅结算。
                    if settlement_only_reason and (net_product_sales >= 0 or settlement_only_reason == NON_INVENTORY):
                        is_inventory_sale = False
            except ValueError as exc:
                errors.append(SalesImportError(row=row_number, message=str(exc), identifier=identifier))
                continue
            if is_inventory_sale and not (order_created_at or settlement_date):
                errors.append(SalesImportError(row=row_number, message="订单创建日期和结算日期不能同时为空", identifier=identifier))
                continue
            sold_at = order_created_at or settlement_date

        lookup_date = sold_at.date() if sold_at else None
        if is_inventory_sale and source_kind == "order_detail":
            if not _text_value(row.get("订单ID/调整单ID")):
                errors.append(SalesImportError(row=row_number, message="订单 ID 不能为空", identifier=identifier))
                continue
            if not sales_mapping.source_identity(row):
                errors.append(SalesImportError(row=row_number, message="至少需要来源编码、本地SKU或产品名", identifier=identifier))
                continue
        if source_kind == "legacy_csv":
            # Keep the original order number format so old imports remain deduplicated.
            order_no = f"{row['日期']}-{row['SKU']}"[:64]
        else:
            if is_inventory_sale and net_product_sales < 0:
                warnings.append(f"第 {row_number} 行商品销售额为负，仅保存结算行，不扣库存")
                is_inventory_sale = False
            order_id = _text_value(row.get("订单ID/调整单ID"))
            sku_id = sales_mapping.order_identifier(row, products)
            order_no = _order_no(order_id, sku_id)
            other_expense = _other_expense_from_row(
                net_product_sales, settlement_total, transaction_type
            )

        if is_inventory_sale and quantity <= 0:
            errors.append(SalesImportError(row=row_number, message="销售数量必须大于 0", identifier=identifier))
            continue

        resolution = None
        if source_kind == "order_detail":
            is_compensation = transaction_type in COMPENSATION_TRANSACTION_TYPES
            if is_compensation or settlement_only_reason == NON_INVENTORY:
                components, mapping_error = [], None
                is_inventory_sale = False
            else:
                components, mapping_error, resolution = sales_mapping.resolve(row, products, mappings, import_store.id, lookup_date)
                # 退款/调整只保留可确认的商品归属；识别失败不阻止结算入账，也不扣库。
                if not is_inventory_sale and mapping_error:
                    components, mapping_error = [], None
        else:
            is_compensation = False
            components, mapping_error = _resolve_product_components(
                row, products, store_products, lookup_date
            )
            if components:
                resolution = sales_mapping.snapshot(components, "legacy_sku")
        pending_mapping_error = None
        if is_inventory_sale and components and any(quantity * p["multiplier"] > 2147483647 for p in components):
            components, mapping_error = [], "历史映射配置无效: 销售数量乘扣库倍数超出库存数量上限"
        if not components and not is_compensation and (source_kind != "order_detail" or is_inventory_sale):
            pending_mapping_error = mapping_error or "商品映射失败"
            is_inventory_sale = False

        candidates.append({
            "row": row,
            "source_key": source_key,
            "components": components or [],
            "quantity": quantity,
            "sold_at": sold_at,
            "order_no": order_no,
            "net_product_sales": net_product_sales,
            "other_expense": other_expense,
            "is_inventory_sale": is_inventory_sale,
            "settlement_only_reason": settlement_only_reason,
            "income_only": income_only,
            "mapping_error": pending_mapping_error,
            "resolution": resolution,
        })

    await report("validating", len(rows), len(rows))
    inventory_orders = Counter(item["order_no"] for item in candidates if item["is_inventory_sale"])
    for item in candidates:
        if item["is_inventory_sale"] and inventory_orders[item["order_no"]] > 1:
            errors.append(SalesImportError(row=int(item["row"]["_row_number"]),
                message=IMPORT_MESSAGES["zh-CN"]["duplicate_inventory_order"], identifier=item["order_no"]))
    if errors:
        return _import_error_response(source_kind, sheet_name, len(rows), len(rows), errors, warnings)

    fx_requirements: set[tuple[str, date]] = set()
    for item in candidates:
        currency = (
            _text_value(item["row"].get("货币")).upper()
            if source_kind == "order_detail"
            else "CNY"
        )
        item["currency"] = currency
        item["exchange_rate"] = None
        if item["sold_at"] is not None and currency:
            fx_requirements.add((currency, item["sold_at"].date()))
    await report("exchange_rates")
    try:
        exchange_rates = await get_cny_rates(fx_requirements) if not preview else {}
    except ExchangeRateError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    for item in candidates:
        if item["sold_at"] is not None and item["currency"]:
            item["exchange_rate"] = exchange_rates.get(
                (item["currency"], item["sold_at"].date())
            )

    candidate_order_nos = [item["order_no"] for item in candidates if item["is_inventory_sale"]]
    existing_order_nos = set(
        (
            await db.execute(select(Sale.order_no).where(Sale.order_no.in_(candidate_order_nos)))
        ).scalars()
    ) if candidate_order_nos else set()
    duplicate_candidates = [item for item in candidates if item["is_inventory_sale"] and item["order_no"] in existing_order_nos]
    if duplicate_candidates:
        for item in duplicate_candidates:
            errors.append(SalesImportError(
                row=int(item["row"]["_row_number"]),
                message="销售订单已存在，可能是重复导入",
                identifier=item["order_no"],
            ))
        return _import_error_response(source_kind, sheet_name, len(rows), len(rows), errors, warnings)

    await report("inventory")
    required_product_ids: set[int] = set()
    for item in candidates:
        if item["is_inventory_sale"]:
            for component in item["components"]:
                required_product_ids.add(component["product"].id)
    if required_product_ids:
        # Keep the import's per-row stock allocation in the same locked view
        # used by fifo_sell, including when another sale is finishing now.
        locked_batches = ((await db.execute(select(InventoryBatch).where(
            InventoryBatch.product_id.in_(required_product_ids), InventoryBatch.remaining_quantity > 0,
            InventoryBatch.voided_at.is_(None)))).scalars().all() if preview else await lock_fifo_batches(db, required_product_ids))
    # 其他来源及销售行必须在FIFO批次之后锁定，与批次编辑/文件撤销同序。
    for item in await sales_mapping.conflicting_source_orders(db, candidates, store_id=import_store.id,
                                                            locked=not preview, products=products):
        errors.append(SalesImportError(row=int(item["row"]["_row_number"]),
            message="同一订单已出库或来源编码冲突，请核对原记录，不能通过补换编码重复出库", identifier=item["order_no"]))
    if errors:
        return _import_error_response(source_kind, sheet_name, len(rows), len(rows), errors, warnings)
    if required_product_ids:
        await _allocate_stock_with_adjustments(db, candidates, required_product_ids, locked_batches, lock=not preview)

    pending_confirmation = sum(1 for item in candidates if item["mapping_error"])
    plan = {"rows": sales_preview.candidate_rows(candidates), "skipped_duplicates": skipped_duplicates}
    context = {"kind": "import", "user": user.id, "store": import_store.id, "file": hashlib.sha256(content).hexdigest()}
    if preview:
        return {**plan, "total_rows": len(rows), "pending_confirmation": pending_confirmation,
                "preview_token": sales_preview.issue(context, plan)}
    if preview_token:
        sales_preview.verify(preview_token, context, plan)
    import_batch = SalesImportBatch(
        user_id=user.id,
        store_id=import_store.id if import_store else None,
        file_name=(file.filename or "未命名导入文件")[:255],
        file_type=source_kind,
        sheet_name=sheet_name,
        total_rows=len(rows),
        settlement_rows=len(candidates),
        sales_created=0,
        skipped_duplicates=skipped_duplicates,
        pending_confirmation=pending_confirmation,
        status="completed",
    )
    db.add(import_batch)
    await db.flush()

    sales_created = 0
    await report("writing", 0, len(candidates))
    try:
        for index, item in enumerate(candidates, 1):
            sales_by_product = await _write_candidate_sales(db, item, user_id=user.id,
                store_id=import_store.id if import_store else None)
            sales_created += len(sales_by_product)
            settlement_product_id = None
            settlement_sale_id = None
            if len(item["components"]) == 1:
                settlement_product_id = item["components"][0]["product"].id
                settlement_sale_id = next(iter(sales_by_product.values())).id if sales_by_product else None
            settlement_entry = _settlement_entry(
                item["row"], item["source_key"], file.filename or "", sheet_name,
                settlement_product_id,
                settlement_sale_id,
                import_store.id if import_store else None,
                import_batch.id,
                item["exchange_rate"],
                item["mapping_error"],
                settlement_only_reason=item["settlement_only_reason"],
                income_only=item["income_only"],
            )
            if item.get("resolution"):
                settlement_entry.raw_data = {**settlement_entry.raw_data, "_product_resolution": item["resolution"]}
            db.add(settlement_entry)
            await db.flush()
            for component in item["components"]:
                db.add(SettlementEntryAllocation(
                    settlement_entry_id=settlement_entry.id,
                    product_id=component["product"].id,
                    sale_id=sales_by_product.get(component["product"].id).id
                    if component["product"].id in sales_by_product else None,
                    component_name=component["component_name"],
                    multiplier=component["multiplier"],
                    quantity=item["quantity"] * component["multiplier"],
                ))
            if index % 25 == 0 or index == len(candidates):
                await report("writing", index, len(candidates))
        import_batch.sales_created = sales_created
        result = SalesImportResponse(
            success=True, file_type=source_kind, sheet_name=sheet_name,
            total_rows=len(rows), settlement_rows=len(candidates), sales_created=sales_created,
            skipped_duplicates=skipped_duplicates, failed_rows=0,
            pending_confirmation=pending_confirmation, import_batch_id=import_batch.id,
            warnings=warnings,
            pending_details=[SalesImportError(row=int(item["row"]["_row_number"]),
                message=item["mapping_error"], identifier=item["order_no"])
                for item in candidates if item["mapping_error"]],
        )
        # 与既有导入同一事务保存；不新增提交、不改写候选、库存或 FIFO 明细。
        import_batch.result_snapshot = result.model_dump(mode="json")
        await report("committing")
        await db.commit()
    except HTTPException:
        await db.rollback()
        raise
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail="导入数据与已有记录冲突，请刷新后重试")

    return result


def _sales_import_batch_response(batch, username, store_name, user):
    return SalesImportBatchResponse(
        id=batch.id, file_name=batch.file_name, file_type=batch.file_type, sheet_name=batch.sheet_name,
        imported_by=username, store_name=store_name, total_rows=batch.total_rows,
        settlement_rows=batch.settlement_rows, sales_created=batch.sales_created,
        skipped_duplicates=batch.skipped_duplicates, pending_confirmation=batch.pending_confirmation,
        status=batch.status, imported_at=batch.imported_at, rolled_back_at=batch.rolled_back_at,
        can_rollback=(batch.status == "completed" and user.role in ("admin", "operator")
            and (user.role == "admin" or batch.store_id == user.store_id)),
    )


@router.get("/imports", response_model=list[SalesImportBatchResponse])
async def list_sales_imports(
    limit: int = Query(default=20, ge=1, le=100),
    status: Literal["completed", "rolled_back"] | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(RequireAnyRole),
):
    stmt = (
        select(SalesImportBatch, User.username, Store.name)
        .outerjoin(User, User.id == SalesImportBatch.user_id)
        .outerjoin(Store, Store.id == SalesImportBatch.store_id)
        .order_by(SalesImportBatch.imported_at.desc(), SalesImportBatch.id.desc())
        .limit(limit)
    )
    if user.role != "admin":
        stmt = stmt.where(SalesImportBatch.store_id == _require_bound_store(user))
    if status is not None:
        stmt = stmt.where(SalesImportBatch.status == status)
    rows = (await db.execute(stmt)).all()
    return [_sales_import_batch_response(batch, username, store_name, user) for batch, username, store_name in rows]


@router.get("/imports/{import_batch_id}/result", response_model=SalesImportResultResponse)
async def get_sales_import_result(
    import_batch_id: int, response: Response,
    db: AsyncSession = Depends(get_db), user: User = Depends(RequireAnyRole),
):
    stmt = (select(SalesImportBatch, User.username, Store.name)
        .options(undefer(SalesImportBatch.result_snapshot))
        .outerjoin(User, User.id == SalesImportBatch.user_id)
        .outerjoin(Store, Store.id == SalesImportBatch.store_id)
        .where(SalesImportBatch.id == import_batch_id))
    if user.role != "admin":
        stmt = stmt.where(SalesImportBatch.store_id == _require_bound_store(user))
    row = (await db.execute(stmt)).one_or_none()
    if row is None:
        raise HTTPException(404, detail={"code": "sales_import_result_not_found", "message": "导入记录不存在或无权访问。"})
    batch, username, store_name = row
    response.headers["Cache-Control"] = "private, no-store"
    return SalesImportResultResponse(**_sales_import_batch_response(batch, username, store_name, user).model_dump(),
        result=batch.result_snapshot)


@router.post("/imports/{import_batch_id}/rollback", response_model=SalesImportRollbackResponse)
async def rollback_sales_import(
    import_batch_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(RequireOperator),
):
    import_batch = await db.scalar(
        select(SalesImportBatch)
        .where(SalesImportBatch.id == import_batch_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if not import_batch:
        raise HTTPException(status_code=404, detail="导入记录不存在")
    if user.role != "admin" and import_batch.store_id != _require_bound_store(user):
        raise HTTPException(status_code=403, detail="只能撤销当前店铺导入的文件")
    if import_batch.status != "completed":
        raise HTTPException(status_code=409, detail="该导入已经撤销")

    entry_ids = list(
        (
            await db.execute(
                select(SettlementEntry.id).where(
                    SettlementEntry.import_batch_id == import_batch.id
                )
            )
        ).scalars()
    )
    sale_ids: set[int] = set()
    if entry_ids:
        from services.finance_config import financial_controls_enabled
        if financial_controls_enabled():
            from models import FinancialExpense, SettlementClassification
            # 已持有导入头锁，财务关联也先锁该头；当前读检查不遗漏并发提交。
            references = []
            for model in (FinancialExpense, SettlementClassification):
                references.append(await db.scalar(select(model.id).where(
                    model.settlement_entry_id.in_(entry_ids)).limit(1).with_for_update()))
            if any(value is not None for value in references):
                raise HTTPException(409, detail={"code": "import_has_financial_references",
                    "message": "该导入已有费用凭证或结算分类，不能物理撤销；请保留来源，通过更正凭证处理。"})
        sale_ids.update(
            sale_id
            for sale_id in (
                await db.execute(
                    select(SettlementEntryAllocation.sale_id).where(
                        SettlementEntryAllocation.settlement_entry_id.in_(entry_ids),
                        SettlementEntryAllocation.sale_id.is_not(None),
                    )
                )
            ).scalars()
            if sale_id is not None
        )
        sale_ids.update(
            sale_id
            for sale_id in (
                await db.execute(
                    select(SettlementEntry.sale_id).where(
                        SettlementEntry.id.in_(entry_ids),
                        SettlementEntry.sale_id.is_not(None),
                    )
                )
            ).scalars()
            if sale_id is not None
        )

    restored_quantity = 0
    if sale_ids:
        restore_rows = (
            await db.execute(
                select(
                    SaleCostDetail.batch_id,
                    func.sum(SaleCostDetail.quantity),
                    func.min(Sale.sold_at),
                )
                .join(Sale, Sale.id == SaleCostDetail.sale_id)
                .where(SaleCostDetail.sale_id.in_(sale_ids))
                .group_by(SaleCostDetail.batch_id)
            )
        ).all()
        inventory_batches = {
            batch.id: batch
            for batch in (
                await db.execute(
                    select(InventoryBatch)
                    .where(InventoryBatch.id.in_([row.batch_id for row in restore_rows]))
                    .order_by(
                        InventoryBatch.product_id,
                        InventoryBatch.arrived_at,
                        InventoryBatch.id,
                    )
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            ).scalars()
        }
        cutoffs = await adjustment_cutoffs(db, {batch.product_id for batch in inventory_batches.values()}, lock=True)
        for batch_id, quantity, sold_at in restore_rows:
            inventory_batch = inventory_batches.get(batch_id)
            quantity = int(quantity or 0)
            if not inventory_batch:
                raise HTTPException(status_code=409, detail=f"库存批次 {batch_id} 不存在，无法撤销")
            if precedes_adjustment(cutoffs, inventory_batch.product_id, sold_at):
                raise HTTPException(409, detail={"code": "inventory_adjustment_backdated", "message": BACKDATED_ADJUSTMENT_MESSAGE})
            if inventory_batch.remaining_quantity + quantity > inventory_batch.quantity:
                raise HTTPException(status_code=409, detail=f"库存批次 {inventory_batch.batch_no} 的恢复数量异常")
        for batch_id, quantity, _sold_at in restore_rows:
            quantity = int(quantity or 0)
            inventory_batches[batch_id].remaining_quantity += quantity
            restored_quantity += quantity

    if entry_ids:
        await db.execute(
            delete(SettlementEntryAllocation).where(
                SettlementEntryAllocation.settlement_entry_id.in_(entry_ids)
            )
        )
        await db.execute(delete(SettlementEntry).where(SettlementEntry.id.in_(entry_ids)))
    if sale_ids:
        await db.execute(delete(SaleCostDetail).where(SaleCostDetail.sale_id.in_(sale_ids)))
        await db.execute(delete(Sale).where(Sale.id.in_(sale_ids)))

    import_batch.status = "rolled_back"
    import_batch.rolled_back_at = datetime.now()
    import_batch.rolled_back_by_user_id = user.id
    await db.commit()
    return SalesImportRollbackResponse(
        success=True,
        import_batch_id=import_batch.id,
        restored_quantity=restored_quantity,
        sales_removed=len(sale_ids),
        settlement_rows_removed=len(entry_ids),
    )


def _build_sale_response(
    sale: Sale,
    cost_details: list[dict],
    currency: str = "CNY",
    store_name: str | None = None,
    exchange_rate_to_cny: Decimal | None = Decimal("1"),
    exchange_rate_date: date | None = None,
    exchange_rate_source: str | None = "CNY",
    source_net_product_sales: Decimal | None = None,
    source_other_expense: Decimal | None = None,
    cost_context: dict | None = None,
    source_context: dict | None = None,
) -> SaleResponse:
    cost_context = cost_context or {}
    income_only = cost_context.get("income_only", False)
    adjusted_cost = Decimal(0) if income_only else sale.total_cost + cost_context.get("adjustment", Decimal(0))
    parts = cost_context.get("components")
    units = {key: (value / Decimal(sale.quantity)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
             for key, value in parts.items()} if parts is not None and sale.quantity > 0 and not income_only else {}
    unit_total = ((adjusted_cost / Decimal(sale.quantity)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
                  if sale.quantity > 0 and not income_only and cost_context.get("cost_status") != "needs_review" else None)
    parts = rounded_cost_components(parts, adjusted_cost) if parts is not None else {}
    currency = currency.upper()
    if currency == "CNY":
        exchange_rate_to_cny = exchange_rate_to_cny or Decimal("1")
        exchange_rate_date = exchange_rate_date or sale.sold_at.date()
        exchange_rate_source = exchange_rate_source or "CNY"
    exchange_rate_to_cny = valid_rate(currency, exchange_rate_to_cny)
    selling_price_cny = None
    sales_revenue_cny = None
    platform_fee_cny = None
    profit_cny = None
    source_net_product_sales = (
        sale.selling_price * sale.quantity
        if source_net_product_sales is None
        else source_net_product_sales
    )
    source_other_expense = (
        sale.platform_fee if source_other_expense is None else source_other_expense
    )
    report_rate = {"rate_to_cny": exchange_rate_to_cny}
    sales_revenue_cny = convert_report_amount(source_net_product_sales, report_rate)
    if not income_only and sales_revenue_cny is not None:
        selling_price_cny = (
            sales_revenue_cny / sale.quantity if sale.quantity else Decimal("0")
        )
    platform_fee_cny = convert_report_amount(source_other_expense, report_rate)
    if sales_revenue_cny is not None and platform_fee_cny is not None and cost_context.get("cost_status") != "needs_review":
        profit_cny = sales_revenue_cny - adjusted_cost - platform_fee_cny
    return SaleResponse(
        **{key: value for key, value in (source_context or {}).items()
           if key in {"transaction_type", "source_sku_id", "source_product_name", "source_specification", "source_quantity", "source_type", "exchange_rate_month", "exchange_rate_policy", "exchange_rate_store_id", "exchange_rate_mode", "exchange_rate_status", "exchange_rate_is_provisional"} and value is not None},
        display_sku=(source_context or {}).get("source_sku_id"),
        display_name=(source_context or {}).get("display_product_name") or (source_context or {}).get("source_product_name"),
        id=sale.id,
        business_kind="opening_deduction" if is_opening_deduction(sale) else "inventory_sale",
        income_only=income_only,
        product_id=sale.product_id,
        user_id=sale.user_id,
        order_no=sale.order_no,
        display_order_no=_text_value((source_context or {}).get("source_order_no")) or sale.order_no,
        quantity=sale.quantity,
        selling_price=sale.selling_price,
        total_cost=adjusted_cost,
        original_total_cost=sale.total_cost,
        cost_adjustment_cny=cost_context.get("adjustment", Decimal(0)),
        cost_status=cost_context.get("cost_status", "unverified"),
        cost_review_reason=cost_context.get("cost_review_reason"),
        purchase_cost_cny=parts.get("purchase"),
        head_shipping_cost_cny=parts.get("head_shipping"),
        last_mile_cost_cny=parts.get("last_mile"),
        other_cost_cny=parts.get("other"),
        order_total_cost_cny=sum(parts.values(), Decimal(0)) if parts else None,
        cost_breakdown_review_reason=cost_context.get("breakdown_review_reason"),
        unit_purchase_cost_cny=units.get("purchase"),
        unit_head_shipping_cost_cny=units.get("head_shipping"),
        unit_last_mile_cost_cny=units.get("last_mile"),
        unit_other_cost_cny=units.get("other"),
        unit_total_cost_cny=unit_total,
        platform_fee=sale.platform_fee,
        profit=(source_net_product_sales if source_net_product_sales is not None else sale.selling_price * sale.quantity)
            - (source_other_expense if source_other_expense is not None else sale.platform_fee) if income_only else sale.profit,
        currency=currency,
        source_row_net_product_sales=(source_context or {}).get("source_row_net_product_sales"),
        source_row_settlement_total=(source_context or {}).get("source_row_settlement_total"),
        allocated_net_product_sales=(source_context or {}).get("allocated_net_product_sales"),
        allocated_settlement_total=(source_context or {}).get("allocated_settlement_total"),
        exchange_rate_to_cny=exchange_rate_to_cny,
        exchange_rate_date=exchange_rate_date,
        exchange_rate_source=exchange_rate_source,
        selling_price_cny=None if income_only else selling_price_cny,
        impairment_cny=Decimal(0) if income_only else None,
        sales_revenue_cny=sales_revenue_cny,
        platform_fee_cny=platform_fee_cny,
        profit_cny=profit_cny,
        store_name=store_name,
        sold_at=sale.sold_at,
        created_at=sale.created_at,
        cost_details=[
            CostDetailResponse(
                batch_id=d["batch_id"],
                batch_no=d["batch_no"],
                quantity=d["quantity"],
                unit_cost=Decimal(0) if income_only else d["unit_cost"] + cost_context.get("batch_deltas", {}).get(d["batch_id"], Decimal(0)),
                base_unit_cost=d["unit_cost"],
            )
            for d in cost_details
        ],
    )


async def _sale_import_context(
    db: AsyncSession, sales: list[Sale], *, source_entry_ids: set[int] | None = None,
    source_store_id: int | None = None,
) -> tuple[dict[int, dict], dict[int, str]]:
    """Resolve imported amounts and metadata from the requested source rows and store."""
    if not sales:
        return {}, {}

    sale_by_id = {sale.id: sale for sale in sales}
    source_filters = [SettlementEntry.id.in_(source_entry_ids)] if source_entry_ids is not None else []
    if source_store_id is not None:
        source_filters.append(settlement_store_id() == source_store_id)
    persisted_store_ids = {sale.store_id for sale in sales if sale.store_id is not None}
    store_by_sale: dict[int, str] = {}
    if persisted_store_ids:
        persisted_stores = dict(
            (
                await db.execute(
                    select(Store.id, Store.name).where(Store.id.in_(persisted_store_ids))
                )
            ).all()
        )
        store_by_sale = {
            sale.id: persisted_stores[sale.store_id]
            for sale in sales
            if sale.store_id in persisted_stores
        }
    context_rows = (
        await db.execute(
            select(
                SettlementEntryAllocation.settlement_entry_id,
                SettlementEntryAllocation.sale_id,
                SettlementEntryAllocation.product_id,
                SettlementEntryAllocation.quantity,
                SettlementEntry.platform_sku_id,
                SettlementEntry.order_id.label("source_fulfillment_order_id"),
                SalesImportBatch.file_type.label("source_file_type"),
                SettlementEntry.currency,
                SettlementEntry.exchange_rate_to_cny,
                SettlementEntry.exchange_rate_date,
                SettlementEntry.exchange_rate_source,
                SettlementEntry.settlement_total,
                SettlementEntry.net_product_sales,
                SettlementEntry.transaction_type,
                SettlementEntry.product_name,
                SettlementEntry.sku_name,
                SettlementEntry.raw_data["产品名"].as_string().label("display_product_name"),
                SettlementEntry.raw_data["订单ID/调整单ID"].as_string().label("source_order_no"),
                SettlementEntry.raw_data[SETTLEMENT_ONLY_KEY].as_string().label("settlement_only_reason"),
                SettlementEntry.quantity.label("source_quantity"),
            )
            .join(
                SettlementEntry,
                SettlementEntry.id == SettlementEntryAllocation.settlement_entry_id,
            )
            .outerjoin(SalesImportBatch, SalesImportBatch.id == SettlementEntry.import_batch_id)
            .where(SettlementEntryAllocation.sale_id.in_(sale_by_id), *source_filters)
        )
    ).all()

    # A bundle creates one Sale per component. Reconstruct each component's
    # share from the stored Sale values so old imports use the same source
    # amounts as new imports without changing their persisted cost history.
    rows_by_entry: dict[int, list] = {}
    for row in context_rows:
        if row.sale_id is not None:
            rows_by_entry.setdefault(row.settlement_entry_id, []).append(row)

    # 查询单个组件/页面时，仍以整个来源行的已保存组件计算份额，避免收入重复分配。
    share_rows = (await db.execute(select(
        SettlementEntryAllocation.settlement_entry_id, SettlementEntryAllocation.sale_id,
        SettlementEntryAllocation.quantity, Sale.selling_price, Sale.platform_fee, Sale.quantity.label("sale_quantity"))
        .join(Sale, Sale.id == SettlementEntryAllocation.sale_id)
        .where(SettlementEntryAllocation.settlement_entry_id.in_(rows_by_entry)))).all() if rows_by_entry else []
    all_shares = defaultdict(list)
    for row in share_rows:
        all_shares[row.settlement_entry_id].append(row)

    source_amounts_by_sale: dict[int, dict[str, Decimal]] = {}
    for entry_rows in rows_by_entry.values():
        first = entry_rows[0]
        sale_rows: dict[int, list] = {}
        for row in all_shares[first.settlement_entry_id]:
            sale_rows.setdefault(row.sale_id, []).append(row)
        sale_weights = {
            sale_id: rows[0].selling_price * rows[0].sale_quantity
            for sale_id, rows in sale_rows.items()
        }
        total_weight = sum(sale_weights.values(), Decimal("0"))
        if total_weight <= 0:
            # 零收入组合仍可能发生平台费用，沿用保存的费用份额，不能误改为按件平分。
            sale_weights = {sale_id: abs(rows[0].platform_fee) for sale_id, rows in sale_rows.items()}
            total_weight = sum(sale_weights.values(), Decimal("0"))
        if total_weight > 0:
            shares = {
                sale_id: weight / total_weight
                for sale_id, weight in sale_weights.items()
            }
        else:
            allocation_quantities = {
                sale_id: sum(max(row.quantity, 0) for row in rows)
                for sale_id, rows in sale_rows.items()
            }
            total_quantity = sum(allocation_quantities.values())
            if total_quantity > 0:
                shares = {
                    sale_id: Decimal(quantity) / Decimal(total_quantity)
                    for sale_id, quantity in allocation_quantities.items()
                }
            else:
                equal_share = Decimal("1") / Decimal(len(sale_rows))
                shares = {sale_id: equal_share for sale_id in sale_rows}

        net_product_sales, other_expense = settlement_amounts(
            first.net_product_sales or Decimal("0"), first.settlement_total or Decimal("0"), first.transaction_type)
        is_mxn = (first.currency or "").strip().upper() == "MXN"
        for sale_id, share in shares.items():
            if sale_id not in sale_by_id:
                continue
            amount = net_product_sales * share
            expense = other_expense * share
            context = source_amounts_by_sale.setdefault(
                sale_id,
                {
                    "source_net_product_sales": Decimal("0"),
                    "source_other_expense": Decimal("0"),
                    "source_compensation_income": Decimal("0"),
                    "source_row_net_product_sales": Decimal("0"),
                    "source_row_settlement_total": Decimal("0"),
                    "allocated_net_product_sales": Decimal("0"),
                    "allocated_settlement_total": Decimal("0"),
                },
            )
            context["source_net_product_sales"] += amount
            if is_mxn:
                context["source_net_product_sales_mxn"] = context.get("source_net_product_sales_mxn", Decimal(0)) + amount
            context["source_other_expense"] += expense
            if first.transaction_type in COMPENSATION_TRANSACTION_TYPES:
                context["source_compensation_income"] += amount
            # 来源整行用于与Excel核对；组合各组件重复展示，不能跨组件合计。
            context["source_row_net_product_sales"] += first.net_product_sales or Decimal(0)
            context["source_row_settlement_total"] += first.settlement_total or Decimal(0)
            context["allocated_net_product_sales"] += (first.net_product_sales or Decimal(0)) * share
            context["allocated_settlement_total"] += (first.settlement_total or Decimal(0)) * share

    import_context_by_sale = {}
    for row in context_rows:
        if row.sale_id is None:
            continue
        fulfilled = is_fulfillment_settlement(row.transaction_type, row.source_quantity,
            row.net_product_sales or Decimal(0), row.settlement_only_reason)
        if row.sale_id in import_context_by_sale:
            import_context_by_sale[row.sale_id]["is_fulfillment_order"] |= fulfilled
            continue
        import_context_by_sale[row.sale_id] = {
            "is_fulfillment_order": fulfilled,
            "currency": (row.currency or "CNY").upper(),
            "exchange_rate_to_cny": row.exchange_rate_to_cny,
            "exchange_rate_date": row.exchange_rate_date,
            "exchange_rate_source": row.exchange_rate_source,
            "source_sku_id": row.platform_sku_id or "-",
            "source_product_name": row.product_name or "-",
            "source_specification": row.sku_name,
            "display_product_name": _text_value(row.display_product_name),
            "source_order_no": _text_value(row.source_order_no),
            "source_fulfillment_order_id": row.source_fulfillment_order_id,
            "source_file_type": row.source_file_type,
            "source_quantity": row.source_quantity,
            "transaction_type": row.transaction_type or "订单",
            "source_type": "import",
            **source_amounts_by_sale.get(row.sale_id, {}),
        }

    # 兼容旧版只保存直接sale_id、尚未生成组件分摊的来源，不回填任何历史关系。
    direct_entries = (await db.execute(select(SettlementEntry, SalesImportBatch.file_type)
        .outerjoin(SalesImportBatch, SalesImportBatch.id == SettlementEntry.import_batch_id).where(
        SettlementEntry.sale_id.in_(sale_by_id),
        ~SettlementEntry.allocations.any(SettlementEntryAllocation.sale_id.is_not(None)), *source_filters)
        .order_by(SettlementEntry.id))).all()
    for entry, source_file_type in direct_entries:
        context = import_context_by_sale.setdefault(entry.sale_id, {
            "currency": (entry.currency or "CNY").upper(), "exchange_rate_to_cny": entry.exchange_rate_to_cny,
            "exchange_rate_date": entry.exchange_rate_date, "exchange_rate_source": entry.exchange_rate_source,
            "source_sku_id": entry.platform_sku_id or "-", "source_product_name": entry.product_name or "-",
            "source_specification": entry.sku_name,
            "display_product_name": _text_value((entry.raw_data or {}).get("产品名")),
            "source_order_no": _text_value((entry.raw_data or {}).get("订单ID/调整单ID")),
            "source_fulfillment_order_id": entry.order_id,
            "source_file_type": source_file_type,
            "source_quantity": entry.quantity, "transaction_type": entry.transaction_type or "订单", "source_type": "import",
            "source_net_product_sales": Decimal(0), "source_other_expense": Decimal(0),
            "source_compensation_income": Decimal(0),
            "source_row_net_product_sales": Decimal(0), "source_row_settlement_total": Decimal(0),
            "allocated_net_product_sales": Decimal(0), "allocated_settlement_total": Decimal(0),
            "is_fulfillment_order": False})
        context["is_fulfillment_order"] |= is_fulfillment_settlement(entry.transaction_type,
            entry.quantity, entry.net_product_sales or Decimal(0), (entry.raw_data or {}).get(SETTLEMENT_ONLY_KEY))
        revenue, expense = settlement_amounts(entry.net_product_sales or Decimal(0),
            entry.settlement_total or Decimal(0), entry.transaction_type)
        context["source_net_product_sales"] += revenue
        if (entry.currency or "").strip().upper() == "MXN":
            context["source_net_product_sales_mxn"] = context.get("source_net_product_sales_mxn", Decimal(0)) + revenue
        context["source_other_expense"] += expense
        if entry.transaction_type in COMPENSATION_TRANSACTION_TYPES:
            context["source_compensation_income"] += revenue
        context["source_row_net_product_sales"] += entry.net_product_sales or Decimal(0)
        context["source_row_settlement_total"] += entry.settlement_total or Decimal(0)
        context["allocated_net_product_sales"] += entry.net_product_sales or Decimal(0)
        context["allocated_settlement_total"] += entry.settlement_total or Decimal(0)

    # 旧文件未携带中文产品名时，展示实际已扣库的本地组件；不重建来源或改写历史关联。
    legacy_products = {sale.product_id for sale in sales
                       if (context := import_context_by_sale.get(sale.id)) and not context.get("display_product_name")}
    local_names = dict((await db.execute(select(Product.id, Product.name).where(
        Product.id.in_(legacy_products)))).all()) if legacy_products else {}
    for sale in sales:
        context = import_context_by_sale.get(sale.id)
        if context and not context.get("display_product_name"):
            context["display_product_name"] = local_names.get(sale.product_id)

    platform_sku_ids = {row.platform_sku_id for row in context_rows if row.platform_sku_id}
    product_ids = {row.product_id for row in context_rows if row.product_id is not None}
    if not platform_sku_ids or not product_ids:
        return import_context_by_sale, store_by_sale

    mappings = (
        await db.execute(
            select(StoreProduct, Store)
            .join(Store, Store.id == StoreProduct.store_id)
            .where(
                StoreProduct.product_id.in_(product_ids),
                StoreProduct.is_active.is_(True),
            )
        )
    ).all()
    inferred_stores_by_sale: dict[int, set[str]] = {}
    for row in context_rows:
        if row.sale_id is None or not row.platform_sku_id:
            continue
        sale_date = sale_by_id[row.sale_id].sold_at.date()
        lookup = _lookup_key(row.platform_sku_id)
        for mapping, store in mappings:
            if mapping.product_id != row.product_id or not _mapping_is_effective(mapping, sale_date):
                continue
            if lookup not in {
                _lookup_key(mapping.platform_sku_id),
                _lookup_key(mapping.store_sku),
            }:
                continue
            inferred_stores_by_sale.setdefault(row.sale_id, set()).add(store.name)
    for sale_id, values in inferred_stores_by_sale.items():
        if sale_id not in store_by_sale and len(values) == 1:
            store_by_sale[sale_id] = next(iter(values))
    return import_context_by_sale, store_by_sale


async def _sale_reporting_context(db, sales, *, source_entry_ids=None, source_store_id=None):
    contexts, stores = await _sale_import_context(
        db, sales, source_entry_ids=source_entry_ids, source_store_id=source_store_id,
    )
    return await sale_report_contexts(db, sales, contexts), stores


async def _sales_financial_events(db, *args, **kwargs):
    return await report_financial_events(db, await unlinked_settlement_events(db, *args, **kwargs))


@router.post("", response_model=SaleResponse)
async def create_sale(
    data: SaleCreate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(RequireOperator),
):
    """记录销售 - admin和operator可操作"""
    order_no = data.order_no.strip()
    if not order_no:
        raise HTTPException(status_code=400, detail="订单号不能为空")
    if await db.scalar(select(Sale.id).where(Sale.order_no == order_no).limit(1)):
        raise HTTPException(status_code=400, detail="订单号已存在")

    store_id = data.store_id
    if user.role != "admin":
        if user.store_id is None:
            raise HTTPException(status_code=400, detail="当前账号未绑定店铺，请联系管理员")
        if store_id is not None and store_id != user.store_id:
            raise HTTPException(status_code=403, detail="只能录入当前账号绑定店铺的销售")
        store_id = user.store_id
    if store_id is None:
        raise HTTPException(status_code=400, detail="请选择店铺")
    store = await db.get(Store, store_id)
    if not store or not store.is_active:
        raise HTTPException(status_code=400, detail="所选店铺不存在或已停用")

    try:
        sale, cost_details = await fifo_sell(
            db=db,
            product_id=data.product_id,
            order_no=order_no,
            quantity=data.quantity,
            selling_price=data.selling_price,
            platform_fee=data.platform_fee,
            sold_at=data.sold_at,
            user_id=user.id,
            store_id=store_id,
        )
    except InsufficientStockError as e:
        await db.rollback()
        raise HTTPException(status_code=400, detail=str(e))
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail="订单已存在或销售数据冲突，请刷新后重试")

    response = _build_sale_response(sale, cost_details, cost_context=(await sale_cost_context(db, [sale])).get(sale.id))
    await attach_sale_impairment(db, [response])
    await _attach_sale_product_identity(db, [response])
    return response


@router.post("/manual-settlements", response_model=SaleResponse)
async def create_manual_settlement(data: ManualSettlementCreate, db: AsyncSession = Depends(get_db),
                                   user: User = Depends(RequireOperator)):
    """独立人民币结算补录；不创建Sale/分摊，不扣库存，不生成成本。"""
    store = await _resolve_import_store(db, user, data.store_id)
    # 回滚会使ORM实例过期；并发重试分支只使用提前保存的值，避免隐式异步IO。
    resolved_store_id, resolved_store_name = store.id, store.name
    source_key = f"manual:{resolved_store_id}:{data.request_key}"
    normalized = data.model_dump(mode="json", exclude={"request_key", "store_id"})
    for key in ("net_product_sales", "settlement_total"):
        normalized[key] = format(getattr(data, key).normalize(), "f")
    fingerprint = hashlib.sha256(json.dumps(normalized, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

    async def existing_response(entry):
        if (entry.raw_data or {}).get("_manual_fingerprint") != fingerprint:
            raise HTTPException(409, detail={"code": "manual_settlement_conflict", "message": "补录请求标识已被其他内容使用，请刷新后重试。"})
        events = await _sales_financial_events(db, {resolved_store_id}, None, None, entry_ids={entry.id})
        if not events:
            raise HTTPException(409, detail={"code": "manual_settlement_unavailable", "message": "原补录记录已不可用，请核对后重新补录。"})
        return _financial_event_response(events[0], resolved_store_name)

    existing = (await db.execute(select(SettlementEntry).where(SettlementEntry.source_key == source_key))).scalar_one_or_none()
    if existing:
        return await existing_response(existing)
    batch = SalesImportBatch(user_id=user.id, store_id=resolved_store_id, file_name="手工结算补录", file_type="manual_settlement",
        total_rows=1, settlement_rows=1, sales_created=0, skipped_duplicates=0, pending_confirmation=0, status="completed")
    db.add(batch)
    try:
        await db.flush()
        occurred = datetime.combine(data.occurred_on, time(23, 59, 59))
        entry = SettlementEntry(source_key=source_key, source_file="手工结算补录", source_row_number=1,
            order_id=data.order_no, platform_sku_id=data.sku_id, product_name=data.product_name,
            transaction_type=data.transaction_type, quantity=data.quantity, store_id=resolved_store_id, import_batch_id=batch.id,
            product_id=None, sale_id=None, mapping_status="confirmed", currency="CNY", exchange_rate_to_cny=Decimal(1),
            exchange_rate_date=data.occurred_on, exchange_rate_source="CNY", settlement_date=occurred,
            net_product_sales=data.net_product_sales, settlement_total=data.settlement_total,
            raw_data={**normalized, "_manual_settlement": True, "_manual_fingerprint": fingerprint,
                      SETTLEMENT_ONLY_KEY: "amount_adjustment"})
        db.add(entry)
        await db.flush()
        await db.refresh(entry)
        response = await existing_response(entry)
        await db.commit()
        return response
    except IntegrityError:
        await db.rollback()
        existing = (await db.execute(select(SettlementEntry).where(SettlementEntry.source_key == source_key))).scalar_one_or_none()
        if existing:
            return await existing_response(existing)
        raise HTTPException(409, detail={"code": "manual_settlement_conflict", "message": "补录记录冲突，请刷新后重试。"})
    except HTTPException:
        await db.rollback()
        raise


@router.get("/pending-confirmations", response_model=PendingConfirmationPageResponse)
async def list_pending_confirmations(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(RequireAnyRole),
    reason: Annotated[PendingReasonCode | None, Query()] = None,
    keyword: Annotated[str | None, Query(max_length=255)] = None,
):
    """列出订单详情导入中尚未匹配本地商品的结算行。"""
    base_filter = pending_conditions(user, reason, keyword)
    counts = (await db.execute(select(reason_expression(), func.count()).select_from(SettlementEntry)
        .where(*pending_conditions(user, keyword=keyword)).group_by(reason_expression()))).all()
    total = (await db.execute(
        select(func.count()).select_from(SettlementEntry).where(*base_filter)
    )).scalar_one()
    page = min(page, max(1, (total + page_size - 1) // page_size))
    result = await db.execute(
        select(SettlementEntry).options(selectinload(SettlementEntry.store))
        .where(*base_filter)
        .order_by(SettlementEntry.imported_at.desc(), SettlementEntry.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    entries = result.scalars().all()
    mappings = await sales_mapping.load_mappings(db, {entry.store_id for entry in entries if entry.store_id is not None}) if entries else []
    mapping_keys = {entry.id: sales_mapping.source_identity(entry.raw_data or {}) for entry in entries}
    component_ids = {part["product_id"] for entry in entries for part in saved_components(entry)}
    component_products = {p.id: p for p in (await db.execute(select(Product).where(
        Product.id.in_(component_ids)))).scalars().all()} if component_ids else {}
    items = [
        PendingConfirmationResponse(
            id=entry.id,
            source_file=entry.source_file,
            source_sheet=entry.source_sheet,
            source_row_number=entry.source_row_number,
            order_id=entry.order_id,
            platform_sku_id=entry.platform_sku_id,
            mapping_status=entry.mapping_status,
            mapping_error=_pending_confirmation_reason(entry),
            reason_code=reason_code(entry.mapping_error),
            confirmed_components=[{**part,
                "sku": product.sku if (product := component_products.get(part["product_id"])) else None,
                "name": product.name if product else None,
                "specification": product.specification if product else None,
            } for part in saved_components(entry)],
            store_name=entry.store.name if entry.store else None,
            settlement_date=entry.settlement_date,
            order_created_at=entry.order_created_at,
            quantity=entry.quantity,
            product_name=entry.product_name,
            sku_name=entry.sku_name,
            requested_local_specification=source_local_specification(entry.raw_data or {}) or None,
            mapping_identity={k: v for k, v in mapping_keys[entry.id].items() if k != "hash"} if mapping_keys[entry.id] else None,
            latest_mapping_version_id=max((m.id for m in sales_mapping.versions(mappings, entry.store_id, mapping_keys[entry.id])), default=None)
                if mapping_keys[entry.id] else None,
            settlement_total=entry.settlement_total,
            transaction_type=entry.transaction_type,
            currency=entry.currency,
            other_expense=_other_expense_from_row(
                entry.net_product_sales or Decimal("0"),
                entry.settlement_total or Decimal("0"),
                entry.transaction_type,
            ),
            imported_at=entry.imported_at,
        )
        for entry in entries
    ]
    return PendingConfirmationPageResponse(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        reason_counts={**dict.fromkeys(REASON_CODES, 0), **dict(counts)},
    )


@router.post("/pending-confirmations/retry", response_model=PendingRetryResponse)
async def retry_pending_confirmations(data: PendingRetryRequest, db: AsyncSession = Depends(get_db),
                                      user: User = Depends(RequireOperator)):
    try:
        return await retry_pending(db, user, data)
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, detail={"code": "pending_retry_conflict",
            "message": "销售来源发生并发冲突，本次未保存，请刷新后核对再重试。"}) from exc
    except Exception:
        await db.rollback()
        raise


@router.post("/pending-confirmations/preview")
async def preview_pending_confirmations(data: PendingRetryRequest, db: AsyncSession = Depends(get_db),
    user: User = Depends(RequireOperator)):
    try:
        return await retry_pending(db, user, data, preview=True)
    finally:
        await db.rollback()


def _group_pending_confirmations(entries):
    grouped = {}
    for entry in entries:
        sku_id = (entry.platform_sku_id or "").strip()
        reason = _pending_confirmation_reason(entry).strip()
        key = (sku_id, reason)
        item = grouped.setdefault(key, {
            "platform_sku_id": sku_id,
            "mapping_error": reason,
            "quantity": 0,
            "record_count": 0,
            "product_names": set(),
            "sku_names": set(),
            "local_specifications": set(),
            "store_names": set(),
            "source_files": set(),
            "transaction_types": set(),
            "currencies": set(),
            "other_expense": Decimal("0"),
        })
        item["quantity"] += entry.quantity or 0
        item["record_count"] += 1
        if entry.product_name:
            item["product_names"].add(entry.product_name.strip())
        if entry.sku_name:
            item["sku_names"].add(entry.sku_name.strip())
        if specification := source_local_specification(getattr(entry, "raw_data", None) or {}):
            item["local_specifications"].add(specification)
        store_name = entry.store.name.strip() if entry.store and entry.store.name else ""
        item["store_names"].add(store_name or "未关联店铺")
        if entry.source_file:
            item["source_files"].add(entry.source_file.strip())
        if entry.transaction_type:
            item["transaction_types"].add(entry.transaction_type.strip())
        if entry.currency:
            item["currencies"].add(entry.currency.strip())
        item["other_expense"] += _other_expense_from_row(
            entry.net_product_sales or Decimal("0"),
            entry.settlement_total or Decimal("0"),
            entry.transaction_type,
        )

    rows = []
    for item in grouped.values():
        rows.append({
            **{key: value for key, value in item.items() if not isinstance(value, set)},
            "product_names": "、".join(sorted(item["product_names"])),
            "sku_names": "、".join(sorted(item["sku_names"])),
            "local_specifications": "、".join(sorted(item["local_specifications"])),
            "store_names": "、".join(sorted(item["store_names"])),
            "source_files": "、".join(sorted(item["source_files"])),
            "transaction_types": "、".join(sorted(item["transaction_types"])),
            "currencies": "、".join(sorted(item["currencies"])),
        })
    return sorted(rows, key=lambda row: (row["platform_sku_id"], row["mapping_error"]))


@router.get("/pending-confirmations/export")
async def export_pending_confirmations(
    db: AsyncSession = Depends(get_db),
    user: User = Depends(RequireAnyRole),
    reason: Annotated[PendingReasonCode | None, Query()] = None,
    keyword: Annotated[str | None, Query(max_length=255)] = None,
):
    """导出全部待确认记录，并按 SKU ID 和待确认原因合并。"""
    conditions = pending_conditions(user, reason, keyword)
    result = await db.execute(
        select(SettlementEntry).options(selectinload(SettlementEntry.store)).where(*conditions)
    )
    rows = _group_pending_confirmations(result.scalars().all())

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "待确认汇总"
    headers = ["SKU ID", "待确认原因", "交易类型", "合计数量", "其他费用（原币）", "货币", "记录数", "商品名称", "SKU 名称", "涉及店铺", "来源文件", "原因分类", "导入指定规格/型号"]
    sheet.append(headers)
    for row in rows:
        sheet.append([specification_export_text(value) if isinstance(value, str) else value for value in (
            row["platform_sku_id"], row["mapping_error"], row["transaction_types"], row["quantity"],
            row["other_expense"], row["currencies"], row["record_count"], row["product_names"],
            row["sku_names"], row["store_names"], row["source_files"],
            REASON_LABELS[reason_code(row["mapping_error"])],
            row["local_specifications"],
        )])

    header_fill = PatternFill("solid", fgColor="1F4E78")
    for cell in sheet[1]:
        cell.font = Font(color="FFFFFF", bold=True)
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center")
    widths = (20, 42, 16, 12, 18, 10, 10, 32, 32, 24, 40, 28, 30)
    for index, width in enumerate(widths, 1):
        sheet.column_dimensions[chr(64 + index)].width = width
    for row in sheet.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)
            if isinstance(cell.value, str):
                cell.data_type = "s"
        row[4].number_format = "0.00"
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions

    output = io.BytesIO()
    workbook.save(output)
    output.seek(0)
    filename = f"pending_confirmations_{date.today():%Y%m%d}.xlsx"
    return StreamingResponse(
        output,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _sale_filter_values(
    product_id: int | None,
    keyword: str | None,
    month: str | None,
    user: User,
    *, store_id: int | None = None,
):
    conditions = [inventory_sales_condition()]
    normalized_keyword = keyword.strip() if keyword and keyword.strip() else None
    if product_id:
        conditions.append(Sale.product_id == product_id)
    if normalized_keyword:
        pattern = f"%{normalized_keyword}%"
        source_matches = or_(SettlementEntry.platform_sku_id.ilike(pattern),
                            SettlementEntry.order_id.ilike(pattern),
                            SettlementEntry.raw_data["订单ID/调整单ID"].as_string().ilike(pattern),
                            SettlementEntry.product_name.ilike(pattern),
                            SettlementEntry.raw_data["产品名"].as_string().ilike(pattern),
                            SettlementEntry.transaction_type.ilike(pattern))
        source_store_id = _sales_read_store_id(user, store_id)
        if source_store_id is not None:
            source_matches = and_(source_matches, settlement_store_id() == source_store_id)
        conditions.append(
            or_(Product.name.ilike(pattern), Product.sku.ilike(pattern), Sale.order_no.ilike(pattern),
                Sale.id.in_(select(SettlementEntry.sale_id).where(source_matches)),
                Sale.id.in_(select(SettlementEntryAllocation.sale_id).join(SettlementEntry,
                    SettlementEntry.id == SettlementEntryAllocation.settlement_entry_id).where(source_matches)))
        )
    if month:
        try:
            month_start = datetime.strptime(month, "%Y-%m")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="月份格式必须为 YYYY-MM") from exc
        next_month = datetime(
            month_start.year + (1 if month_start.month == 12 else 0),
            1 if month_start.month == 12 else month_start.month + 1,
            1,
        )
        conditions.extend((Sale.sold_at >= month_start, Sale.sold_at < next_month))
    store_scope = _sale_store_scope(user, store_id)
    if store_scope is not None:
        conditions.append(store_scope)
    return conditions, normalized_keyword


async def _filtered_sales(
    db: AsyncSession,
    product_id: int | None,
    keyword: str | None,
    month: str | None,
    user: User,
    *, include_cost_details: bool = False, store_id: int | None = None,
) -> list[Sale]:
    conditions, normalized_keyword = _sale_filter_values(product_id, keyword, month, user, store_id=store_id)
    stmt = select(Sale)
    if include_cost_details:
        stmt = stmt.options(selectinload(Sale.cost_details))
    if normalized_keyword:
        stmt = stmt.join(Product)
    stmt = stmt.where(*conditions).order_by(Sale.sold_at.desc(), Sale.id.desc())
    return list((await db.execute(stmt)).scalars().all())


def _monthly_sales_summary(
    sales: list[Sale],
    import_context_by_sale: dict[int, dict],
    financial_events=(),
    cost_contexts=None,
) -> list[MonthlySalesSummaryResponse]:
    grouped: dict[str, dict] = {}
    def add_amounts(group, revenue, expense, cost, provisional, *, revenue_mxn=None):
        if revenue_mxn is not None:
            group["sales_revenue_mxn"] = group.get("sales_revenue_mxn", Decimal(0)) + revenue_mxn
        group["fx_provisional_count"] = group.get("fx_provisional_count", 0) + int(provisional)
        if revenue is None or expense is None:
            group["fx_missing_count"] += 1
        profit = None if revenue is None or expense is None else revenue - expense - cost
        for key, value in (("sales_revenue_cny", revenue), ("platform_fee_cny", expense), ("gross_profit_cny", profit)):
            group[key] = None if group[key] is None or value is None else group[key] + value

    for sale in sales:
        month = sale.sold_at.strftime("%Y-%m")
        group = grouped.setdefault(
            month,
            {
                "sales_count": 0,
                "sold_quantity": 0,
                "sales_revenue_cny": Decimal("0"),
                "sales_cost_cny": Decimal("0"),
                "platform_fee_cny": Decimal("0"),
                "gross_profit_cny": Decimal("0"),
                "fx_missing_count": 0,
                "cost_review_count": 0,
            },
        )
        income_only = (cost_contexts or {}).get(sale.id, {}).get("income_only", False)
        group["sales_count"] += 1
        group["sold_quantity"] += sale.quantity
        cost = Decimal(0) if income_only else sale.total_cost + (cost_contexts or {}).get(sale.id, {}).get("adjustment", Decimal(0))
        group["sales_cost_cny"] += cost
        if (cost_contexts or {}).get(sale.id, {}).get("cost_status") == "needs_review":
            group["cost_review_count"] += 1

        context = import_context_by_sale.get(sale.id, {})
        currency = (context.get("currency") or "CNY").upper()
        rate = valid_rate(currency, context.get("exchange_rate_to_cny", Decimal("1")))
        source_net_product_sales = context.get(
            "source_net_product_sales", sale.selling_price * sale.quantity
        )
        source_other_expense = context.get("source_other_expense", sale.platform_fee)
        revenue_cny = convert_report_amount(source_net_product_sales, {"rate_to_cny": rate})
        platform_fee_cny = convert_report_amount(source_other_expense, {"rate_to_cny": rate})
        add_amounts(group, revenue_cny, platform_fee_cny, cost, context.get("exchange_rate_is_provisional", False),
                    revenue_mxn=context.get("source_net_product_sales_mxn"))

    summary = []
    for event in financial_events:
        month = event.occurred_at.strftime("%Y-%m")
        group = grouped.setdefault(month, {
            "sales_count": 0, "sold_quantity": 0, "sales_revenue_cny": Decimal(0),
            "sales_cost_cny": Decimal(0), "platform_fee_cny": Decimal(0),
            "gross_profit_cny": Decimal(0), "fx_missing_count": 0,
            "cost_review_count": 0,
        })
        group["settlement_event_count"] = group.get("settlement_event_count", 0) + 1
        revenue_mxn = event.original_revenue if (event.currency or "").strip().upper() == "MXN" else None
        add_amounts(group, event.revenue, event.expense, Decimal(0), (event.report_rate or {}).get("is_provisional", False),
                    revenue_mxn=revenue_mxn)
    for month in sorted(grouped, reverse=True):
        values = grouped[month]
        if values["fx_missing_count"] or values["cost_review_count"]:
            values["gross_profit_cny"] = None
        summary.append(MonthlySalesSummaryResponse(month=month, exchange_rate_policy=SALES_RATE_POLICY, **values))
    return summary


@router.get("/monthly-summary", response_model=list[MonthlySalesSummaryResponse])
async def monthly_sales_summary(
    product_id: int | None = None,
    keyword: str | None = Query(default=None, max_length=255),
    month: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}$"),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(RequireAnyRole),
    store_id: Annotated[int | None, Query(gt=0)] = None,
):
    """按月份汇总人民币核算金额和墨西哥比索原币收入。"""
    scoped_store_id = _sales_read_store_id(user, store_id)
    sales = await _filtered_sales(db, product_id, keyword, month, user, store_id=store_id)
    import_context_by_sale, _ = await _sale_reporting_context(db, sales, source_store_id=scoped_store_id)
    start = datetime.strptime(month, "%Y-%m").date() if month else None
    end = (start.replace(year=start.year + 1, month=1) if start.month == 12
           else start.replace(month=start.month + 1)) if start else None
    events = await _sales_financial_events(
        db, {scoped_store_id} if scoped_store_id is not None else None, start, end,
        product_id=product_id, keyword=keyword.strip() if keyword else None,
    )
    costs = await sale_cost_context(db, sales, source_store_id=scoped_store_id)
    return _monthly_sales_summary(sales, import_context_by_sale, events, costs)


async def _attach_sale_product_identity(db, rows):
    """Read the linked local variant in one query; never infer an unlinked product."""
    ids = {row.product_id for row in rows if row.product_id is not None}
    products = {p.id: p for p in (await db.execute(select(
        Product.id, Product.sku, Product.name, Product.specification).where(Product.id.in_(ids)))).all()} if ids else {}
    for row in rows:
        if product := products.get(row.product_id):
            row.local_sku = product.sku
            row.local_product_name = product.name
            row.local_specification = product.specification


async def _sale_response_rows(db, sales, *, cost_contexts=None, source_entry_ids=None, source_store_id=None):
    import_context_by_sale, store_by_sale = await _sale_reporting_context(
        db, sales, source_entry_ids=source_entry_ids, source_store_id=source_store_id,
    )

    batch_ids = {detail.batch_id for sale in sales for detail in sale.cost_details}
    batch_map = {}
    if batch_ids:
        batches_result = await db.execute(
            select(InventoryBatch.id, InventoryBatch.batch_no).where(InventoryBatch.id.in_(batch_ids))
        )
        batch_map = dict(batches_result.all())

    cost_contexts = cost_contexts if cost_contexts is not None else await sale_cost_context(
        db, sales, source_entry_ids=source_entry_ids, source_store_id=source_store_id)

    response = []
    for sale in sales:
        details = []
        for cd in sale.cost_details:
            details.append({
                "batch_id": cd.batch_id,
                "batch_no": batch_map.get(cd.batch_id, "未知"),
                "quantity": cd.quantity,
                "unit_cost": cd.unit_cost,
            })
        import_context = import_context_by_sale.get(sale.id, {})
        response.append(_build_sale_response(
            sale,
            details,
            currency=import_context.get("currency", "CNY"),
            store_name=store_by_sale.get(sale.id),
            exchange_rate_to_cny=import_context.get("exchange_rate_to_cny", Decimal("1")),
            exchange_rate_date=import_context.get("exchange_rate_date"),
            exchange_rate_source=import_context.get("exchange_rate_source", "CNY"),
            source_net_product_sales=import_context.get("source_net_product_sales"),
            source_other_expense=import_context.get("source_other_expense"),
            cost_context=cost_contexts.get(sale.id),
            source_context=import_context,
        ))
    await _attach_sale_product_identity(db, response)
    return response


def _financial_event_response(event, store_name, local_product_name=None):
    return SaleResponse(
        **({key: value for key, value in sale_rate_fields(event.report_rate).items() if key not in {"exchange_rate_to_cny", "exchange_rate_date", "exchange_rate_source"}} if event.report_rate else {}),
        id=-event.entry_id, product_id=event.product_id, order_no=event.order_no, display_order_no=event.order_no,
        quantity=0, selling_price=event.original_revenue, total_cost=Decimal(0),
        purchase_cost_cny=Decimal(0), head_shipping_cost_cny=Decimal(0),
        last_mile_cost_cny=Decimal(0), other_cost_cny=Decimal(0),
        order_total_cost_cny=Decimal(0), impairment_cny=Decimal(0),
        platform_fee=event.original_expense, profit=event.original_revenue-event.original_expense,
        currency=event.currency, exchange_rate_to_cny=event.rate,
        source_row_net_product_sales=event.source_row_net_product_sales,
        source_row_settlement_total=event.source_amount,
        allocated_net_product_sales=event.source_row_net_product_sales,
        allocated_settlement_total=event.source_amount,
        exchange_rate_date=event.rate_date, exchange_rate_source=event.rate_source,
        selling_price_cny=None if event.income_only else event.revenue, sales_revenue_cny=event.revenue,
        platform_fee_cny=event.expense,
        profit_cny=event.revenue-event.expense if event.revenue is not None and event.expense is not None else None,
        store_name=store_name, sold_at=event.occurred_at,
        created_at=event.created_at or event.occurred_at,
        business_kind="settlement",
        income_only=event.income_only,
        record_type="compensation_income" if event.transaction_type in COMPENSATION_TRANSACTION_TYPES else "manual_settlement" if event.source_type == "manual_settlement" else "settlement_adjustment",
        display_sku=event.platform_sku_id or "-",
        display_name=event.display_product_name or local_product_name or event.product_name or "-",
        source_sku_id=event.platform_sku_id or "-", source_product_name=event.product_name or "-",
        source_specification=event.source_specification,
        source_quantity=event.quantity, transaction_type=event.transaction_type, source_type=event.source_type,
    )


@router.get("", response_model=list[SaleResponse] | SalePageResponse)
async def list_sales(
    product_id: int | None = None,
    keyword: str | None = Query(default=None, max_length=255),
    month: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}$"),
    page: int | None = Query(default=None, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(RequireAnyRole),
    store_id: Annotated[int | None, Query(gt=0)] = None,
):
    """列出销售，支持按月份、商品名称或 SKU 筛选。"""
    requested_page = page
    scoped_store_id = _sales_read_store_id(user, store_id)
    conditions, normalized_keyword = _sale_filter_values(product_id, keyword, month, user, store_id=store_id)
    stmt = select(Sale).options(selectinload(Sale.cost_details))
    count_stmt = select(func.count()).select_from(Sale)
    if normalized_keyword:
        stmt = stmt.join(Product)
        count_stmt = count_stmt.join(Product)
    stmt = stmt.where(*conditions).order_by(Sale.sold_at.desc(), Sale.id.desc())
    count_stmt = count_stmt.where(*conditions)
    if page is not None:
        total = (await db.execute(count_stmt)).scalar_one()
        page = min(page, max(1, (total + page_size - 1) // page_size))
        stmt = stmt.offset((page - 1) * page_size).limit(page_size)
    result = await db.execute(stmt)
    sales = result.scalars().all()
    response = await _sale_response_rows(db, sales, source_store_id=scoped_store_id)
    start_date = datetime.strptime(month, "%Y-%m").date() if month else None
    end_date = (start_date.replace(year=start_date.year + 1, month=1) if start_date.month == 12
                else start_date.replace(month=start_date.month + 1)) if start_date else None
    events = await _sales_financial_events(
        db, {scoped_store_id} if scoped_store_id is not None else None, start_date, end_date,
        product_id=product_id, keyword=normalized_keyword,
    )
    if events:
        stores = dict((await db.execute(select(Store.id, Store.name).where(
            Store.id.in_({event.store_id for event in events if event.store_id is not None})
        ))).all())
        event_product_ids = {event.product_id for event in events
                             if event.product_id is not None and not event.display_product_name}
        event_product_names = dict((await db.execute(select(Product.id, Product.name).where(
            Product.id.in_(event_product_ids)))).all()) if event_product_ids else {}
        event_responses = [_financial_event_response(event, stores.get(event.store_id),
                            event_product_names.get(event.product_id)) for event in events]
        await _attach_sale_product_identity(db, event_responses)
        if page is not None:
            # 先合并全部记录再分页，费用/退款不能造成丢行、重复页或缺失成本明细。
            all_sales = await _filtered_sales(db, product_id, keyword, month, user,
                                             include_cost_details=True, store_id=store_id)
            response = await _sale_response_rows(db, all_sales, source_store_id=scoped_store_id)
        combined = sorted([*response, *event_responses], key=lambda item: (item.sold_at, item.id), reverse=True)
        if page is None:
            response = combined
        else:
            total = len(combined)
            page = min(requested_page, max(1, (total + page_size - 1) // page_size))
            response = combined[(page-1)*page_size:page*page_size]
    if user.role == "admin" and store_id is not None and response:
        # 历史销售按创建人归属筛选时，台账的店铺列也使用已确认的筛选范围。
        store_name = await db.scalar(select(Store.name).where(Store.id == store_id))
        for item in response:
            item.store_name = store_name
    await attach_sale_impairment(db, response)
    if page is None:
        return response
    return SalePageResponse(items=response, total=total, page=page, page_size=page_size)


async def _order_cost_data(
    db, seeds, user, *, max_rows=MAX_EXPORT_ROWS, include_details=False, source_entry_ids=None, store_id=None,
):
    """按授权店铺+订单读取完整出库明细；不沿用商品、月份或页面筛选。"""
    if not seeds:
        return {}, {}, {}, {}
    scope = _sale_store_scope(user, store_id)
    owner = aliased(User)
    store = func.coalesce(Sale.store_id, owner.store_id)
    filters = [inventory_sales_condition(), Sale.id.in_({sale.id for sale in seeds})]
    if scope is not None:
        filters.append(scope)
    scoped = (await db.execute(select(Sale, store).outerjoin(owner, owner.id == Sale.user_id)
        .where(*filters))).all()
    keys = {sale.id: (sid, sale.order_no) if sid is not None else (None, sale.order_no, sale.id)
            for sale, sid in scoped}
    grouped_keys = list(dict.fromkeys(key for key in keys.values() if key[0] is not None))
    all_sales = {sale.id: sale for sale, sid in scoped if sid is None}
    for offset in range(0, len(grouped_keys), 500):
        shops = defaultdict(list)
        for sid, number in grouped_keys[offset:offset + 500]:
            shops[sid].append(number)
        conditions = [inventory_sales_condition(), or_(*(and_(store == sid, Sale.order_no.in_(numbers)) for sid, numbers in shops.items()))]
        if scope is not None:
            conditions.append(scope)
        rows = (await db.execute(select(Sale, store).outerjoin(owner, owner.id == Sale.user_id)
            .options(selectinload(Sale.cost_details)).where(*conditions)
            .order_by(Sale.id).limit(max_rows + 1))).all()
        all_sales.update({sale.id: sale for sale, _sid in rows})
        keys.update({sale.id: (sid, sale.order_no) for sale, sid in rows})
        if len(all_sales) > max_rows:
            raise HTTPException(422, detail={"code": "sales_order_too_large", "max_rows": max_rows,
                "message": "订单关联明细过多，请缩小导出范围或联系管理员核对。"})
    # 未知店铺只保留被选中的那一行，不将同号的未知历史来源强行并为整单。
    unknown = [sale for sale, sid in scoped if sid is None]
    if unknown:
        loaded = (await db.execute(select(Sale).options(selectinload(Sale.cost_details))
            .where(Sale.id.in_([sale.id for sale in unknown])))).scalars().all()
        all_sales.update({sale.id: sale for sale in loaded})
    values = list(all_sales.values())
    contexts = await sale_cost_context(db, values, include_details=include_details, source_entry_ids=source_entry_ids)
    responses = await _sale_response_rows(db, values, cost_contexts=contexts, source_entry_ids=source_entry_ids)
    impairment_details = await attach_sale_impairment(db, responses, include_details=include_details)
    products = {p.id: p for p in (await db.execute(select(Product).where(
        Product.id.in_({sale.product_id for sale in values})))).scalars().all()}
    store_ids = {key[0] for key in keys.values() if key[0] is not None}
    store_names = dict((await db.execute(select(Store.id, Store.name).where(
        Store.id.in_(store_ids)))).all()) if store_ids else {}
    by_id = {row.id: row for row in responses}
    groups = defaultdict(list)
    for sale in values:
        key = keys[sale.id]
        row = by_id[sale.id]
        # 整单名称与权限/分组采用同一店铺ID，不沿用商品映射推断的展示名称。
        row.store_name = store_names.get(key[0])
        product = products.get(sale.product_id)
        row.display_sku = product.sku if product else "-"
        row.display_name = product.name if product else "-"
        groups[key].append(row)
    summaries = {}
    for key, lines in groups.items():
        complete = key[0] is not None
        known_cost = complete and all(row.cost_status != "needs_review" for row in lines)
        known_impairment = complete and all(row.impairment_cny is not None for row in lines)
        display_numbers = {row.display_order_no or row.order_no for row in lines}
        summaries[key] = SalesOrderCostSummary(order_no=key[1], store_id=key[0], store_name=store_names.get(key[0]),
            display_order_no=next(iter(display_numbers)) if len(display_numbers) == 1 else key[1],
            line_count=len(lines), complete=complete,
            total_cost_cny=sum((row.order_total_cost_cny if row.order_total_cost_cny is not None else
                row.total_cost.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) for row in lines), Decimal(0)) if known_cost else None,
            impairment_cny=sum((row.impairment_cny for row in lines), Decimal(0)) if known_impairment else None,
            review_reason=("店铺归属缺失，不能确认整单范围。" if not complete else
                "订单含待核对成本或跌价明细。" if not known_cost or not known_impairment else None))
    return {sale_id: summaries[key] for sale_id, key in keys.items()}, groups, contexts, impairment_details or {}


@router.get("/{sale_id}/cost-breakdown", response_model=SaleCostExplanationResponse)
async def sale_cost_breakdown(sale_id: int, db: AsyncSession = Depends(get_db), user: User = Depends(RequireAnyRole)):
    conditions = [inventory_sales_condition(), Sale.id == sale_id]
    scope = _sale_store_scope(user)
    if scope is not None:
        conditions.append(scope)
    sale = (await db.execute(select(Sale).where(*conditions))).scalar_one_or_none()
    if sale is None:
        raise HTTPException(404, detail={"code": "sale_cost_not_found", "message": "没有可查看的销售出库明细。"})
    summaries, groups, contexts, impairment = await _order_cost_data(db, [sale], user, max_rows=1000, include_details=True)
    summary = summaries[sale.id]
    lines = next(lines for lines in groups.values() if any(row.id == sale.id for row in lines))
    row = next(row for row in lines if row.id == sale.id)
    return SaleCostExplanationResponse(sale=row, sku=row.display_sku or "-", product_name=row.display_name or "-",
        order_summary=summary, order_lines=lines, cost_batches=contexts[sale.id]["batch_lines"],
        impairment_batches=impairment.get(sale.id, []))


@router.get("/export")
async def export_sales_records(
    product_id: int | None = Query(default=None, gt=0),
    keyword: str | None = Query(default=None, max_length=255),
    month: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}$"),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(RequireAnyRole),
    store_id: Annotated[int | None, Query(gt=0)] = None,
):
    scoped_store_id = _sales_read_store_id(user, store_id)
    conditions, normalized_keyword = _sale_filter_values(product_id, keyword, month, user, store_id=store_id)
    count_stmt = select(func.count()).select_from(Sale)
    if normalized_keyword:
        count_stmt = count_stmt.join(Product)
    sales_count = await db.scalar(count_stmt.where(*conditions))
    start = datetime.strptime(month, "%Y-%m").date() if month else None
    end = (start.replace(year=start.year + 1, month=1) if start.month == 12
           else start.replace(month=start.month + 1)) if start else None
    event_count = await count_unlinked_settlement_events(
        db, {scoped_store_id} if scoped_store_id is not None else None, start, end,
        product_id=product_id, keyword=normalized_keyword,
    )
    total = sales_count + event_count
    if total > MAX_EXPORT_ROWS:
        raise HTTPException(422, detail={"code": "sales_export_too_large", "max_rows": MAX_EXPORT_ROWS,
            "message": f"单次最多导出{MAX_EXPORT_ROWS}条记录，请缩小月份或商品范围。"})
    # 保留列表原有筛选和金额口径；另补同范围待确认来源并展开完整组件。
    items = await list_sales(product_id, normalized_keyword, month, None, 100, db, user, store_id=store_id)
    return await _build_sales_export(
        db, user, items, month=month, keyword=normalized_keyword, product_id=product_id, store_id=store_id,
    )


@router.get("/imports/{import_batch_id}/export")
async def export_sales_import(
    import_batch_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(RequireAnyRole),
):
    conditions = [SalesImportBatch.id == import_batch_id]
    if user.role != "admin":
        conditions.append(SalesImportBatch.store_id == _require_bound_store(user))
    batch = (await db.execute(select(SalesImportBatch).where(*conditions))).scalar_one_or_none()
    if batch is None:
        raise HTTPException(404, detail={"code": "sales_export_batch_not_found", "message": "导入记录不存在或无权访问。"})
    if batch.status != "completed":
        raise HTTPException(409, detail={"code": "sales_export_batch_rolled_back", "message": "该次导入已撤销，原始结算记录已移除，无法导出对账表。"})
    return await _build_sales_export(db, user, [], month=None, keyword=None, product_id=None, import_batch=batch)


async def _build_sales_export(db, user, items, *, month, keyword, product_id, import_batch=None, store_id=None):
    check_export_limit(len(items), MAX_EXPORT_ROWS)
    sources, links, shared_sales = await export_sources(db, user, items, month=month, keyword=keyword, product_id=product_id,
        import_batch_id=import_batch.id if import_batch else None, limit=MAX_EXPORT_ROWS, store_id=store_id)
    source_entry_ids = {entry.id for entry, _store_id, _file_type in sources}
    sale_ids = {key for ids in links.values() for key in ids} | {item.id for item in items if item.id > 0}
    conditions = [inventory_sales_condition(), Sale.id.in_(sale_ids)]
    store_scope = _sale_store_scope(user, store_id)
    if store_scope is not None:
        conditions.append(store_scope)
    seeds = list((await db.execute(select(Sale).where(*conditions).options(selectinload(Sale.cost_details))
        .order_by(Sale.id).limit(MAX_EXPORT_ROWS + 1))).scalars().all()) if sale_ids else []
    check_export_limit(len(seeds), MAX_EXPORT_ROWS)
    known = {item.id for item in items}
    # 列表响应可能聚合了其他批次/店铺来源；所有出库行均按本次获准来源重建只读金额与名称。
    scoped_sales = await _sale_response_rows(db, seeds, source_entry_ids=source_entry_ids)
    await attach_sale_impairment(db, scoped_sales)
    scoped_by_id = {item.id: item for item in scoped_sales}
    items = [scoped_by_id[item.id] if item.id > 0 else item for item in items
             if item.id in scoped_by_id or (item.id < 0 and -item.id in source_entry_ids)]
    items.extend(item for item in scoped_sales if item.id not in known)
    source_store_ids = {owner for _entry, owner, _file_type in sources if owner is not None}
    admin_selection = user.role == "admin" and store_id is not None
    if admin_selection:
        source_store_ids.add(store_id)
    stores = dict((await db.execute(select(Store.id, Store.name).where(Store.id.in_(source_store_ids)))).all()) if source_store_ids else {}
    if import_batch:
        events = await _sales_financial_events(db, None if user.role == "admin" else {_require_bound_store(user)},
            None, None, entry_ids=list(source_entry_ids))
        items.extend(_financial_event_response(event, stores.get(event.store_id)) for event in events)
    check_export_limit(len(items), MAX_EXPORT_ROWS)
    if not items and not sources and import_batch is None:
        raise HTTPException(404, detail={"code": "sales_export_empty", "message": "没有符合条件的销售记录可导出。"})
    if admin_selection:
        for item in items:
            item.store_name = stores.get(store_id)
    ids = {item.product_id for item in items if item.product_id is not None}
    products = {p.id: p for p in (await db.execute(select(Product).where(Product.id.in_(ids)))).scalars().all()} if ids else {}
    rows = []
    for item in items:
        product = products.get(item.product_id)
        rows.append({**item.model_dump(exclude={"cost_details"}), "sku": product.sku if product else None,
                     "product_name": product.name if product else None,
                     "local_specification": product.specification if product else None})
    originals = reconciliation_rows(sources, links, rows, stores, limit=MAX_EXPORT_ROWS,
        rates=await reconciliation_rates(db, sources, links, rows), shared_sales=shared_sales)
    order_summaries, _groups, _costs, _impairments = await _order_cost_data(
        db, seeds, user, source_entry_ids=source_entry_ids, store_id=store_id,
    )
    unique_orders = {(value.store_id, value.order_no, None if value.complete else key): value.model_dump()
                     for key, value in order_summaries.items()}
    scope = "全部店铺" if user.role == "admin" else "账号绑定店铺"
    if admin_selection:
        scope = f"店铺 · {stores.get(store_id) or store_id}"
    batch_info = {"id": import_batch.id, "file_name": import_batch.file_name,
        "total_rows": import_batch.total_rows, "skipped_duplicates": import_batch.skipped_duplicates} if import_batch else None
    await db.rollback()
    output = await run_in_threadpool(build_sales_workbook, rows, month=month, keyword=keyword,
        scope=scope, product_id=product_id, order_summaries=list(unique_orders.values()), originals=originals, batch_info=batch_info)
    suffix = f"import_{batch_info['id']}" if batch_info else month.replace("-", "") if month else "all"
    scope_headers = {}
    if admin_selection:
        suffix = f"store_{store_id}_{suffix}"
        scope_headers["X-Sales-Export-Store-Id"] = str(store_id)
    return StreamingResponse(output, media_type=SALES_EXPORT_MIME,
        headers={"Content-Disposition": f'attachment; filename="sales_{suffix}.xlsx"', "Cache-Control": "private, no-store",
                 "X-Sales-Impairment-Policy": SALES_IMPAIRMENT_POLICY, **scope_headers})


@router.get("/{sale_id}", response_model=SaleResponse)
async def get_sale(
    sale_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(RequireAnyRole),
):
    stmt = select(Sale).where(Sale.id == sale_id).options(selectinload(Sale.cost_details))
    result = await db.execute(stmt)
    sale = result.scalar_one_or_none()
    if not sale:
        raise HTTPException(status_code=404, detail="销售记录不存在")
    if user.role != "admin":
        store_id = _require_bound_store(user)
        sale_store_id = sale.store_id
        if sale_store_id is None and sale.user_id is not None:
            sale_store_id = await db.scalar(
                select(User.store_id).where(User.id == sale.user_id)
            )
        if sale_store_id != store_id:
            raise HTTPException(status_code=403, detail="无权查看其他店铺的销售记录")

    details = []
    for cd in sale.cost_details:
        batch = await db.get(InventoryBatch, cd.batch_id)
        details.append({
            "batch_id": cd.batch_id,
            "batch_no": batch.batch_no if batch else "未知",
            "quantity": cd.quantity,
            "unit_cost": cd.unit_cost,
        })
    import_context_by_sale, store_by_sale = await _sale_reporting_context(db, [sale])
    import_context = import_context_by_sale.get(sale.id, {})
    response = _build_sale_response(
        sale,
        details,
        currency=import_context.get("currency", "CNY"),
        store_name=store_by_sale.get(sale.id),
        exchange_rate_to_cny=import_context.get("exchange_rate_to_cny", Decimal("1")),
        exchange_rate_date=import_context.get("exchange_rate_date"),
        exchange_rate_source=import_context.get("exchange_rate_source", "CNY"),
        source_net_product_sales=import_context.get("source_net_product_sales"),
        source_other_expense=import_context.get("source_other_expense"),
        cost_context=(await sale_cost_context(db, [sale])).get(sale.id),
        source_context=import_context,
    )
    await attach_sale_impairment(db, [response])
    await _attach_sale_product_identity(db, [response])
    return response
