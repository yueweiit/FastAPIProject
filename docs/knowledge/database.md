# 数据库总体结构

## 存储边界

主业务及认证数据由 [database.py](../../database.py) 的 mysql+aiomysql 异步引擎存储于 MySQL，默认库名 inventory_fifo。[models.py](../../models.py) 定义39张ORM表，其中8张财务增强表及1张扩展业务审计表默认关闭。2026-10-13 在独立本地测试库核验两张新增认证表为 InnoDB、一次性事务及并发刷新，既有业务记录比较一致。生产表、字段、外键、索引、引擎及数据量仍需单独核验。

OA PostgreSQL 是外部只读数据源，读取 SQL 中未加 schema 限定的 ding_approval_instance，解析依赖数据库 search_path。EIMS 通过 HTTPS 提供认证，使用独立数据库。图片存放在 uploads/，数据库保存路径。依据：[OA 服务](../../services/oa_office_expenses.py)、[商品路由](../../routers/products.py)、[EIMS 服务](../../services/eims_sso.py)。

## 表清单与唯一维护入口

跨模块重要字段、状态编码及响应计算字段的区别从[数据字典导航](data-dictionary.md)进入；完整类型与约束继续在下列模块字典维护。

| 表 | ORM 类 | 用途 | 字段字典 |
| --- | --- | --- | --- |
| users | User | 用户、角色及当前店铺绑定 | [认证数据库](../modules/auth/database.md) |
| sales_product_mappings | SalesProductMapping | 店铺销售标识的不可变生效版本 | [销售字典](../modules/sales/database.md#sales_product_mappings) |
| sales_product_mapping_components | SalesProductMappingComponent | 每版本的本地商品/扣库倍数 | [销售字典](../modules/sales/database.md#sales_product_mapping_components) |
| non_inventory_sku_rules | NonInventorySkuRule | 店铺/平台SKU非实物结算规则，不创建库存 | [销售字典](../modules/sales/database.md#non_inventory_sku_rules) |
| business_operation_logs | BusinessOperationLog | 可选业务审计，身份/对象/前后值快照，无外键 | [日志字典](../modules/operation-logs/database.md) |
| auth_login_transactions | AuthLoginTransaction | 一次性授权/退出、浏览器绑定和加密临时数据 | [认证数据库](../modules/auth/database.md) |
| auth_sessions | AuthSession | 可撤销 Cookie、加密提供方 Token 和刷新复核 | [认证数据库](../modules/auth/database.md) |
| products | Product | 共享商品、类型、安全库存 | [商品数据库](../modules/products/database.md) |
| product_impairment_rules | ProductImpairmentRule | 商品跌价规则生效历史 | [商品数据库](../modules/products/database.md) |
| inventory_batches | InventoryBatch | 数量、剩余数、成本、创建人 | [库存数据库](../modules/inventory/database.md) |
| inventory_stock_counts | InventoryStockCount | 按商品/日期追加盘点对照版本，不自动调库存 | [盘点字典](../modules/inventory/database.md#inventory_stock_counts) |
| inventory_adjustments | InventoryAdjustment | 盘点确认与冲销单 | [调整字典](../modules/inventory/database.md#inventory_adjustments-与-inventory_adjustment_lines) |
| inventory_adjustment_lines | InventoryAdjustmentLine | 逐批数量、入账成本和准备变动 | [调整字典](../modules/inventory/database.md#inventory_adjustments-与-inventory_adjustment_lines) |
| batch_impairment_stores | BatchImpairmentStore | 手工指定批次跌价均分店铺，复合主键/外键 | [库存数据库](../modules/inventory/database.md#batch_impairment_stores) |
| batch_impairment_rules | BatchImpairmentRule | 批次归属生效日及显式/隐式来源，批次/日期唯一 | [库存数据库](../modules/inventory/database.md#batch_impairment_rules与batch_impairment_rule_stores) |
| batch_impairment_rule_stores | BatchImpairmentRuleStore | 每段归属的均分店铺，复合主键/外键 | [库存数据库](../modules/inventory/database.md#batch_impairment_rules与batch_impairment_rule_stores) |
| batch_impairment_bulk_receipts | BatchImpairmentBulkReceipt | 操作者和请求键唯一，保存原始逐批确认回执 | [回执字典](../modules/inventory/database.md#batch_impairment_bulk_receipts) |
| batch_change_logs | BatchChangeLog | 批次修改前后值、操作者和UTC时间 | [库存数据库](../modules/inventory/database.md) |
| sales | Sale | 商品出库、店铺、售价、成本、费用、利润 | [销售数据库](../modules/sales/database.md) |
| sale_cost_details | SaleCostDetail | 销售扣减原批次的审计明细 | [销售数据库](../modules/sales/database.md) |
| sales_import_batches | SalesImportBatch | 文件导入统计与撤销记录 | [销售数据库](../modules/sales/database.md) |
| settlement_entries | SettlementEntry | 结算原始行、幂等键、币种、汇率和待确认 | [销售数据库](../modules/sales/database.md) |
| settlement_entry_allocations | SettlementEntryAllocation | 组合组件、数量、销售关联 | [销售数据库](../modules/sales/database.md) |
| product_lines | ProductLine | 产品线主数据 | [主数据数据库](../modules/finance-masters/database.md) |
| stores | Store | 平台店铺、国家、币种、时区、主体 | [主数据数据库](../modules/finance-masters/database.md) |
| store_products | StoreProduct | 店铺商品与产品线的生效映射 | [主数据数据库](../modules/finance-masters/database.md) |
| platform_sku_mappings | PlatformSkuMapping | 平台 SKU 标识及启用状态 | [主数据数据库](../modules/finance-masters/database.md) |
| platform_sku_components | PlatformSkuComponent | 本地商品组件及每次销售倍数 | [主数据数据库](../modules/finance-masters/database.md) |
| accounting_periods | AccountingPeriod | 自动生成的自然月和快照版本 | [报表数据库](../modules/reports/database.md) |
| inventory_period_snapshots | InventoryPeriodSnapshot | 固化月末批次数量、成本及跌价结果 | [报表数据库](../modules/reports/database.md) |
| store_profit_loss_reports | StoreProfitLossReport | 单店单月人工项、备注及更新者 | [报表数据库](../modules/reports/database.md) |

## 关系图

图中的连接代表 ORM 外键引用方向和一对多关系；外键可空时关联是可选的。为可读性省略部分审计用户外键，完整字段见上述字典。

```mermaid
erDiagram
    stores ||--o{ sales_product_mappings : 销售映射版本
    sales_product_mappings ||--o{ sales_product_mapping_components : 组件
    products ||--o{ sales_product_mapping_components : 扣库商品
    stores |o--o{ users : 当前绑定
    users ||--o{ auth_sessions : 登录会话
    users |o--o{ inventory_batches : 创建
    products ||--o{ inventory_batches : 入库
    products ||--o{ inventory_stock_counts : 盘点对照
    users ||--o{ inventory_stock_counts : 保存盘点
    inventory_stock_counts |o--o| inventory_adjustments : 确认调整
    inventory_adjustments ||--o{ inventory_adjustment_lines : 批次明细
    inventory_batches ||--o{ inventory_adjustment_lines : 库存变动
    products ||--o{ product_impairment_rules : 规则历史
    products ||--o{ sales : 出库
    stores |o--o{ sales : 销售归属
    users |o--o{ sales : 录入
    sales ||--o{ sale_cost_details : 成本来源
    inventory_batches ||--o{ sale_cost_details : 被扣减
    inventory_batches ||--o{ batch_impairment_stores : 跌价归属
    stores ||--o{ batch_impairment_stores : 均分对象
    users |o--o{ sales_import_batches : 导入
    stores |o--o{ sales_import_batches : 文件归属
    sales_import_batches |o--o{ settlement_entries : 来源
    stores |o--o{ settlement_entries : 结算归属
    products |o--o{ settlement_entries : 单商品关联
    sales |o--o{ settlement_entries : 单销售关联
    settlement_entries ||--o{ settlement_entry_allocations : 组件分摊
    products ||--o{ settlement_entry_allocations : 组件
    sales |o--o{ settlement_entry_allocations : 出库关联
    stores ||--o{ store_products : 店铺SKU
    products ||--o{ store_products : 本地商品
    product_lines ||--o{ store_products : 产品线
    platform_sku_mappings ||--o{ platform_sku_components : 组成
    products ||--o{ platform_sku_components : 本地组件
    accounting_periods ||--o{ inventory_period_snapshots : 月末
    inventory_batches ||--o{ inventory_period_snapshots : 批次快照
    products ||--o{ inventory_period_snapshots : 商品
    stores |o--o{ inventory_period_snapshots : 店铺
    stores ||--o{ store_profit_loss_reports : 人工损益
    users |o--o{ sales_import_batches : 撤销
    users |o--o{ accounting_periods : 关闭快照期间
    users |o--o{ store_profit_loss_reports : 更新人工损益
```

财务增强另有8张表，清单/关系/约束统一见[财务增强字典](../modules/financial-control/database.md)。扩展业务审计表无外键，不计入业务关联图。既有关系图保留核心业务链，新表关系由模块字典引用，不把默认未启用的表当作目标库已有结构。

| 新增表（默认关闭） | ORM类 | 字段字典 |
| --- | --- | --- |
| inventory_cost_adjustments | InventoryCostAdjustment | [财务增强](../modules/financial-control/database.md#inventory_cost_adjustments) |
| inventory_cost_adjustment_lines | InventoryCostAdjustmentLine | [财务增强](../modules/financial-control/database.md#inventory_cost_adjustment_lines) |
| financial_expenses | FinancialExpense | [财务增强](../modules/financial-control/database.md#financial_expenses) |
| financial_expense_sources | FinancialExpenseSource | [财务增强](../modules/financial-control/database.md#financial_expense_sources) |
| financial_receipts | FinancialReceipt | [财务增强](../modules/financial-control/database.md#financial_receipts) |
| settlement_classifications | SettlementClassification | [财务增强](../modules/financial-control/database.md#settlement_classifications) |
| financial_report_versions | FinancialReportVersion | [财务增强](../modules/financial-control/database.md#financial_report_versions) |
| financial_audit_events | FinancialAuditEvent | [财务增强](../modules/financial-control/database.md#financial_audit_events) |

## 金额、库存和时间

- 批次/销售金额及成本为 DECIMAL(12,4)，结算金额通常 DECIMAL(16,4)，汇率 DECIMAL(18,8)，快照比率 DECIMAL(8,6)。业务计算使用 Decimal；HTTP 及 Excel 输出存在浮点转换，不能反推数据库精度。依据：[models.py](../../models.py)、[main.py](../../main.py)。
- 当前库存从 inventory_batches.remaining_quantity 汇总；历史库存按入库 quantity 减截止日前 SaleCostDetail 数量重建，不直接使用当前剩余数。后者不是完整库存流水，撤销会删除销售明细。依据：[reports.py](../../routers/reports.py)。
- users.store_id 可改变；新销售/导入/结算保存独立 store_id，批次没有独占store_id，跌价归属通过batch_impairment_stores手工多选；归属日规则优先，无历史且空选择才沿用创建人当前绑定。平台 SKU 映射也没有店铺外键。依据：[models.py](../../models.py)。
- 大多数时间列为无时区 DATETIME；月末自动任务使用 Asia/Shanghai，导入解析会移除时区信息；数据库/服务器统一时区仍需确认。依据：[accounting_periods.py](../../services/accounting_periods.py)、[sales.py](../../routers/sales.py)。
- 两张认证表显式使用 UTC 无时区 DATETIME，与财务日期口径分开；auth_login_transactions 为独立临时状态表，关系图不虚构其用户外键。每小时只清理过期认证记录，详见[认证字典](../modules/auth/database.md)。

## 约束与迁移

创建新库使用Base.metadata.create_all；database.init_db在财务开关关闭时排除新增8表，启用后允许创建，启用前仍需显式审核。既有库由 [migrate.py](../../migrate.py) 补兼容列、索引、表，并修复映射状态、回填历史导入批次。未发现 Alembic 或迁移版本表；DDL 不能假定与业务事务一样可整体回滚。

ORM 有外键的字段，在历史库通过 ALTER 添加时不一定同时补外键；sales_import_batches 的兼容建表 SQL 与 ORM 的外键定义也不完全一致。因此模型关系不等于实库约束。

SKU、用户名、批次号、source_key具有唯一约束；销售order_no仍为普通索引，新增可空order_claim唯一约束，由新订单首条明细占位、组合后续明细及历史记录为NULL。前置查重与数据库兜底共同使用，不回填历史，详见[销售字段字典](../modules/sales/database.md)。店铺、映射、规则及快照组合约束见各模块字典。

商品规则使用 delete-orphan 及 ON DELETE CASCADE；平台映射组件有 ORM 级联。其他历史关联不能默认安全级联。商品/用户删除可能被外键或 ORM 关联阻止，图片文件还可能先删除，修改此类行为必须核查上下游。依据：[models.py](../../models.py)、[products.py](../../routers/products.py)、[finance_masters.py](../../routers/finance_masters.py)。

migrations/ 中的历史字段脚本和批次创建人转移脚本均有数据库写入；mysql-init/init.sql 不由当前 Compose web 服务执行。维护前需读[运行文档](../../PROJECT_RUNBOOK.md)，核实目标环境并取得对应授权。认证加法型结构通过 create_all 和 users.is_active 兼容迁移创建；已验证独立本地库，不代表执行过生产迁移。
