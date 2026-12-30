from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field, ConfigDict, model_validator, field_serializer, field_validator

from services.product_specification import normalize_product_specification


class FinancialMoneyRequest(BaseModel):
    amount: Decimal = Field(max_digits=16, decimal_places=4)
    currency: str = Field(default="CNY", pattern=r"^[A-Z]{3}$")
    exchange_rate: Decimal | None = Field(default=None, gt=0, max_digits=18, decimal_places=8)

    @model_validator(mode="after")
    def check_financial_rate(self):
        if self.currency == "CNY":
            if self.exchange_rate not in (None, Decimal(1)):
                raise ValueError("CNY汇率必须为1")
            self.exchange_rate = Decimal(1)
        elif self.exchange_rate is None:
            raise ValueError("外币必须明确填写有效人民币汇率")
        return self


class CostAllocationRequest(BaseModel):
    batch_id: int = Field(gt=0)
    weight: Decimal | None = Field(default=None, gt=0, max_digits=20, decimal_places=8)


class CostAdjustmentRequest(FinancialMoneyRequest):
    request_key: str = Field(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    source_ref: str = Field(min_length=1, max_length=128)
    category: Literal["purchase", "head_shipping", "last_mile", "other"]
    allocation_basis: Literal["quantity", "weight", "volume", "value"] = "quantity"
    rate_date: date
    document_date: date
    allocations: list[CostAllocationRequest] = Field(min_length=1, max_length=100)
    is_final: bool = False
    note: str = Field(default="", max_length=1000)


class FinanceReversalRequest(BaseModel):
    request_key: str = Field(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    note: str = Field(min_length=1, max_length=1000)


class ExpenseRequest(FinancialMoneyRequest):
    request_key: str = Field(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    store_id: int = Field(gt=0)
    expense_date: date
    category: str = Field(min_length=1, max_length=64)
    source_ref: str = Field(min_length=1, max_length=128)
    settlement_entry_id: int | None = Field(default=None, gt=0)
    note: str = Field(default="", max_length=1000)


class ExpenseSourceRequest(BaseModel):
    store_id: int = Field(gt=0)
    report_month: date
    category: str = Field(min_length=1, max_length=64)
    mode: Literal["manual", "ledger"]


class ReceiptRequest(FinancialMoneyRequest):
    request_key: str = Field(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    store_id: int = Field(gt=0)
    payout_id: str = Field(min_length=1, max_length=128)
    receipt_date: date
    source_ref: str = Field(min_length=1, max_length=128)
    note: str = Field(default="", max_length=1000)


class SettlementClassificationRequest(BaseModel):
    breakdown: dict[str, Decimal]
    note: str = Field(default="", max_length=1000)


class FinancialVersionRequest(BaseModel):
    request_key: str = Field(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    store_id: int = Field(gt=0)
    report_month: date
    note: str = Field(default="", max_length=1000)


# ========== 认证 ==========
class LoginRequest(BaseModel):
    username: str
    password: str


class LoginResponse(BaseModel):
    token: str
    user_id: int
    username: str
    role: str


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    username: str
    role: str
    is_active: bool = True
    can_confirm_inventory_adjustment: bool = False
    store_id: int | None = None
    store_name: str | None = None
    created_at: datetime


# ========== 商品 ==========
class ProductCreate(BaseModel):
    sku: str = Field(..., max_length=64, examples=["SKU-001"])
    name: str = Field(..., max_length=255, examples=["蓝牙耳机"])
    specification: str | None = Field(default=None, max_length=255, examples=["黑色 / 标准版"])

    @field_validator("specification", mode="before")
    @classmethod
    def validate_specification(cls, value):
        try:
            return normalize_product_specification(value)
        except HTTPException as error:
            raise ValueError(error.detail["message"]) from error


class ProductResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    sku: str
    name: str
    specification: str | None = None
    image: str | None = None
    product_type: str = "stable"
    safe_stock_quantity: int = 0
    created_at: datetime
    # 前端计算填充
    stock_quantity: int = 0
    stock_value: Decimal = Decimal("0")
    last_batch_at: str | None = None


class ProductOptionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    sku: str
    name: str
    specification: str | None = None
    image: str | None = None


class ProductPageResponse(BaseModel):
    items: list[ProductResponse]
    total: int
    page: int
    page_size: int


class ProductImportError(BaseModel):
    field: str = Field(max_length=32)
    message: str = Field(max_length=500)


class ProductImportRow(BaseModel):
    row_number: int = Field(ge=2, le=10001)
    sku: str = Field(default="", max_length=128)
    name: str = Field(default="", max_length=512)
    specification: str = Field(default="", max_length=512)
    product_type: str | None = Field(default=None, max_length=64)
    safe_stock_quantity: int | None = None
    status: Literal["new", "skipped", "error", "created"] = "new"
    message: str = Field(default="", max_length=500)
    existing_product_id: int | None = None
    existing_product_name: str | None = Field(default=None, max_length=255)
    product_id: int | None = None
    errors: list[ProductImportError] = Field(default_factory=list, max_length=10)


class ProductImportResponse(BaseModel):
    total_rows: int
    new_count: int
    skipped_count: int
    error_count: int
    created_count: int = 0
    can_import: bool = False
    preview_token: str | None = None
    message: str
    rows: list[ProductImportRow]


class ProductImportResultRequest(BaseModel):
    rows: list[ProductImportRow] = Field(max_length=2000)


# ========== 入库批次 ==========
class BatchCreate(BaseModel):
    product_id: int
    impairment_store_ids: list[int] = Field(default_factory=list, max_length=100,
        description="兼容旧客户端；新入库可先不分配，归属在库存页独立维护。")
    quantity: int = Field(..., gt=0)
    purchase_price: Decimal = Field(default=0, ge=0, examples=[100.00])
    dingtalk_order_no: str | None = Field(default=None, max_length=64, examples=["202608201234000000001"])
    total_amount: Decimal | None = Field(default=None, ge=0, examples=[10000.00])
    shipping_cost: Decimal = Field(default=0, ge=0, examples=[500.00])
    shipping_cost_no: str | None = Field(default=None, max_length=64)
    last_mile_cost: Decimal = Field(default=0, ge=0, examples=[300.00])
    last_mile_cost_no: str | None = Field(default=None, max_length=64)
    other_cost: Decimal = Field(default=0, ge=0)
    other_cost_no: str | None = Field(default=None, max_length=64)
    shipping_date: datetime | None = None
    arrived_at: datetime | None = None

    @field_validator("impairment_store_ids")
    @classmethod
    def validate_impairment_stores(cls, value):
        if any(store_id <= 0 for store_id in value):
            raise ValueError("跌价归属店铺ID必须为正数")
        return sorted(set(value))


class BatchUpdate(BatchCreate):
    quantity: int = Field(..., gt=0, le=2_147_483_647)
    # 缺省保持可解析，路由返回明确的升级提示；不允许旧客户端绕过并发保护。
    edit_version: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    cost_edit_mode: Literal["restate"] | None = None
    impairment_change_mode: Literal["from_arrival", "from_change_date"] = "from_arrival"


class BatchVoidRequest(BaseModel):
    edit_version: str = Field(pattern=r"^[a-f0-9]{64}$")
    reason: str = Field(min_length=1, max_length=1000)

    @model_validator(mode="after")
    def normalize_reason(self):
        self.reason = self.reason.strip()
        if not self.reason:
            raise ValueError("必须填写作废原因")
        return self


class BatchImpairmentUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    impairment_store_ids: list[int] = Field(min_length=1, max_length=100)
    edit_version: str = Field(pattern=r"^[a-f0-9]{64}$")
    impairment_change_mode: Literal["from_arrival", "from_change_date"] = "from_arrival"

    @field_validator("impairment_store_ids")
    @classmethod
    def positive_store_ids(cls, value):
        if any(store_id <= 0 for store_id in value):
            raise ValueError("跌价归属店铺ID必须为正数")
        return sorted(set(value))


MAX_BULK_IMPAIRMENT_BATCHES = 200
BulkImpairmentId = Annotated[int, Field(gt=0)]
BulkImpairmentVersion = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
BulkImpairmentRequestKey = Annotated[str, Field(min_length=16, max_length=64, pattern=r"^[a-z0-9_-]+$")]
BatchImpairmentMode = Literal["from_arrival", "from_change_date"]


class BatchImpairmentBulkOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    impairment_store_ids: list[BulkImpairmentId] = Field(default_factory=list, max_length=100)
    impairment_change_mode: BatchImpairmentMode | None = None

    @field_validator("impairment_store_ids")
    @classmethod
    def sort_store_ids(cls, value):
        return sorted(set(value))


class BatchImpairmentBulkPreview(BatchImpairmentBulkOptions):
    batch_ids: list[BulkImpairmentId] = Field(min_length=1, max_length=MAX_BULK_IMPAIRMENT_BATCHES)


class BatchImpairmentBulkConfirm(BatchImpairmentBulkOptions):
    request_key: BulkImpairmentRequestKey
    impairment_store_ids: list[BulkImpairmentId] = Field(min_length=1, max_length=100)
    impairment_change_mode: BatchImpairmentMode
    versions: dict[BulkImpairmentId, BulkImpairmentVersion | None] = Field(min_length=1, max_length=MAX_BULK_IMPAIRMENT_BATCHES)
    preview_token: str = Field(min_length=1, max_length=2048)


class BatchImpairmentRuleResponse(BaseModel):
    effective_date: date
    store_ids: list[int]
    store_names: list[str]
    is_explicit: bool


class BatchResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    product_id: int
    user_id: int | None = None
    impairment_store_ids: list[int] = Field(default_factory=list)
    impairment_store_names: list[str] = Field(default_factory=list)
    impairment_store_history: list[BatchImpairmentRuleResponse] = Field(default_factory=list)
    batch_no: str
    quantity: int
    remaining_quantity: int
    unit_cost: Decimal
    purchase_price: Decimal
    dingtalk_order_no: str | None = None
    total_amount: Decimal | None = None
    shipping_cost: Decimal
    shipping_cost_no: str | None = None
    last_mile_cost: Decimal
    last_mile_cost_no: str | None = None
    other_cost: Decimal
    other_cost_no: str | None = None
    shipping_date: datetime | None = None
    arrived_at: datetime
    created_at: datetime
    voided_at: datetime | None = None
    voided_by: int | None = None
    void_reason: str | None = None
    base_unit_cost: Decimal | None = None
    cost_adjustment_per_unit: Decimal = Decimal(0)
    cost_status: str = "unverified"
    edit_version: str
    edit_values: dict[str, Decimal] | None = None

    @field_serializer("voided_at")
    def serialize_void_time(self, value: datetime | None):
        return value.replace(tzinfo=timezone.utc).isoformat() if value is not None else None


class BatchEffectiveImpairmentResponse(BaseModel):
    status: Literal["assigned", "unassigned", "legacy"]
    store_names: list[str]


class BatchListItemResponse(BatchResponse):
    effective_impairment: BatchEffectiveImpairmentResponse


class BatchPageResponse(BaseModel):
    items: list[BatchListItemResponse]
    total: int
    page: int
    page_size: int


class BatchChangeLogResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    batch_id: int
    batch_no: str
    action: str
    actor_id: int
    actor_username: str
    actor_role: str
    before_values: dict
    after_values: dict
    created_at: datetime

    @field_serializer("created_at")
    def serialize_time(self, value: datetime):
        # 日志记录绝对时间；批次发货/入库日期仍沿用无时区业务日期。
        return value.replace(tzinfo=timezone.utc).isoformat()


class BatchChangeLogPageResponse(BaseModel):
    items: list[BatchChangeLogResponse]
    total: int
    page: int
    page_size: int


# ========== 销售 ==========
class SaleCreate(BaseModel):
    product_id: int
    store_id: int | None = Field(default=None, ge=1)
    order_no: str = Field(..., max_length=64, examples=["ORD-20240101-001"])
    quantity: int = Field(..., gt=0)
    selling_price: Decimal = Field(default=0, ge=0, examples=[180.00])
    platform_fee: Decimal = Field(default=0, ge=0, examples=[10.00])
    sold_at: datetime | None = None


class ManualSettlementCreate(BaseModel):
    store_id: int | None = Field(default=None, gt=0)
    request_key: str = Field(min_length=16, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
    occurred_on: date
    order_no: str = Field(min_length=1, max_length=128)
    sku_id: str = Field(default="", max_length=128)
    product_name: str = Field(default="", max_length=500)
    transaction_type: str = Field(default="订单", min_length=1, max_length=32)
    quantity: int = Field(default=0, ge=-2147483648, le=2147483647)
    net_product_sales: Decimal = Field(max_digits=16, decimal_places=4)
    settlement_total: Decimal = Field(max_digits=16, decimal_places=4)

    @field_validator("order_no", "sku_id", "product_name", "transaction_type")
    @classmethod
    def trim_text(cls, value, info):
        value = value.strip()
        if info.field_name in {"order_no", "transaction_type"} and not value:
            raise ValueError("内容不能为空")
        return value


class CostDetailResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    batch_id: int
    batch_no: str
    quantity: int
    unit_cost: Decimal
    base_unit_cost: Decimal | None = None


class SaleResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    business_kind: Literal["inventory_sale", "opening_deduction", "settlement"] = "inventory_sale"
    income_only: bool = False
    product_id: int | None = None
    user_id: int | None = None
    order_no: str
    display_order_no: str | None = None
    quantity: int
    selling_price: Decimal
    total_cost: Decimal
    original_total_cost: Decimal | None = None
    cost_adjustment_cny: Decimal = Decimal(0)
    cost_status: str = "unverified"
    cost_review_reason: str | None = None
    purchase_cost_cny: Decimal | None = None
    head_shipping_cost_cny: Decimal | None = None
    last_mile_cost_cny: Decimal | None = None
    other_cost_cny: Decimal | None = None
    order_total_cost_cny: Decimal | None = None
    cost_breakdown_review_reason: str | None = None
    unit_purchase_cost_cny: Decimal | None = None
    unit_head_shipping_cost_cny: Decimal | None = None
    unit_last_mile_cost_cny: Decimal | None = None
    unit_other_cost_cny: Decimal | None = None
    unit_total_cost_cny: Decimal | None = None
    impairment_cny: Decimal | None = None
    impairment_policy: str | None = None
    impairment_review_reason: str | None = None
    platform_fee: Decimal
    profit: Decimal
    currency: str = "CNY"
    source_row_net_product_sales: Decimal | None = None
    source_row_settlement_total: Decimal | None = None
    allocated_net_product_sales: Decimal | None = None
    allocated_settlement_total: Decimal | None = None
    exchange_rate_to_cny: Decimal | None = Decimal("1")
    exchange_rate_date: date | None = None
    exchange_rate_source: str | None = None
    exchange_rate_month: str | None = None
    exchange_rate_policy: str | None = None
    exchange_rate_store_id: int | None = None
    exchange_rate_mode: str | None = None
    exchange_rate_status: str | None = None
    exchange_rate_is_provisional: bool = False
    selling_price_cny: Decimal | None = None
    sales_revenue_cny: Decimal | None = None
    platform_fee_cny: Decimal | None = None
    profit_cny: Decimal | None = None
    store_name: str | None = None
    sold_at: datetime
    created_at: datetime
    cost_details: list[CostDetailResponse] = []
    record_type: str = "sale"
    display_sku: str | None = None
    display_name: str | None = None
    transaction_type: str = "订单"
    source_sku_id: str | None = None
    source_product_name: str | None = None
    source_specification: str | None = None
    local_sku: str | None = None
    local_product_name: str | None = None
    local_specification: str | None = None
    source_quantity: int | None = None
    source_type: str | None = None


class SalesOrderCostSummary(BaseModel):
    order_no: str
    display_order_no: str | None = None
    store_id: int | None = None
    store_name: str | None = None
    line_count: int
    complete: bool
    total_cost_cny: Decimal | None = None
    impairment_cny: Decimal | None = None
    review_reason: str | None = None


class SaleBatchCostResponse(BaseModel):
    batch_id: int
    batch_no: str
    quantity: int
    unit_cost: Decimal
    total_cost_cny: Decimal
    purchase_cost_cny: Decimal | None = None
    head_shipping_cost_cny: Decimal | None = None
    last_mile_cost_cny: Decimal | None = None
    other_cost_cny: Decimal | None = None


class SaleBatchImpairmentResponse(BaseModel):
    batch_id: int
    batch_no: str
    quantity: int
    unit_cost: Decimal
    impairment_units: Decimal | None = None
    impairment_cny: Decimal | None = None
    arrival_date: date | None = None
    order_date: date | None = None
    sale_date: date | None = None
    month_start: date | None = None
    age_days: int | None = None
    product_type: str | None = None
    daily_rate: Decimal | None = None
    total_cost_cny: Decimal | None = None


class SaleCostExplanationResponse(BaseModel):
    sale: SaleResponse
    sku: str
    product_name: str
    quantity_basis: Literal["inventory_units"] = "inventory_units"
    cost_batches: list[SaleBatchCostResponse]
    impairment_batches: list[SaleBatchImpairmentResponse]
    order_summary: SalesOrderCostSummary
    order_lines: list[SaleResponse]


class InventoryCountCreate(BaseModel):
    product_id: int = Field(gt=0)
    count_date: date
    actual_quantity: int = Field(ge=0, le=2147483647, strict=True)
    ledger_version: str = Field(pattern=r"^[a-f0-9]{64}$")
    batch_basis_version: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    previous_id: int | None = Field(default=None, gt=0)
    request_key: str = Field(min_length=16, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    note: str = Field(default="", max_length=1000)


class InventoryLossAllocation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    batch_id: int = Field(gt=0, strict=True)
    quantity: int = Field(gt=0, le=2147483647, strict=True)


class InventoryAdjustmentPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    loss_allocations: list[InventoryLossAllocation] | None = Field(default=None, min_length=1, max_length=10000)
    unit_cost: Decimal | None = Field(default=None, ge=0, max_digits=12, decimal_places=4)
    cost_reference: str = Field(default="", max_length=1000)
    impairment_store_ids: list[int] = Field(default_factory=list, max_length=100)

    @field_validator("impairment_store_ids")
    @classmethod
    def positive_store_ids(cls, value):
        if any(store_id <= 0 for store_id in value):
            raise ValueError("跌价归属店铺ID必须为正数")
        return sorted(set(value))


class InventoryAdjustmentConfirm(InventoryAdjustmentPlan):
    preview_version: str = Field(pattern=r"^[a-f0-9]{64}$")
    documents_checked: Literal[True]
    reason: str = Field(min_length=1, max_length=1000)


class InventoryAdjustmentReverse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preview_version: str = Field(pattern=r"^[a-f0-9]{64}$")
    reason: str = Field(min_length=1, max_length=1000)


class SalePageResponse(BaseModel):
    items: list[SaleResponse]
    total: int
    page: int
    page_size: int


class MonthlySalesSummaryResponse(BaseModel):
    month: str
    exchange_rate_policy: str | None = None
    sales_count: int
    sold_quantity: int
    sales_revenue_cny: Decimal | None = None
    sales_revenue_mxn: Decimal | None = None
    sales_cost_cny: Decimal = Decimal("0")
    platform_fee_cny: Decimal | None = None
    gross_profit_cny: Decimal | None = None
    fx_missing_count: int = 0
    fx_provisional_count: int = 0
    cost_review_count: int = 0
    settlement_event_count: int = 0


class SalesImportError(BaseModel):
    row: int
    message: str
    identifier: str | None = None


class SalesImportResponse(BaseModel):
    success: bool
    file_type: str
    sheet_name: str | None = None
    total_rows: int
    settlement_rows: int
    sales_created: int
    skipped_duplicates: int
    failed_rows: int
    pending_confirmation: int = 0
    import_batch_id: int | None = None
    errors: list[SalesImportError] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    pending_details: list[SalesImportError] = Field(default_factory=list)


class SalesImportBatchResponse(BaseModel):
    id: int
    file_name: str
    file_type: str
    sheet_name: str | None = None
    imported_by: str | None = None
    store_name: str | None = None
    total_rows: int
    settlement_rows: int
    sales_created: int
    skipped_duplicates: int
    pending_confirmation: int
    status: str
    imported_at: datetime
    rolled_back_at: datetime | None = None
    can_rollback: bool = False


class SalesImportResultResponse(SalesImportBatchResponse):
    # 与批次当前统计分开；待确认重试/撤销不改写导入当时的结果。
    result: SalesImportResponse | None = None


class SalesImportRollbackResponse(BaseModel):
    success: bool
    import_batch_id: int
    restored_quantity: int
    sales_removed: int
    settlement_rows_removed: int


PendingReasonCode = Literal["stock_shortage", "product_missing", "product_ambiguous", "expression_invalid",
                            "mapping_invalid", "order_conflict", "source_invalid", "other"]


class PendingComponent(BaseModel):
    product_id: int = Field(gt=0)
    multiplier: int = Field(default=1, gt=0, le=2147483647)


class SalesMappingSave(BaseModel):
    effective_from: date
    expected_version_id: int | None = Field(default=None, gt=0)
    source_unit: str = Field(default="份", min_length=1, max_length=32)
    confirm_name_unique: bool = False


class SalesMappingCreate(SalesMappingSave):
    store_id: int = Field(gt=0)
    key_kind: Literal["platform_sku", "merchant_sku", "product_name"]
    key_value: str = Field(min_length=1, max_length=500)
    components: list[PendingComponent] = Field(min_length=1, max_length=50)
    is_active: bool = True


class PendingRetryRequest(BaseModel):
    entry_ids: list[int] | None = Field(default=None, min_length=1, max_length=200)
    reason: PendingReasonCode | None = None
    keyword: str | None = Field(default=None, max_length=255)
    components: list[PendingComponent] | None = Field(default=None, min_length=1, max_length=50)
    save_mapping: SalesMappingSave | None = None
    preview_token: str | None = Field(default=None, max_length=2048)

    @model_validator(mode="after")
    def check_selection(self):
        if self.entry_ids is not None:
            if any(value <= 0 for value in self.entry_ids):
                raise ValueError("entry_ids must be positive")
            self.entry_ids = sorted(set(self.entry_ids))
        if self.components is not None and (self.entry_ids is None or len(self.entry_ids) != 1):
            raise ValueError("components require exactly one entry_id")
        if self.save_mapping is not None and self.components is None:
            raise ValueError("save_mapping requires explicit components")
        return self


class PendingRetryItem(BaseModel):
    id: int
    status: Literal["confirmed", "pending", "skipped"]
    reason_code: PendingReasonCode | None = None
    message: str = ""


class PendingRetryResponse(BaseModel):
    confirmed_rows: int
    pending_rows: int
    skipped_rows: int
    sales_created: int
    results: list[PendingRetryItem]


class PendingResolvedComponent(PendingComponent):
    sku: str | None = None
    name: str | None = None
    specification: str | None = None


class PendingConfirmationResponse(BaseModel):
    id: int
    source_file: str | None = None
    source_sheet: str | None = None
    source_row_number: int
    order_id: str
    platform_sku_id: str
    mapping_status: str
    mapping_error: str | None = None
    reason_code: PendingReasonCode = "other"
    confirmed_components: list[PendingResolvedComponent] = Field(default_factory=list)
    store_name: str | None = None
    settlement_date: datetime | None = None
    order_created_at: datetime | None = None
    quantity: int
    product_name: str | None = None
    sku_name: str | None = None
    requested_local_specification: str | None = None
    mapping_identity: dict | None = None
    latest_mapping_version_id: int | None = None
    settlement_total: Decimal
    transaction_type: str | None = None
    currency: str | None = None
    other_expense: Decimal
    imported_at: datetime


class PendingConfirmationPageResponse(BaseModel):
    items: list[PendingConfirmationResponse]
    total: int
    page: int
    page_size: int
    reason_counts: dict[str, int] = Field(default_factory=dict)


# ========== 报表 ==========
class MonthlyReportItem(BaseModel):
    """月度产品件数售卖和库存报表"""
    month: str  # "2024-01"
    product_id: int
    sku: str
    product_name: str
    sold_quantity: int  # 当月售卖件数
    inventory_quantity: int  # 当前库存件数
    inventory_value: Decimal = Decimal("0")  # 库存价值


class StoreProfitLossCell(BaseModel):
    current: Decimal | None = None
    previous: Decimal | None = None
    ytd: Decimal | None = None


class StoreProfitLossSalaryBreakdown(BaseModel):
    china_salary: StoreProfitLossCell
    individual_income_tax: StoreProfitLossCell
    employer_contributions: StoreProfitLossCell
    total: StoreProfitLossCell


class StoreProfitLossRowResponse(BaseModel):
    key: str
    label: str
    kind: str
    is_auto: bool = False
    is_formula: bool = False
    is_reserved: bool = False
    source: str | None = None
    value: StoreProfitLossCell
    manual_value: StoreProfitLossCell | None = None
    input_source: Literal["manual", "ledger"] = "manual"
    remark: str = ""


class StoreProfitLossUpdateRequest(BaseModel):
    store_id: int = Field(..., ge=1)
    report_month: date
    update_scope: Literal["all", "current", "current_visible_remarks"] = "all"
    manual_values: dict[str, StoreProfitLossCell] = Field(default_factory=dict)
    remarks: dict[str, str] = Field(default_factory=dict)


class StoreExchangeRateUpdateRequest(BaseModel):
    store_id: int = Field(ge=1)
    report_month: date
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    mode: Literal["auto", "manual"]
    manual_rate: Decimal | None = Field(default=None, gt=0, max_digits=18, decimal_places=8)
    note: str = Field(default="", max_length=500)
    expected_revision: int = Field(ge=0)

    @field_validator("manual_rate", mode="before")
    @classmethod
    def reject_boolean_rate(cls, value):
        if isinstance(value, bool):
            raise ValueError("汇率必须为正数")
        return value

    @model_validator(mode="after")
    def validate_rate_mode(self):
        if self.currency == "CNY":
            raise ValueError("人民币汇率固定为1")
        if (self.mode == "manual") != (self.manual_rate is not None):
            raise ValueError("手动模式必须填写汇率，自动模式不接受手动汇率")
        return self


class StoreProfitLossResponse(BaseModel):
    store_id: int
    store_name: str
    store_platform: str
    report_month: str
    period_label: str
    can_edit: bool
    updated_at: datetime | None = None
    rows: list[StoreProfitLossRowResponse]
    provisional_values: dict[str, StoreProfitLossCell] = Field(default_factory=dict)
    salary_oa_breakdown: StoreProfitLossSalaryBreakdown | None = None
    warnings: list[str] = Field(default_factory=list)
    exchange_rates: list[dict] = Field(default_factory=list)
    fulfillment_order_counts: dict[str, int] = Field(default_factory=dict)
    calculation_policy: str | None = None
    exchange_rate_settings: list[dict] = Field(default_factory=list)
    supports_manual_fx: bool = True


# ========== 财务主数据 ==========
class ProductLineRequest(BaseModel):
    code: str = Field(..., min_length=1, max_length=64)
    name: str = Field(..., min_length=1, max_length=255)
    is_active: bool = True


class ProductLineResponse(ProductLineRequest):
    model_config = ConfigDict(from_attributes=True)

    id: int
    created_at: datetime
    updated_at: datetime


class StoreRequest(BaseModel):
    platform: str = Field(default="tiktok_shop", min_length=1, max_length=32)
    platform_store_id: str = Field(..., min_length=1, max_length=128)
    name: str = Field(..., min_length=1, max_length=255)
    country_or_region: str = Field(..., min_length=1, max_length=64)
    settlement_currency: str = Field(..., min_length=3, max_length=3)
    timezone: str = Field(default="Asia/Shanghai", min_length=1, max_length=64)
    legal_entity: str | None = Field(default=None, max_length=255)
    is_active: bool = True


class StoreResponse(StoreRequest):
    model_config = ConfigDict(from_attributes=True)

    id: int
    created_at: datetime
    updated_at: datetime


class StoreProductRequest(BaseModel):
    store_id: int
    product_id: int
    product_line_id: int
    platform_product_id: str | None = Field(default=None, max_length=128)
    platform_sku_id: str | None = Field(default=None, max_length=128)
    store_sku: str = Field(..., min_length=1, max_length=128)
    effective_from: date
    effective_to: date | None = None
    is_active: bool = True


class StoreProductResponse(StoreProductRequest):
    model_config = ConfigDict(from_attributes=True)

    id: int
    store_name: str
    product_sku: str
    product_name: str
    product_line_code: str
    product_line_name: str
    created_at: datetime
    updated_at: datetime


class PlatformSkuComponentRequest(BaseModel):
    product_id: int = Field(..., ge=1)
    quantity_per_sale: int = Field(..., ge=1)


class PlatformSkuMappingCreateRequest(BaseModel):
    platform: str = Field(default="tiktok_shop", min_length=1, max_length=32)
    platform_sku_ids: list[str] = Field(..., min_length=1, max_length=100)
    components: list[PlatformSkuComponentRequest] = Field(..., min_length=1)


class PlatformSkuMappingUpdateRequest(BaseModel):
    platform_sku_id: str = Field(..., min_length=1, max_length=128)
    components: list[PlatformSkuComponentRequest] = Field(..., min_length=1)
    is_active: bool = True


class PlatformSkuComponentResponse(BaseModel):
    product_id: int
    product_sku: str
    product_name: str
    quantity_per_sale: int


class PlatformSkuMappingResponse(BaseModel):
    id: int
    platform: str
    platform_sku_id: str
    is_active: bool
    is_bundle: bool
    components: list[PlatformSkuComponentResponse]
    created_at: datetime
    updated_at: datetime
