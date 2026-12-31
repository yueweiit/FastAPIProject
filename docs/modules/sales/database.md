# 销售与结算数据表

销售响应的`exchange_rate_store_id`与`exchange_rate_policy`仅为只读核算元数据，不是数据库列；用于核对原始导入归属与销售有效取率归属、识别旧接口。不会回填或清空已有店铺、汇率、库存和成本，契约见[API](api.md)。

2026-11-24：未新增结构。指定赠品正常写入 Sale、SaleCostDetail 并扣减批次库存，原始 FIFO 成本凭据保留。`settlement_entries.raw_data._financial_classification=income_only_gift` 是应用生成的财务免成本标记，不属于仅结算原因；可信精确清单位于 [income_only_orders.json](../../../services/income_only_orders.json)，不接受导入文件伪造元字段。未写标记的历史匹配来源亦可只读识别，不回写历史已出库数量和成本。旧 `_settlement_only_reason=income_only_gift` 且尚未关联出库的来源可通过待确认接口正常出库，成功后移除旧原因并保存财务分类。`income_only` 是响应字段，不是数据库列。核算日期和兼容范围见[流程](workflow.md#指定赠品代发及订单创建月2026-11-24)。

## non_inventory_sku_rules

来源：`models.NonInventorySkuRule`，基础结构，不依赖财务增强开关。`id` INT主键；`store_id` INT非空/索引/关联stores；`platform_sku_id` VARCHAR(128)非空；两者以`uq_non_inventory_store_sku`唯一。`is_active` BOOL非空/默认1，`reason` VARCHAR(500)非空；`created_by` INT非空关联users，`created_at` DATETIME非空默认当前时间。匹配使用店铺ID和平台SKU ID，不用原因或自然语言名称作业务分类。当前仅授权维护脚本写规则，无新增前端配置接口。有规则的店铺删除返回409 store_has_non_inventory_rules，可停用；被规则引用的创建人沿用用户删除的外键409保护。

离线DDL：`migrations/add_sales_classification.py --write-sql <path>`。已有数据库须先核验并增加`sales.business_metadata JSON NULL`及规则表，再加载新版。生产DDL不能通过事务回滚，不能启动应用替代预检；回退需保留分类并使用兼容代码。

2026-11-25核算统一不新增表/列或迁移：SettlementEntry的原汇率字段保留导入凭据；销售响应的同名汇率字段改为读取报表店铺/月设置的只读投影，新增月份/模式/状态/暂估仅为API字段，见[接口契约](api.md)。历史数据不批量改写。

本模块维护销售、FIFO 明细、文件导入、原始结算和组件分摊。字段类型/默认基于 ORM，实际数据库约束需核验。通用关系见[数据库总览](../../knowledge/database.md)。

实际出库继续由Sale.product_id、SaleCostDetail及SettlementEntryAllocation保存。新店铺销售映射增加下述两表；来源SKU/名称/规格、数量和财务字段仍原样保存在SettlementEntry及raw_data，历史不回填。

规格展示仍复用SettlementEntry.sku_name及Product.specification当前资料，文件可选本地规格列原样保留raw_data。新匹配/人工确认在raw_data._product_resolution保存method、version_id及实际本地product_id/sku/name/specification/multiplier快照，使用店铺映射时保存source_unit；人工确认新建映射另存saved_mapping_version_id（不冒充当次生效版本）。旧记录无快照保持缺失；列表/Excel本地规格当前值不等于历史快照。规格本身不改变已有来源事件键。

产品名展示兼容旧文件：优先读取raw_data中的“产品名”，缺列或空值时使用已有关联的Product.name；无关联时保留SettlementEntry.product_name。历史保存的平台标题仍由source_product_name返回，现存product_name/raw_data、销售关联、成本与库存均不回填。列表、单条详情和导出规则见[销售流程](workflow.md#分组台账与字段计算说明)。

非赔付退款/调整识别成功时沿用SettlementEntry.product_id（仅单一商品）及SettlementEntryAllocation.product_id/multiplier/quantity保存归属，sale_id为空，组件数量保留来源符号；不创建Sale或SaleCostDetail，不改变批次剩余数。识别失败不保留部分关联；多商品退款无金额分摊时保持未分配产品线。此关联用于查询归属，不能作为库存恢复依据，历史空归属不自动回填。

新导入的正来源数量纯运费/退款冲账在 SettlementEntry.raw_data 保存应用元字段 `_settlement_only_reason`，值为 shipping_adjustment、goods_refund 或 amount_adjustment。命中店铺非实物规则时写入 non_inventory。标记用于区分库存影响，保留原始交易类型和来源数量。此类行的 sale_id 及组件 sale_id 为空，公开响应沿用 settlement_adjustment 类型，实际出库数量为 0。公共财务事实查询及计数使用同一标记。导入时由系统生成该标记，文件中的下划线字段会被移除。识别边界见[导入流程](workflow.md#文件导入)。

手工补录复用SalesImportBatch（file_type=manual_settlement）及SettlementEntry，来源product_id/sale_id为空且不生成分摊。source_key使用manual:店铺ID:request_key占用现有唯一键，raw_data保存_manual_settlement及_manual_fingerprint用于来源识别与幂等内容校验。新补录保存仅结算标记`_settlement_only_reason=amount_adjustment`，启动修复也按手工补录批次识别已确认的旧记录。来源数量独立保存，响应出库数为0。

## sales_product_mappings

来源：[models.SalesProductMapping](../../../models.py)，基础表，不受财务增强/扩展审计开关控制。仅追加版本，历史不更新或删除。

| 字段 | 类型/约束 | 含义 |
| --- | --- | --- |
| id | INT主键自增 | 版本ID |
| store_id | INT非空、索引、FK stores.id | 店铺范围 |
| key_kind | VARCHAR(24)非空 | platform_sku / merchant_sku / product_name |
| key_value | VARCHAR(500)非空 | 来源原标识 |
| key_hash | VARCHAR(64)非空 | 规范化标识SHA256；避免数据库排序规则改变编码语义 |
| effective_from | DATE非空 | 按销售自然日生效 |
| source_unit | VARCHAR(32)非空、ORM默认份 | 来源数量单位，不自动换算 |
| is_active | BOOL非空、ORM默认true | 该版本是否允许匹配 |
| created_by | INT非空、FK users.id | 确认操作者 |
| created_at | DATETIME非空、数据库当前时间 | 保存时间 |

复合索引ix_sales_mapping_identity覆盖store_id/key_kind/key_hash/effective_from。同日允许追加版本，以ID决定顺序；在Store行锁内比较expected_version_id再追加，避免覆盖他人确认。停用版本有效时不回退旧版本。

## sales_product_mapping_components

来源：`models.SalesProductMappingComponent`。id为INT自增主键；mapping_id为非空INT/索引/FK sales_product_mappings.id；product_id为非空INT/索引/FK products.id；multiplier为非空INT，应用校验正整数及合并后上限2147483647。同版本/商品以uq_sales_mapping_product唯一。两表声明InnoDB/utf8mb4；引用商品或店铺不能物理删除，保留全部版本依据。

离线DDL由[migrations/add_sales_product_mappings.py](../../../migrations/add_sales_product_mappings.py)生成，无数据库连接。旧PlatformSkuMapping/StoreProduct结构及API保留，不自动转换为已确认版本；启用前准备结构并成套发布，见[运行说明](../../../PROJECT_RUNBOOK.md#店铺销售映射与扣库预览2026-11-23)。

## sales

`order_no/order_claim`仍为原内部关联/防重标识，导入通常含订单ID及来源SKU；没有改写或回填。本轮新增的`display_order_no`仅是API派生展示字段，从结算raw_data明确保存的“订单ID/调整单ID”读取，无来源则回退保存编号，不新建数据库列或按连字符推断。内部成本分组不随显示编号合并。

来源：[models.py](../../../models.py) 的 `Sale`。

| 字段 | ORM 类型 | 可空 | 含义 | 约束与默认 |
| --- | --- | --- | --- | --- |
| `id` | `Integer` | 否 | 自增主键 | 主键 |
| `product_id` | `Integer` | 否 | 本地商品关联 | 索引；ForeignKey('products.id') |
| `user_id` | `Integer` | 是 | 业务创建人/操作人关联 | 索引；ForeignKey('users.id') |
| `store_id` | `Integer` | 是 | 店铺关联；具体归属见模块规则 | 索引；ForeignKey('stores.id') |
| `order_no` | `String(64)` | 否 | 销售订单标识 | 索引 |
| `order_claim` | `String(64)` | 是 | 新订单首条明细的全局占位；等于order_no，组合后续明细/历史记录为NULL | 唯一约束uq_sales_order_claim |
| `business_metadata` | `JSON` | 是 | 经确认的初始化分类及维护追溯；kind=opening_deduction，含maintenance_id/actor_id/at_utc/reason/previous_metadata | NULL兼容普通销售；不修改数量成本 |
| `quantity` | `Integer` | 否 | 数量；业务含义见本表说明 | — |
| `selling_price` | `DECIMAL(12, 4)` | 否 | 销售单价 | — |
| `total_cost` | `DECIMAL(12, 4)` | 否 | FIFO 销售总成本 | — |
| `platform_fee` | `DECIMAL(12, 4)` | 否 | 平台/其他费用金额 | Python 默认：0 |
| `profit` | `DECIMAL(12, 4)` | 否 | 持久化利润值 | — |
| `sold_at` | `DateTime` | 否 | 销售发生时间 | — |
| `created_at` | `DateTime` | 否 | 创建时间 | 数据库默认：func.now() |

复合唯一约束与索引（ORM 声明）：

```python
(Index('ix_sales_sold_at', 'sold_at'), Index('ix_sales_user_sold_at', 'user_id', 'sold_at'), UniqueConstraint('order_claim', name='uq_sales_order_claim'))
```

## sale_cost_details

来源：[models.py](../../../models.py) 的 `SaleCostDetail`。

| 字段 | ORM 类型 | 可空 | 含义 | 约束与默认 |
| --- | --- | --- | --- | --- |
| `id` | `Integer` | 否 | 自增主键 | 主键 |
| `sale_id` | `Integer` | 否 | 销售关联 | 索引；ForeignKey('sales.id') |
| `batch_id` | `Integer` | 否 | 库存批次关联 | 索引；ForeignKey('inventory_batches.id') |
| `quantity` | `Integer` | 否 | 数量；业务含义见本表说明 | — |
| `unit_cost` | `DECIMAL(12, 4)` | 否 | 单件成本 | — |

## sales_import_batches

来源：[models.py](../../../models.py) 的 `SalesImportBatch`。

| 字段 | ORM 类型 | 可空 | 含义 | 约束与默认 |
| --- | --- | --- | --- | --- |
| `id` | `Integer` | 否 | 自增主键 | 主键 |
| `user_id` | `Integer` | 是 | 业务创建人/操作人关联 | 索引；ForeignKey('users.id') |
| `store_id` | `Integer` | 是 | 店铺关联；具体归属见模块规则 | 索引；ForeignKey('stores.id') |
| `file_name` | `String(255)` | 否 | 来源文件名 | — |
| `file_type` | `String(32)` | 否 | order_detail 或 legacy_csv | — |
| `sheet_name` | `String(64)` | 是 | 来源工作表 | — |
| `total_rows` | `Integer` | 否 | 文件数据行数 | Python 默认：0 |
| `settlement_rows` | `Integer` | 否 | 保存的结算行数 | Python 默认：0 |
| `sales_created` | `Integer` | 否 | 生成销售数量 | Python 默认：0 |
| `skipped_duplicates` | `Integer` | 否 | 跳过的已导入事件数 | Python 默认：0 |
| `pending_confirmation` | `Integer` | 否 | 待确认行数 | Python 默认：0 |
| `result_snapshot` | `JSON` | 是 | 文件导入当时的完整结果；统计、警告及待确认行原因 | 历史无快照为NULL；ORM延迟加载，详情接口按需读取 |
| `status` | `String(24)` | 否 | 业务状态；见流程文档 | 索引；Python 默认：'completed' |
| `imported_at` | `DateTime` | 否 | 导入时间 | 数据库默认：func.now() |
| `rolled_back_at` | `DateTime` | 是 | 撤销时间 | — |
| `rolled_back_by_user_id` | `Integer` | 是 | 撤销操作者 | ForeignKey('users.id') |

`result_snapshot`由[routers/sales.py](../../../routers/sales.py)的`_import_sales_file`在原事务提交前写入，形状为[schemas.py](../../../schemas.py)的`SalesImportResponse`；`warnings`保存全部提示，`pending_details`按`SalesImportError`形状保存来源行号、原因和订单标识。待确认重试和文件撤销不覆盖快照；列表默认不读取该JSON，不重建已撤销的结算来源。历史NULL表示没有保存，不能解释为没有警告。加列兼容及离线DDL见[运行说明](../../../PROJECT_RUNBOOK.md#销售导入结果回看2026-11-23)。

待确认重新处理仍使用现有表。`SettlementEntry.mapping_status/mapping_error`随原行处理更新，原source_key、原始业务字段、日期/数量/金额及固化汇率不覆盖；确认组件与销售关系替换原待确认分配。`SalesImportBatch.sales_created`累加此次新增明细数，`pending_confirmation`在导入头锁内按现存待确认行重算，原导入人/文件/导入时间及结果快照保留。

`SettlementEntry.raw_data`保留原键，并由服务端维护`_pending_resolution`（人工确认组件product_id/multiplier及操作人/上海时区时间）、`_pending_last_attempt`（最后处理前后原因）、`_pending_resolution_history`（人工确认与完成的操作记录）。这些内部键不接受Excel原始列写入；人工组件仅影响本行，库存不足仍保存选择供下次重试。记录随原来源撤销删除，不是独立不可变审计台账；旧月度版本仍保持原payload。字段入口见[schemas.py](../../../schemas.py)，事务与上游保护见[流程](workflow.md#待确认与文件撤销)。

复合唯一约束与索引（ORM 声明）：

```python
(Index('ix_sales_import_batches_imported_at', 'imported_at'), Index('ix_sales_import_batches_user_imported_at', 'user_id', 'imported_at'))
```

## settlement_entries

来源：[models.py](../../../models.py) 的 `SettlementEntry`。

| 字段 | ORM 类型 | 可空 | 含义 | 约束与默认 |
| --- | --- | --- | --- | --- |
| `id` | `Integer` | 否 | 自增主键 | 主键 |
| `source_key` | `String(128)` | 否 | 事件幂等键 | 唯一 |
| `source_file` | `String(255)` | 是 | 来源文件名 | — |
| `source_sheet` | `String(64)` | 是 | 来源工作表 | — |
| `source_row_number` | `Integer` | 否 | 来源行号 | — |
| `settlement_id` | `String(128)` | 是 | 平台结算单 ID | 索引 |
| `payout_id` | `String(128)` | 是 | 平台付款 ID | 索引 |
| `order_id` | `String(128)` | 否 | 平台订单/调整单 ID | 索引 |
| `related_order_id` | `String(128)` | 是 | 相关订单 ID | — |
| `platform_sku_id` | `String(128)` | 否 | 平台 SKU ID | 索引 |
| `product_id` | `Integer` | 是 | 本地商品关联 | 索引；ForeignKey('products.id') |
| `sale_id` | `Integer` | 是 | 销售关联 | 索引；ForeignKey('sales.id') |
| `store_id` | `Integer` | 是 | 店铺关联；具体归属见模块规则 | 索引；ForeignKey('stores.id') |
| `import_batch_id` | `Integer` | 是 | 文件导入批次关联 | 索引；ForeignKey('sales_import_batches.id') |
| `mapping_status` | `String(32)` | 否 | confirmed 或 pending_confirmation | 索引；Python 默认：'confirmed'；数据库默认：'confirmed' |
| `mapping_error` | `String(500)` | 是 | 映射/库存待确认原因 | — |
| `status` | `String(32)` | 是 | 业务状态；见流程文档 | — |
| `currency` | `String(8)` | 是 | 原币代码 | — |
| `transaction_type` | `String(32)` | 是 | 订单、退款、调整、赔付等来源交易类型 | — |
| `exchange_rate_to_cny` | `DECIMAL(18, 8)` | 是 | 原币兑换人民币的固化汇率 | — |
| `exchange_rate_date` | `Date` | 是 | 实际使用的汇率日期 | — |
| `exchange_rate_source` | `String(64)` | 是 | 汇率来源标识 | — |
| `settlement_date` | `DateTime` | 是 | 结算日期时间 | — |
| `order_created_at` | `DateTime` | 是 | 订单创建时间 | — |
| `delivered_at` | `DateTime` | 是 | 订单送达时间 | — |
| `quantity` | `Integer` | 否 | 数量；业务含义见本表说明 | Python 默认：0 |
| `product_name` | `String(500)` | 是 | 来源商品名称 | — |
| `sku_name` | `String(255)` | 是 | 来源 SKU 名称 | — |
| `settlement_total` | `DECIMAL(16, 4)` | 否 | 原币结算总金额 | Python 默认：0 |
| `net_product_sales` | `DECIMAL(16, 4)` | 否 | 原币净商品销售额 | Python 默认：0 |
| `net_shipping` | `DECIMAL(16, 4)` | 否 | 原币净运费 | Python 默认：0 |
| `taxes` | `DECIMAL(16, 4)` | 否 | 原币税费 | Python 默认：0 |
| `platform_commission` | `DECIMAL(16, 4)` | 否 | 原币平台佣金 | Python 默认：0 |
| `service_fee` | `DECIMAL(16, 4)` | 否 | 原币服务费 | Python 默认：0 |
| `sfp_service_fee` | `DECIMAL(16, 4)` | 否 | 原币 SFP 服务费 | Python 默认：0 |
| `per_item_fee` | `DECIMAL(16, 4)` | 否 | 原币按件成交费用 | Python 默认：0 |
| `tax_withholding` | `DECIMAL(16, 4)` | 否 | 原币代扣税款 | Python 默认：0 |
| `affiliate_commission` | `DECIMAL(16, 4)` | 否 | 原币联盟佣金 | Python 默认：0 |
| `creator_commission` | `DECIMAL(16, 4)` | 否 | 原币达人佣金 | Python 默认：0 |
| `creator_shop_ad_commission` | `DECIMAL(16, 4)` | 否 | 原币达人店铺广告佣金 | Python 默认：0 |
| `affiliate_shop_ad_commission` | `DECIMAL(16, 4)` | 否 | 原币联盟服务商店铺广告佣金 | Python 默认：0 |
| `gmv_max_ad_fee` | `DECIMAL(16, 4)` | 否 | 原币 GMV Max 广告费 | Python 默认：0 |
| `adjustment_amount` | `DECIMAL(16, 4)` | 否 | 原币调整金额 | Python 默认：0 |
| `customer_payment` | `DECIMAL(16, 4)` | 否 | 原币客户付款 | Python 默认：0 |
| `customer_refund` | `DECIMAL(16, 4)` | 否 | 原币客户退款 | Python 默认：0 |
| `raw_data` | `JSON` | 否 | 原始来源行 JSON；应按敏感数据管理 | — |
| `imported_at` | `DateTime` | 否 | 导入时间 | 数据库默认：func.now() |

复合唯一约束与索引（ORM 声明）：

```python
(Index('ix_settlement_entries_settlement_date', 'settlement_date'), Index('ix_settlement_entries_order_sku', 'order_id', 'platform_sku_id'))
```

## settlement_entry_allocations

来源：[models.py](../../../models.py) 的 `SettlementEntryAllocation`。

| 字段 | ORM 类型 | 可空 | 含义 | 约束与默认 |
| --- | --- | --- | --- | --- |
| `id` | `Integer` | 否 | 自增主键 | 主键 |
| `settlement_entry_id` | `Integer` | 否 | 结算行关联 | 索引；ForeignKey('settlement_entries.id') |
| `product_id` | `Integer` | 否 | 本地商品关联 | 索引；ForeignKey('products.id') |
| `sale_id` | `Integer` | 是 | 销售关联 | 索引；ForeignKey('sales.id') |
| `component_name` | `String(500)` | 否 | 组件名称快照 | — |
| `multiplier` | `Integer` | 否 | 每个来源商品包含的组件倍数 | Python 默认：1 |
| `quantity` | `Integer` | 否 | 数量；业务含义见本表说明 | Python 默认：0 |

复合唯一约束与索引（ORM 声明）：

```python
(UniqueConstraint('settlement_entry_id', 'product_id', name='uq_settlement_entry_allocations_entry_product'), Index('ix_settlement_entry_allocations_product', 'product_id'))
```

## 业务关系与数量

sales.quantity 是本地商品出库件数，sale_cost_details.quantity 是从单个批次扣减件数；同一 Sale 的明细数量之和应等于销售数量，成本之和应等于 total_cost。组合一行产生多个 Sale，settlement_entries.product_id/sale_id 可以为空，通过 allocations 关联，不代表必然映射失败。

页面及导出的四项成本、本行订单展示总成本和出库商品跌价为只读派生值，不新增销售列或成本快照，也不回填历史。四项基于保存的FIFO明细、批次原成本/冻结依据及财务追溯层；跌价基于同商品全局历史数量层回放。API字段与空值语义维护于[API](api.md#销售台账导出)，计算、精度及归属边界见[流程](workflow.md#出库成本拆分与跌价参考)。

settlement_entries.quantity 为平台来源数量，可为负数；allocations.quantity 是乘倍数后的组件数量。sales_import_batches.sales_created 是生成的销售记录数，不是源行数，也不是售出件数。

## 店铺、幂等和审计

新销售/结算/导入保存 store_id，用户后续改绑不更改它；管理员无店铺导入仍可能为空。旧销售根据创建人当前绑定进行兼容查询，旧结算的 store_id 是否完整需核实。

source_key 全局唯一，不含店铺维度；order_no 普通索引且非唯一，组合销售可共享订单号。新订单通过order_claim唯一索引兜底，NULL可有多条；只由首条明细占位，同一事务回滚/撤销删除销售会释放占位。迁移只补可空列和唯一索引，不回填历史记录；历史order_no查重仍保留。allocations 的 (settlement_entry_id,product_id) 唯一，避免同来源行重复组件；批次删除和撤销必须保留/正确处理所有外键关系。

raw_data 保存原始行，不保存原文件内容；source_file/sheet/row_number 是追溯线索。撤销删掉结算、分摊、销售和成本明细，仅保留导入批次状态/统计/撤销人，并不保留完整被撤销业务行审计副本。成本字段和原币/人民币差异见[流程](workflow.md)。

依据：[models.py](../../../models.py)、[sales.py](../../../routers/sales.py) 的 _settlement_entry、rollback_sales_import。启动 [migrate.py](../../../migrate.py) 还回填历史导入批次、修复映射状态，实库与 ORM 外键可能不同。

单件五项、计算批次和整单汇总均为只读查询派生字段，无新增表/列/回填。来源粒度仍为Sale及SaleCostDetail，本地出库件数与平台来源数量的区别不变；本次未改变FIFO锁序、持久化成本及原币/人民币处理。
