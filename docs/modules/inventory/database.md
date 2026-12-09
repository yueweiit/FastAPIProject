# 入库模块数据表

本模块维护入库批次、批次日志、跌价归属、实盘记录和盘点调整流水。销售消耗字段见[销售数据库](../sales/database.md)，月末引用见[报表数据库](../reports/database.md)。

## inventory_stock_counts

来源：[models.py](../../../models.py)的InventoryStockCount。盘点按共享商品和日期记录，不代表店铺库存额度，也不修改批次或成本；同日修改追加版本。字段含义及权限见[盘点流程](workflow.md#人工盘点对照)。

| 字段 | 类型/约束 | 含义 |
| --- | --- | --- |
| id | Integer主键自增 | 不可覆盖记录ID |
| product_id | Integer非空，索引/FK products.id | 本地商品 |
| count_date | Date非空/索引 | 自然日日末对照日期 |
| revision | Integer非空 | 商品/日期内从1递增，与product_id/count_date唯一 |
| system_quantity | BigInteger非空 | 保存时可信的账面数量 |
| actual_quantity | BigInteger非空 | 人工实盘数；应用校验0–2147483647 |
| ledger_version | String(64)非空 | 截至盘点日数量日结与警示的SHA256，不含凭据 |
| batch_basis_version | String(64)可空 | 截止日逐批到货时间和结存的SHA256，旧版本无依据时为空 |
| counted_at | DateTime可空 | 当天实盘记录时的上海业务时间，用于调整后的补录界线 |
| request_key | String(64)非空唯一 | 请求幂等标识 |
| note | String(1000)非空，ORM默认空串 | 盘点备注 |
| created_by | Integer非空/FK users.id | 操作人 |
| created_at | DateTime非空，应用默认UTC | 保存时间，刷新后读取数据库实际精度 |

difference为actual_quantity−system_quantity的只读派生字段，不另存；查询库存变化时保留原记录。InnoDB/utf8mb4，商品/日期/版本唯一及请求键唯一兜底。无历史回填；[离线DDL脚本](../../../migrations/add_inventory_stock_counts.py)仅生成SQL，不连库。普通查询/保存发现缺表返回503；应用启动init_db也有建表及其他迁移/快照副作用，不作为只读预检，不自动执行生产DDL。

2026-10-29本地核验覆盖旧版盘点表的11个字段。已存在的旧表需按[结构准备](../../../PROJECT_RUNBOOK.md#盘点调整结构准备)补充可空列，历史结构核验见[本地盘点记录](../../../PROJECT_RUNBOOK.md#库存盘点与跌价2026-10-29)。

## inventory_adjustments 与 inventory_adjustment_lines

`inventory_adjustments` 按商品保存调整单。`stock_count_id` 唯一并引用盘点版本，冲销单以唯一的 `reversal_of_id` 引用原单。`occurred_at` 为上海业务时间。`before_quantity`、`after_quantity` 使用BigInteger，保存当时的商品总量，另保存操作人ID及姓名、原因和成本依据。可空 `request_fingerprint` 为操作者及确认/冲销请求的SHA256，用于核验重试是否与原单一致。

`inventory_adjustment_lines` 的调整单与批次组合唯一。批次外键及批次号用于追溯，`quantity_delta`、`before_quantity`、`after_quantity` 保存逐批变动。`unit_cost` 以DECIMAL(12,4)保存入账单价，`store_names`保存归属名称快照，`provision_transfer`为可空DECIMAL(22,4)。正数表示准备转出，负数表示冲回。原盘盈正数行对应新批次，回放从该批的入库数量建立基数。其余行作为数量事件。

可空 `sale_detail_watermark` 记录调整时批次已经过账的最大销售成本明细ID，无明细时为0，用于同批同秒回放排序。旧单空值沿用销售在调整之前的顺序。两表采用InnoDB及utf8mb4，追加保存。重复提交由唯一键兜底，业务库存及流水同事务写入。[离线DDL生成脚本](../../../migrations/add_inventory_adjustments.py)支持新增与扩列，原记录按可空字段兼容。

## inventory_batches

来源：[models.py](../../../models.py) 的 `InventoryBatch`。

| 字段 | ORM 类型 | 可空 | 含义 | 约束与默认 |
| --- | --- | --- | --- | --- |
| `id` | `Integer` | 否 | 自增主键 | 主键 |
| `product_id` | `Integer` | 否 | 本地商品关联 | 索引；ForeignKey('products.id') |
| `batch_no` | `String(64)` | 否 | 批次编号 | 唯一 |
| `quantity` | `Integer` | 否 | 数量；业务含义见本表说明 | — |
| `remaining_quantity` | `Integer` | 否 | 活动批次的当前余量；作废后保留作废前历史余量，不代表可售数量 | — |
| `unit_cost` | `DECIMAL(12, 4)` | 否 | 原FIFO基准单价；有效成本另叠加调整层 | — |
| `purchase_price` | `DECIMAL(12, 4)` | 否 | 采购单价 | — |
| `dingtalk_order_no` | `String(64)` | 是 | 采购钉钉单号 | — |
| `total_amount` | `DECIMAL(12, 4)` | 是 | 采购总金额 | — |
| `shipping_cost` | `DECIMAL(12, 4)` | 否 | 整批头程费用 | Python 默认：0 |
| `shipping_cost_no` | `String(64)` | 是 | 头程费用单号 | — |
| `last_mile_cost` | `DECIMAL(12, 4)` | 否 | 整批尾程费用 | Python 默认：0 |
| `last_mile_cost_no` | `String(64)` | 是 | 尾程费用单号 | — |
| `other_cost` | `DECIMAL(12, 4)` | 否 | 整批其他成本 | Python 默认：0 |
| `other_cost_no` | `String(64)` | 是 | 其他费用单号 | — |
| `user_id` | `Integer` | 是 | 原始创建人；编辑者另存日志 | 索引；ForeignKey('users.id') |
| `shipping_date` | `DateTime` | 是 | 发货时间 | — |
| `arrived_at` | `DateTime` | 否 | 到货时间 | — |
| `created_at` | `DateTime` | 否 | 创建时间 | 数据库默认：func.now() |
| `voided_at` | `DateTime` | 是 | 管理员或运营作废时间，UTC无时区值；非空则不计可用库存 | 默认NULL |
| `voided_by` | `Integer` | 是 | 作废操作者ID快照 | 默认NULL，不设级联外键 |
| `void_reason` | `String(1000)` | 是 | 作废原因 | 默认NULL |
| `cost_basis` | `JSON` | 是 | 首次成本重述冻结的原quantity、unit_cost、四科目单位成本components | 默认空；仅服务端写入，后续不覆盖 |

复合唯一约束与索引（ORM 声明）：

```python
(Index('ix_inventory_batches_arrived_at_id', 'arrived_at', 'id'), Index('ix_inventory_batches_product_arrived_at', 'product_id', 'arrived_at'))
```

## 数据约束和归属

quantity为当前更正后的入库数量，remaining_quantity为当前余量；更正保留quantity−remaining_quantity及实际出库明细一致。cost_basis.quantity保留冻结时的原分摊依据，不随更正变化。数据库没有统一非负CHECK，路由/FIFO/撤销事务共同保证一致性。batch_no唯一。

作废不清零remaining_quantity，也不删除SaleCostDetail、InventoryPeriodSnapshot或InventoryCostAdjustmentLine；这些字段保留原始追溯值。当前可售库存及动态存货计算必须过滤voided_at非空的批次，避免把原余量重新出售。既有快照/月度版本保持不变。三列为可空加法迁移，历史批次默认活动；离线DDL见[add_batch_void_fields.py](../../../migrations/add_batch_void_fields.py)，兼容补列见[migrate.py](../../../migrate.py)。

user_id保存创建人，可为空；批次没有独占store_id、仓库ID、关税独立列。跌价归属另存关联表，不替代创建人或销售店铺。total_amount用于计算purchase_price；成本单号不参与计算。已售成本重述的原构成由cost_basis独立冻结，不再按最近目标金额重新分配旧FIFO成本。

## batch_impairment_stores

`BatchImpairmentStore`保存批次跌价金额的手工均分对象。batch_id和store_id组成主键，均为非空Integer，分别外键引用inventory_batches.id、stores.id；另有(store_id,batch_id)索引，InnoDB/utf8mb4。不存固定店铺数量、比例或金额，不参与FIFO。入库可待分配，库存页管理保存须至少一家；不新增表或回填旧记录；已有停用店铺可保留，但不允许新增停用对象。被引用店铺拒绝删除。

AssignedBatch.edit_version包含排序后店铺ID及归属日规则；修改/作废先锁批次、成本层、当前关联、历史规则及其关联行，店铺校验按ID共享锁当前读。变更与日志同事务，日志记录前后ID/名称和完整生效历史。范围见[流程](workflow.md#批次跌价归属)，旧版本/快照不重写。当前关联离线DDL见[add_batch_impairment_stores.py](../../../migrations/add_batch_impairment_stores.py)，仅生成SQL，不执行或回填。新表为默认基础结构，不依赖财务增强开关，目标库部署需先核验。

## batch_impairment_rules与batch_impairment_rule_stores

| 表/字段 | 类型与约束 | 含义 |
| --- | --- | --- |
| batch_impairment_rules.id | Integer自增主键 | 一条归属日规则 |
| batch_id | Integer非空外键inventory_batches.id，索引 | 所属批次 |
| effective_date | Date非空，与batch_id联合唯一 | Asia/Shanghai生效自然日 |
| is_explicit | Boolean非空，默认True | 手工指定或创建人绑定推导；隐式归属保留旧跨店异常规则 |
| batch_impairment_rule_stores.rule_id | Integer外键batch_impairment_rules.id，复合主键 | 所属规则 |
| store_id | Integer外键stores.id，复合主键；(store_id,rule_id)反向索引 | 当日开始均分店铺，名称取主数据 |

规则无关联行表示当时无法确定店铺，不能推为0准备。按日修改保留基线和后续段；历史更正替换时间线，旧时间线保留在batch_change_logs前值中，不另建准备金额凭证。转移金额按全局回放及归属边界确定，不落同名金额列。新入库未分配写is_explicit=True但无店铺关联的基线，明确不沿用创建人绑定；旧批次首次编辑才建历史，无日规则时走当前关联/创建人绑定，不推造旧归属。离线DDL见[add_batch_impairment_history.py](../../../migrations/add_batch_impairment_history.py)，仅生成两表SQL。本轮未执行目标库建表；发布准备见[运行说明](../../../PROJECT_RUNBOOK.md#批次手工跌价归属新增结构)。

sale_cost_details、inventory_period_snapshots 引用批次，不能随意改历史成本、删除批次或通过直接 UPDATE 修复库存。库存主数量与按历史销售重建的数量需勾稽，撤销会删除相关明细。依据：[batches.py](../../../routers/batches.py)、[models.py](../../../models.py)、[sales.py](../../../routers/sales.py)。

InventoryBatch.edit_version是原持久化字段的基础摘要；AdjustedBatch另纳入调整明细指纹。均是API前置条件，不是数据库列或授权凭据。新cost_basis列是可空加法迁移，无历史回填，首次受保护成本编辑才冻结；DDL见[add_batch_cost_basis.py](../../../migrations/add_batch_cost_basis.py)，migrate.py兼容补列。原FIFO单价及财务调整分配的quantity不回写；接口见[编辑并发保护](api.md#编辑并发保护)。

## batch_impairment_bulk_receipts

批量确认回执独立保存。`actor_id` 和 `request_key` 为复合主键。同键的并发提交等待原事务完成，`request_fingerprint` 校验内容一致性，`items` 保存当次逐批结果，`created_at` 记录保存时间。回执与批次归属及逐批日志同事务写入，读取按当前操作者隔离。提交后发生的归属变更仍可以从对应修改记录查询，原回执保留当次结果。

新表采用InnoDB及utf8mb4。[离线脚本](../../../migrations/add_batch_impairment_bulk_receipts.py)生成建表 SQL，使用方式见[运行说明](../../../PROJECT_RUNBOOK.md#批量归属回执结构准备)。

## batch_change_logs

归属修改的前后快照含 `effective_impairment`，记录当时实际生效的状态、店铺ID及名称。旧批次沿用的归属按修改时的店铺绑定留痕，可在原绑定后来调整后继续核对。

库存工作台无新增表或持久化字段。opening_quantity/inbound/outbound/adjustment/closing_quantity及stock_status由批次、sales/sale_cost_details和已有日志只读派生，不写回remaining_quantity。日志用于恢复数量基数/调整，业务日期按当前记录；已撤销删除的销售不反推完整订单历史。字段与空值定义见[库存API](api.md#库存查看-api)。

来源：[models.py](../../../models.py) 的 `BatchChangeLog`；InnoDB/utf8mb4，独立于财务增强开关。应用只追加，不提供日志修改或删除接口；与批次修改同事务提交。

| 字段 | ORM 类型 | 可空 | 含义与约束 |
| --- | --- | --- | --- |
| id | Integer | 否 | 自增主键 |
| batch_id | Integer | 否 | 原批次ID，故意不设级联外键 |
| batch_no | String(64) | 否 | 当时批次编号快照 |
| action | String(16) | 否 | 稳定操作码：update或void |
| actor_id | Integer | 否 | 操作者ID快照，无用户删除级联 |
| actor_username | String(64) | 否 | 当时用户名 |
| actor_role | String(16) | 否 | 当时角色编码 |
| before_values | JSON | 否 | 修改前批次字段；金额字符串、业务日期ISO原值 |
| after_values | JSON | 否 | 数据库实际保存精度的修改后字段 |
| created_at | DateTime | 否 | 应用写入UTC无时区值；API明确标注UTC偏移 |

复合索引 `ix_batch_change_logs_batch_id_id(batch_id,id)` 服务按批次倒序分页。保存原创建人字段但不包含密码、Token或用户敏感配置；批次/账号删除后日志保留。上线前只审核/增加此表，不回填历史修改、不更新既有批次数据；离线DDL见 [add_batch_change_logs.py](../../../migrations/add_batch_change_logs.py)。

盘点记录外键引用的商品/操作人不能删除，接口返回409；账号可停用，历史版本继续保留。并发外键冲突由数据库兜底。
