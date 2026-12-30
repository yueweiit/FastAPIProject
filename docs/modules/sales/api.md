# 销售、导入及待确认 API

销售汇率只读元数据补充：`SaleResponse.exchange_rate_store_id`为有效取率店铺ID，可空，不改写持久化`store_id`；`exchange_rate_policy`为`store_month_report_v1`时才表明采用当前店铺/月报表口径，未经过该投影的响应默认空。`MonthlySalesSummaryResponse`也输出同一口径码，便于前端独立检测旧接口。新增字段不涉及DDL、写入或权限变更；原始导出与有效销售取率归属冲突时按[流程](workflow.md#组合金额与人民币)显式待核对，不能依据缺失元数据推测汇率。

2026-11-24：`SaleResponse` 新增默认 `false` 的只读 `income_only`，表示指定赠品财务免成本。已出库赠品仍返回 `business_kind=inventory_sale`、`record_type=sale`、正 Sale ID 及实际出库数量，商品成本/销售跌价为 0，单件成本和人民币单价留空，原金额及 `original_total_cost` 保留供追溯。未出库的来源沿用负结算 ID、结算记录类型及核算数量 0，来源数量另行保留；完成映射和 FIFO 出库后展示实际数量，不重复计收入。导入和待确认接口照常校验商品映射、库存、订单去重；无新增写入接口或 DDL。列表/月度/对账导出、平台结算核对统一优先订单创建日归月。规则和兼容边界见[流程](workflow.md#指定赠品代发及订单创建月2026-11-24)。

2026-11-10分类兼容：SaleResponse新增`business_kind=inventory_sale/opening_deduction/settlement`。列表、月度、导出及成本解释只取正常销售和原有独立结算；明确的初始化扣减保留单条详情供追溯，不计销量、损益成本或履约费。非实物规则命中后导入/待确认重试以原结算行确认，返回sales_created=0，金额/事件键保留，重复操作不再扣库。无新写入API或权限放宽。分类及规则的管理员维护见[流程](workflow.md#非实物结算与初始化扣减2026-11-10)。

前缀 /sales，共 20 个端点；非管理员敏感读取按当前绑定店铺。operator 撤销当前店铺文件，admin 可撤销全部。

| 方法与路径 | 处理函数 | 权限依赖 | 主要输入 | 响应 |
| --- | --- | --- | --- | --- |
| `POST /sales/import-preview` | preview_sales_import | admin/operator | file、store_id | 只读扣库计划、preview_token |
| `GET /sales/product-mappings` | list_sales_product_mappings | 按店铺授权的三种角色 | store_id | 全部版本、latest_version_id及组件资料 |
| `POST /sales/product-mappings` | create_sales_product_mapping | admin/operator | SalesMappingCreate | 新版本id及effective_from，201 |
| `POST /sales/pending-confirmations/preview` | preview_pending_confirmations | admin/operator | PendingRetryRequest | 只读扣库计划、preview_token |
| `POST /sales/import` | [import_sales_file](../../../routers/sales.py) | admin/operator | file、store_id | SalesImportResponse |
| `POST /sales/import-stream` | import_sales_stream → _import_sales_file | admin/operator | 同上；不接收导入月份 | NDJSON阶段进度与最终结果 |
| `GET /sales/imports` | [list_sales_imports](../../../routers/sales.py) | admin/operator/viewer | limit、可选status | list[SalesImportBatchResponse] |
| `GET /sales/imports/{import_batch_id}/result` | get_sales_import_result | admin/operator/viewer | import_batch_id | SalesImportResultResponse；当前批次信息及原始结果快照 |
| `GET /sales/imports/{import_batch_id}/export` | export_sales_import → _build_sales_export | admin/operator/viewer | import_batch_id | 本次导入的原始结算对账及拆分明细Excel |
| `POST /sales/imports/{import_batch_id}/rollback` | [rollback_sales_import](../../../routers/sales.py) | admin/operator | import_batch_id | SalesImportRollbackResponse |
| `POST /sales/manual-settlements` | create_manual_settlement | admin/operator | 店铺、来源字段、人民币金额、request_key | 不扣库存的结算补录SaleResponse |
| `POST /sales` | [create_sale](../../../routers/sales.py) | admin/operator | SaleCreate | SaleResponse |
| `GET /sales/pending-confirmations` | [list_pending_confirmations](../../../routers/sales.py) | admin/operator/viewer | page、page_size、reason、keyword | PendingConfirmationPageResponse |
| `GET /sales/pending-confirmations/export` | [export_pending_confirmations](../../../routers/sales.py) | admin/operator/viewer | reason、keyword | 筛选后的Excel文件 |
| `POST /sales/pending-confirmations/retry` | [retry_pending_confirmations](../../../routers/sales.py) | admin/operator | PendingRetryRequest | PendingRetryResponse |
| `GET /sales/monthly-summary` | [monthly_sales_summary](../../../routers/sales.py) | admin/operator/viewer | product_id、keyword、month、store_id | list[MonthlySalesSummaryResponse] |
| `GET /sales` | [list_sales](../../../routers/sales.py) | admin/operator/viewer | product_id、keyword、month、page、page_size、store_id | list[SaleResponse] \| SalePageResponse |
| `GET /sales/export` | [export_sales_records](../../../routers/sales.py) → _build_sales_export | admin/operator/viewer | product_id、keyword、month、store_id | 匹配来源及完整关联组件的对账Excel |
| `GET /sales/{sale_id}/cost-breakdown` | [sale_cost_breakdown](../../../routers/sales.py) | admin/operator/viewer | sale_id | SaleCostExplanationResponse：本行代入、FIFO批次及完整订单汇总 |
| `GET /sales/{sale_id}` | [get_sale](../../../routers/sales.py) | admin/operator/viewer | sale_id | SaleResponse |

## 订单号展示兼容

`SaleResponse`及`SalesOrderCostSummary`追加可空只读`display_order_no`，页面与Excel优先使用该字段，缺少时回退原`order_no`。导入来源明确保留`raw_data["订单ID/调整单ID"]`时返回原编号；手工/旧CSV或缺少来源时返回保存编号，不按连字符拆分。列表、单条、计算明细（含order_lines/order_summary）与导出一致。原`order_no`继续返回内部标识，读写接口、订单+SKU防重、店铺权限和汇总范围不变，不迁移/改写历史数据；不同来源SKU显示同一原订单号时仍是独立分组。

销售只读响应追加可空Decimal字段`source_row_net_product_sales`、`source_row_settlement_total`，直接读取关联原始结算行的原币净商品销售额与结算总金额。组合各组件重复展示完整来源行金额，不得跨组件累加；人民币金额仍按原有组件份额计算。无原始结算行时为null；缺失汇率不影响原币展示。独立退款、赔付及手工结算保留实际来源值；币种、报表核算汇率、实际报价日期及来源复用既有字段。GET /sales（数组/分页）、GET /sales/{id}、计算明细及导出一致；无写接口、数据库结构或权限变更；现行核算取率见下文。

2026-11-25汇率语义调整：`exchange_rate_to_cny/exchange_rate_date/exchange_rate_source`类型不变，销售只读响应改为当前有效的本店本月报表汇率，不再输出导入时逐日值。追加`exchange_rate_month`（YYYY-MM）、`exchange_rate_mode`（auto/manual）、`exchange_rate_status`（available/missing/month_not_closed/store_missing）、`exchange_rate_is_provisional`（bool）；手动值日期为空。`MonthlySalesSummaryResponse`追加`fx_provisional_count`，缺失汇率只传播到受影响非零金额及利润，已知零保持0。数组/分页、权限、筛选和来源分摊契约保持，历史无来源人民币销售仍可核算。Excel汇率列改名“核算汇率”，原列位置保持；两张对账表末尾追加核算月份，原始表另追加来源，手动暂估明确标注。原始行跟随已关联销售月份，跨多月关联无法用单一汇率时留空提示；独立/待确认行沿用业务日期优先级。原币金额及库存/FIFO均不修改。实现：[sales_report_currency.py](../../../services/sales_report_currency.py)及`_sale_reporting_context/_sales_financial_events`；回归：[test_sales_report_currency.py](../../../tests/test_sales_report_currency.py)。

原币核对另追加`allocated_net_product_sales`、`allocated_settlement_total`两个可空Decimal字段，分别为来源净商品销售额、结算总金额按完整组件份额分摊的本行值。分页或商品筛选不会把整行金额再次分配给单个组件；独立结算使用原值，赔付的净商品销售额保留原值，不用赔付结算额替换。只对相同币种且所有金额已知的记录合计，混合币种合计留空/页面显示不可合计。旧`source_row_*`字段保留整行参考值，标签标明“整行勿合计”；没有来源时均为null。Excel原32列位置保持，追加分摊两列。实现：`routers/sales.py::_sale_import_context/_build_sale_response/_financial_event_response`、`services/sales_export.py`；回归：`tests/test_sales_currency_reconciliation.py`。

## 待确认筛选与原记录处理

规格兼容字段：列表及单条销售响应追加可空字符串`source_specification`（原SKU名称）、`local_sku/local_product_name/local_specification`（已关联本地商品当前资料），不改变原display_name/product_id语义。无来源或关联时为null，历史空规格保持null。仅增加读取字段，不回填销售或库存；所依赖的既有products.specification须已准备，见[运行说明](../../../PROJECT_RUNBOOK.md#商品规格字段2026-11-23)。

待确认列表追加`requested_local_specification`，读取原raw_data中的可选本地规格列；`confirmed_components`保留原product_id/multiplier并追加可空sku/name/specification，供重新打开人工确认窗口识别同名商品。POST组件请求仍只提交product_id/multiplier，服务端按实际ID处理。预览、文件导入及原行自动重试共用SKU/本地SKU优先、无本地编码时唯一名称识别及已有店铺映射兼容规则；`resolution.method`分别为`local_sku`、`product_name`、`store_mapping`，原人工确认仍为`manual`。规格为可选校验，具体表头与组合边界见[导入流程](workflow.md#文件导入)。

GET及导出新增可选`reason`稳定码：stock_shortage/product_missing/product_ambiguous/expression_invalid/mapping_invalid/order_conflict/source_invalid/other；未知参数422。keyword最长255，匹配订单、SKU ID、产品名、SKU名称、文件名及原因文本。原page/page_size和店铺范围保持不变。列表追加reason_counts（权限/关键字范围的各分类数量），每项追加reason_code、confirmed_components（此前人工确认的product_id/multiplier）。旧字段仍保留；分类为动态字段，无DDL或历史回填。

POST请求可以传`entry_ids`（正ID、去重、1–200项），或省略ID并传reason/keyword处理当前可见筛选全部记录；后一种超过200条422 `pending_retry_too_large`，不会只处理前200条。显式ID不叠加筛选，任一不存在/无权访问404 `pending_not_found`，不部分越权执行。可选`components: [{product_id>0,multiplier:1..2147483647}]`最多50项，只允许恰好一个entry_id，表示确认该行本地组件；非法或已删除商品422。重复组件按商品ID合并，件数超过Integer范围仍待确认。

响应含confirmed_rows/pending_rows/skipped_rows/sales_created及逐行results（id、status=confirmed/pending/skipped、reason_code、message）。HTTP200不等于全部完成，需检查pending_rows；未解决业务原因保留原行并更新原因，已确认行重复请求只跳过。已撤销来源409 `pending_import_rolled_back`，来源并发变化409 `pending_source_changed`，唯一键/完整性竞态409 `pending_retry_conflict`且整次回滚。默认人工确认仅影响本行；save_mapping显式保存本店后续映射，不更改原source_key和金额/日期/汇率。原导入统计随成功结果更新，原文件撤销仍能恢复此次生成的销售库存；已有财务引用时按原保护拒绝物理撤销。事务、审计及不可变版本边界见[流程](workflow.md#待确认与文件撤销)。

新增静态`/sales-pending.js`供两份首页共用，先于后续销售加载使用；源脚本未加载时保留旧只读待确认展示。需要加载新增后端与脚本后才能使用筛选/处理功能，不通过启动服务执行预检。

## 店铺销售映射与扣库预览

`SalesMappingCreate`：store_id>0、key_kind=platform_sku/merchant_sku/product_name、key_value（1–500字符）、effective_from日期、source_unit（1–32字符，默认份）、components（1–50项，product_id>0，multiplier为1–2147483647）、is_active默认true、expected_version_id（首次null，修改传最新保存ID）、confirm_name_unique默认false。同商品合并倍数，编码去首尾空白，名称做NFKC/大小写/空白归一化；名称须显式确认本店名称及装量唯一。无更新/删除历史版本API。管理员指定有效店铺，运营限绑定店铺，viewer只读；版本变化409 sales_mapping_version_conflict，引用竞态409 sales_mapping_conflict。

GET版本组件含product_id/multiplier及当前sku/name/specification，每版latest_version_id按规范化标识计算。待确认列表追加mapping_identity（kind/value）及latest_mapping_version_id。`PendingRetryRequest.save_mapping`仅与单条entry_ids及明确components同时使用，含effective_from/expected_version_id/source_unit/confirm_name_unique；无有效标识或名称未确认422，版本冲突409。映射、来源、FIFO及可选审计同事务提交/回滚。

两个preview接口复用提交解析/库存分配，返回rows（来源行/订单/商品/数量，status=deduct/pending/settlement、reason、resolution、本地组件所需/可用/预计扣量）、跳过数量或结果及preview_token。只读后回滚释放事务，不保存业务数据，不查外部汇率。格式/重复订单错误沿用400；空待确认筛选返回可确认空计划。

页面必须先预览；原import/import-stream可附multipart preview_token，retry可附JSON preview_token。签名绑定用户、店铺/请求、文件/来源状态和实际计划，有效15分钟；无效400 sales_preview_invalid，变化/过期409 sales_preview_changed。不带token的旧请求兼容，但采用新安全匹配规则。共用静态入口`/sales-deduction-preview.js`，无新依赖。

## 导入历史状态筛选

`GET /sales/imports`可选`status=completed/rolled_back`，对应页面“成功/已撤销”；不传时仍返回全部状态，保持旧调用兼容，非法值返回422。`limit`仍为默认20、范围1～100；查询先按店铺权限和状态筛选，再按`imported_at/id`倒序取最近记录。成功表示导入已提交且未撤销，允许仍有待确认明细；不以`pending_confirmation=0`过滤，也不排除历史无结果快照的批次。

页面默认请求`status=completed&limit=30`，可切换全部或已撤销。响应字段、数组形状、店铺权限及快照延迟加载保持不变；只读查询不触发导入、FIFO或库存写入。无需数据库结构变更。

## 导入结果回看

`GET /sales/imports/{import_batch_id}/result`返回原`SalesImportBatchResponse`字段及可空`result`。外层统计为当前批次信息；`result`为文件导入当时的`SalesImportResponse`，包含全部`warnings`、`errors`及新增`pending_details: [{row, message, identifier}]`，重试和撤销不会改写。历史或手工结算无快照时`result=null`，前端须提示无法还原，不能把现有统计当成原始成功结果。

同原导入历史权限：管理员可读全部；运营和查看者仅可读当前绑定店铺，未绑定403，不存在或越店404 `sales_import_result_not_found`。已撤销批次允许回看，仍返回`status=rolled_back`。仅SELECT，响应`Cache-Control: private, no-store`，不扣库、不写来源或重新计算FIFO；历史列表保持原契约，不加载快照JSON。

两个导入入口的成功响应均兼容追加`pending_details`，新快照在原导入事务内保存。失败仍整体回滚、不新增失败历史。须先准备可空`result_snapshot`字段并加载新后端及静态脚本，见[运行说明](../../../PROJECT_RUNBOOK.md#销售导入结果回看2026-11-23)。

## 导入进度流

页面调用`POST /sales/import-stream`，原`POST /sales/import`的JSON契约不变，两者共用`_import_sales_file`，无新增业务表。Cookie/CSRF及admin/operator权限沿用原依赖；管理员必须指定有效店铺，运营只能导入绑定店铺。认证/请求校验失败可直接返回HTTP错误；开始流后HTTP状态为200，必须读取最后一行`type=result`的`status/data`判断业务结果，不能凭HTTP 200判断导入成功。

响应为`application/x-ndjson`，每行一个JSON：`type=progress`含稳定阶段码`parsing/validating/exchange_rates/inventory/writing/committing`及可空`processed/total`；行数表示本阶段真实处理行数，不是预计耗时或已提交数量。`keepalive`仅保活。最终`result`包含业务HTTP状态和原SalesImportResponse或错误体；仅事务提交成功后产生成功结果。失败不发送成功结果，校验/权限/冲突/汇率失败沿用400/403/409/502。系统异常返回500 `sales_import_failed`，不返回异常内部数据。

上传字节在请求结束前读完；独立任务自持数据库会话，沿用原行锁顺序、幂等及整批事务。慢客户端的旧进度合并，不阻塞库存事务。浏览器断线/退出只失去实时进度，已受理任务可继续；无后台任务列表/断点续传接口，须在导入历史核对结果后决定是否重试，前端不会自动重传。进度不是持久化作业队列，服务重启后以实际数据库结果及导入历史为准。

文件按原日期自动归月：库存销售以订单创建日期、缺少时结算日期；独立结算同样优先订单创建日期、缺少时结算日期、均缺少时导入时间。页面month只用于查询/导出，不覆盖文件日期。同一文件可跨月，不能根据当前查询月份过滤上传行。

## 手工销售与查询口径

统一搜索框“商品名称 / SKU / 订单号”继续使用原`keyword≤255`，支持完整或部分原始订单号，不新增参数。商品销售同时匹配本地名称/SKU、来源SKU/产品名及来源订单号（order_id和raw_data明确保存的编号），并保留内部Sale.order_no/手工旧编号查询；独立退款、调整、赔付及手工结算也按原订单号匹配。列表（数组/分页）、月度统计、Excel记录及导出计数复用筛选，month/product_id和服务端店铺范围继续共同生效；不因搜索订单号放宽权限或改变内部成本分组。

已作废批次的原销售仍出现在列表与详情，cost_details和total_cost保留原始追溯金额；SaleResponse.cost_status=`needs_review`、cost_review_reason列出批次号，profit_cny留空。monthly-summary新增cost_review_count，受影响月份保留原销售成本展示但gross_profit_cny留空；不能将显示的历史成本当作已核准金额。原Sale.profit、成本明细和旧月度版本均不改写。依据：[sale_cost_context](../../../services/cost_layers.py)、[sales.py](../../../routers/sales.py)。

SaleCreate：product_id、order_no、quantity>0；store_id 可在模型层为空，但路由要求有效店铺，非管理员使用绑定店铺。selling_price/platform_fee 默认0且≥0，sold_at 可省略。订单号最大64、strip 后不能为空，前置查询已存在订单号返回400，并发占位/数据完整性冲突返回409且回滚；截至销售日可用库存不足返回400。到货日按自然日比较，不能使用销售日之后的批次。order_claim仅为数据库内部字段，不增加请求或响应字段。

GET 列表及 monthly-summary 支持 product_id、keyword≤255、month=YYYY-MM；列表还支持 page/page_size。monthly-summary 按全部筛选结果汇总，不只是当前页，返回数量、人民币收入/成本/费用/毛利、fx_missing_count及新增settlement_event_count。未关联出库的退款/调整/赔付事件纳入金额，不增加销售单数或数量；同事件只计一次。

`monthly-summary` 的 `sales_revenue_mxn` 为可空 Decimal，沿用人民币收入列的业务日期、筛选、收入归集和组件份额，只累计来源币种为 MXN 的原币金额。缺失汇率时原币仍可核对，月内没有 MXN 来源金额时返回 null。

SaleResponse 包含原始金额、*_cny 字段、汇率依据、店铺和 cost_details。分页/数组列表均包含独立财务事件：赔付record_type=compensation_income，其他退款/调整为settlement_adjustment，负id、quantity=0；不是sales主键，不能调用GET /sales/{sale_id}。物流/平台/物料赔付以结算总金额乘固化汇率计入收入，负数冲减收入、费用为0；缺失汇率仍返回null。先合并完整结果再分页；月度统计采用相同事件取数。商品筛选仅归属明确单一product_id的事件；组合份额未定的事件保留全店汇总，不猜测商品分摊。

新导入的非赔付退款/调整共用商品识别规则，通过明确编码、已有确认映射或无编码时唯一名称保留可靠的单一product_id，因而纳入product_id/本地SKU筛选、月度统计及相同条件导出；识别不到仍接受为未归属结算，不强制商品匹配。组件关联不等于库存出入库，返回实际出库数量仍为0，来源数量保留原值。手工结算补录继续不关联商品，见[导入流程](workflow.md#文件导入)。

## 销售台账导出

上述三个只读接口共用可选 `store_id`。管理员省略时沿用全部店铺，指定时仅查看所选店铺，包括可追溯的历史记录。非管理员由账号绑定决定店铺范围，无绑定返回 403。单店台账及月度统计按与普通对账导出一致的结算来源归属匹配关键词、计算收入和费用。普通导出同时限制原始结算和展开后的出库明细、整单汇总，管理员单店文件名带 `store_<id>`。批次导出沿用导入批次范围。

列表（分页/数组）、`GET /sales/{sale_id}` 及手工销售响应在 `SaleResponse` 增加以下只读字段，旧字段和结构兼容，无数据库迁移；规则见[成本流程](workflow.md#出库成本拆分与跌价参考)。

| 字段 | 类型/精度 | 含义 |
| --- | --- | --- |
| `purchase_cost_cny` | Decimal / null，分 | 本行采购成本 |
| `head_shipping_cost_cny` | Decimal / null，分 | 本行头程成本 |
| `last_mile_cost_cny` | Decimal / null，分 | 本行尾程成本 |
| `other_cost_cny` | Decimal / null，分 | 本行其他入库成本，与平台其他费用分开 |
| `order_total_cost_cny` | Decimal / null，分 | 四项展示金额之和，本行总成本；原 `total_cost` 仍为完整精度 |
| `cost_breakdown_review_reason` | string / null | 原始构成/明细缺失、不一致或作废的拆分待核对说明 |
| `impairment_cny` | Decimal / null，完整计算精度 | 出库商品按销售当月经过天数计算的跌价参考金额，独立于成本及毛利 |
| `impairment_policy` | string / null | `sale_month_elapsed_v1`表示已采用当月公式；缺少口径码的旧响应不能按新公式展示 |
| `impairment_review_reason` | string / null | 跌价待核对或历史规则推定说明，已知参考金额也可附说明 |

非库存事件上述金额为0；有出库但未知的分项/跌价为null。字段按实际本地组件数量计算，不对组合订单重复返回整单总额；不得把 `impairment_cny` 直接作为销售店铺跌价费用或准备转销。服务端先校验现有店铺权限，只读取获准销售引用的批次及商品类型历史；公式及缺历史兼容见[出库成本流程](workflow.md#出库成本拆分与跌价参考)。

2026-11-26起，跌价天数按`SaleResponse.sold_at`的自然日减同月1日计算；来源订单创建日仍用于选择原商品类型。来源创建日缺失或冲突时，`impairment_cny`及明细的`order_date/product_type/daily_rate`为null，通过`impairment_review_reason`说明；已知销售日、月初、当月天数与成本继续展示。手工、无履约来源的历史销售和legacy_csv使用显式保存日期选类型。原`sold_at`及核算月份不重写，异常日期不猜测。

`GET /sales/export`沿用列表的`month=YYYY-MM`、`keyword≤255`和可选`product_id>0`筛选；月份为空导出全部月份，keyword首尾空白忽略，商品ID与关键字按AND组合。没有page/page_size限制，不按当前页截断。admin读取全部店铺，operator/viewer固定当前绑定店铺，无绑定403；不接受以store_id切换范围。静态路径先于`/{sale_id}`注册，不改变已有详情接口。

接口以`list_sales`不分页响应为起点，批量补入同范围待确认来源、展开每个来源的完整获准组件；原列表/月度接口不变。保存汇率、成本追溯及独立事件计算仍复用原服务。原始行及展开后明细分别检查20,000条上限，超限422 `sales_export_too_large`（含max_rows），不截断；仅待确认也能导出，真正空结果404 `sales_export_empty`。非法月份沿用400/422，商品ID或关键字长度错误422。筛选扩展和日期规则见[流程](workflow.md#销售台账导出)。

两种导出均以本次获准的SettlementEntry ID集合限制拆分金额及来源字段，覆盖直接关联和分摊关联；已有列表行同样重建，空集合不回退无范围查询。`_sale_import_context/_sale_response_rows/_order_cost_data`的内部可选`source_entry_ids`仅供导出使用，其他接口默认行为不变。多来源共用销售或缺失/无权组件时，首表出库明细数、实际件数及相关合计为null；第二表仍按销售ID保留一次实际数量。来源名称保持原始字段语义，详见[导出流程](workflow.md#销售台账导出)。

`GET /sales/imports/{import_batch_id}/export`仅按获准导入批次取数，忽略页面筛选；非管理员必须有绑定店铺，批次须属于该店铺，关联来源与销售也分别检查店铺范围。未绑定403、不存在/无权访问404 `sales_export_batch_not_found`、已撤销409 `sales_export_batch_rolled_back`。全部重复跳过的有效批次返回带说明的空工作表；文件名`sales_import_ID.xlsx`。没有新增数据库字段或写入操作。

2026-11-23起，文件默认打开第一张“原始结算对账”（29列），第二张“销售拆分明细”（44列），另保留“说明”“字段口径说明”“订单汇总”。原拆分表前34列金额位置保留，第3/4列明确改为本地商品SKU/名称，来源字段移至追加的追溯列；规格支持在原始表第28–29列追加来源规格/导入指定规格，在拆分表第42–44列追加本地规格/来源规格/导入指定规格，不移动旧列。使用旧工作表名或固定列数的外部脚本须适配。关联编号以E+结算ID标识原始行，无来源历史销售用S+销售ID；明细编号以S+销售ID或F+独立结算ID标识，两表保留来源文件/工作表/行号并支持跳转。单价、汇率不合计，未知金额及对应合计留空，原币只在同币种且完整时合计；所有业务文本按字面量写入。附件名仍为`sales_YYYYMM.xlsx`/`sales_all.xlsx`，MIME仍为application/vnd.openxmlformats-officedocument.spreadsheetml.sheet。

两种导出的成功文件响应均带`X-Sales-Impairment-Policy: sale_month_elapsed_v1`，值来自运行中销售跌价计算模块的`SALES_IMPAIRMENT_POLICY`，与JSON响应的`impairment_policy`同源；不从磁盘字段说明或当前列表推定。保留原MIME、附件名和`Cache-Control: private, no-store`，错误状态与响应不变。页面在读取blob和创建下载链接前逐次校验该响应头，缺失、空值或其他版本均取消下载并提示更新后端；因此导入历史直接导出及新旧进程混用也受保护。

管理员指定店铺的成功文件响应另带 `X-Sales-Export-Store-Id`，值是服务端实际应用的店铺编号。页面选择单店时，先确认该编号匹配请求，再读取文件正文。确认缺失或不匹配会立即取消响应并恢复按钮。

只SELECT，不扣库、改成本、补快照或写导出记录。取数完成后释放只读事务，在线程生成文件。新接口须加载更新后的后端；前端未加载接口时会明确提示，不把错误网页下载为Excel。页面行为见[流程](workflow.md#销售台账导出)。

## 单件成本与计算明细

SaleResponse增加`transaction_type`、`source_sku_id`、`source_product_name`、`source_quantity`及`source_type`，从保存的结算来源读取，原product_id仍为本地成本组件。display_sku保留来源SKU ID；display_name优先取raw_data的中文“产品名”表达式，历史缺列时取已经关联的本地商品名称，否则保留保存名称。手工结算补录显示填写值；没有来源的旧手工库存销售仍兼容本地商品展示。source_product_name保留原保存名称，不覆盖历史平台标题。SKU ID按文本保留前导零及长编号；keyword同时匹配来源SKU ID、保存名称、原始“产品名”、交易类型和本地商品，列表/月度/导出采用同一筛选。计算明细展示本地组件，并附来源表达式与数量。旧版只有直接sale_id的来源也可读取，不补写关联，不重新扣库或计算历史成本。

`POST /sales/manual-settlements`为人民币独立结算补录：接收store_id、request_key（16至64位字母/数字/下划线/连字符）、occurred_on日期、order_no≤128、sku_id≤128、product_name≤500、transaction_type≤32、整数quantity、net_product_sales及settlement_total（16位/4位小数，允许负数）。管理员须指定有效店铺，运营只能写绑定店铺，viewer禁止。响应quantity固定0、source_quantity为录入值，成本/跌价为0且单件成本不适用。普通补录record_type=manual_settlement，赔付为compensation_income；两者source_type=manual_settlement。

补录只写现有SalesImportBatch与SettlementEntry，file_type=manual_settlement、product_id/sale_id为空，不创建Sale、成本或组件分摊。request_key按店铺唯一，同内容重试返回原记录，冲突内容409 manual_settlement_conflict；唯一键竞态回滚新尝试后重读原记录。补录可通过原imports历史与撤销入口查看/撤销，撤销不改库存。旧POST /sales保持库存销售兼容，当前手工表单不再调用。

SaleResponse追加可空只读字段`unit_purchase_cost_cny`、`unit_head_shipping_cost_cny`、`unit_last_mile_cost_cny`、`unit_other_cost_cny`、`unit_total_cost_cny`，均为Decimal，展示4位。四项由未舍入的有效成本分项除本行实际出库数量后ROUND_HALF_UP；不能用已舍入的两位金额反推。总单价由有效FIFO总成本除数量；分项未知但总成本已知时，总单价可保留。作废成本的总单价及无出库事件的全部单价为null，页面分别显示待核对/不适用。原有成本、利润和月度精度不变。

`GET /sales/{sale_id}/cost-breakdown`仅返回当前权限下的库存销售；没有可见来源（含独立财务事件负ID/其他店铺）404 `sale_cost_not_found`，非管理员未绑定仍403。`SaleCostExplanationResponse`含sale、sku、product_name、quantity_basis固定`inventory_units`、cost_batches、impairment_batches、order_summary及order_lines。批次成本含batch_id/no、quantity、有效unit_cost、未舍入四项和total_cost_cny。跌价批次保留`arrival_date/order_date`，新增可空只读自然日字段`sale_date/month_start`；`age_days`在`impairment_policy=sale_month_elapsed_v1`下为销售日减销售月初的整数天数，不再是批次库龄。`product_type/daily_rate`仍取原订单日类型，`total_cost_cny`仍为本批有效出库成本；`impairment_cny=age_days×daily_rate×total_cost_cny`。旧`quantity/unit_cost/impairment_units`字段保留，折算量为`quantity×age_days×daily_rate`，不表示准备转销数量；异常时金额及折算量为空。没有新增持久化字段；前后端须同时更新，页面通过口径码识别旧接口。

整单按`coalesce(sales.store_id,创建人当前store_id)+order_no`读取完整授权出库行，不受页面、月份或商品筛选限制；不会合并不同店铺同号订单。历史店铺无法确定时只返回被选中行，order_summary.complete=false、两项整单金额null并附review_reason，不猜测范围。已知店铺complete=true仅指来源范围完整，金额是否可信仍以null/核对说明为准。成本为完整明细各行分位总额之和，任一作废成本则整单成本待核对；跌价任一未知则整单跌价未知。明细接口上限1000出库行，超限422 `sales_order_too_large`，不返回截断汇总。

整单名称按上述分组店铺ID批量读取Store.name，计算明细响应中的sale/order_lines及order_summary使用同一名称，不借用商品映射推断的店铺；未知店铺的名称保持null。Excel“订单汇总”使用相同名称，不将有明确兼容绑定的历史整单误标成其他店铺或“未关联店铺”。

导出原23列位置保留，另追加4列单件采购/头程/尾程/其他入库成本及交易类型、来源数量，第7列为相同单件总成本口径，单位价格4位、不合计，现共29列。增加“字段口径说明”和“订单汇总”，后者对本次筛选涉及的订单读取完整明细并去重，不与筛选行重复累加；全量关联明细上限20000，超限同样拒绝导出。原筛选权限、20,000匹配行上限、未知金额留空及Excel文本安全规则不变。

页面脚本`/sales-ledger.js`和公开静态资源`/sales-fields.json`由main提供，后者仅包含字段标签/分组/公式/来源/口径，无业务数据、无写入。资源来自[局部zh-CN文件](../../../static/sales-fields.zh-CN.json)，Excel通过[sales_fields.py](../../../services/sales_fields.py)读取相同文件。主业务API仍在登录/店铺权限下读取；静态资源不授予业务访问权限。

## 文件导入

纯运费调整、全额退款冲账即使来源交易类型为“订单”且数量大于0，也可按金额证据仅保存结算，不创建销售/扣库存；不改原交易类型和来源数量。台账响应为既有settlement_adjustment，quantity=0、成本为0，费用仍为净商品销售额减结算总金额。按订单创建日期优先归月，列表/月度/计数/导出和店铺损益共用公共财务查询；详细识别条件见[文件导入](workflow.md#文件导入)，未增加公开字段。正常货品销售的订单/SKU在同一文件重复时，返回400及errors中的具体行号，尚未写入业务数据；已有数据库订单及并发冲突保护不变。未根据零收入或金额正负推断退货入库。

multipart/form-data 的 file 支持 .csv、.xlsx、.xlsm。Excel 必须含“订单详情”，必要列为：结算日期、结算单 ID、付款 ID、状态、货币、交易类型、订单ID/调整单ID、数量，允许规定表头空白归一化。

同一multipart请求新增store_id表单字段（正整数）：管理员必须明确传入有效、启用的店铺，否则400；运营省略时兼容旧客户端，自动取当前绑定店铺，传入他店为403。非法字段类型/非正数422。导入批次、Sale和所有SettlementEntry统一固化该店铺，包括缺映射/库存不足的待确认行。新增错误码为import_store_required/import_store_forbidden/import_store_unavailable；响应字段和全局事件防重规则不变。历史store_id为空的记录不自动回填。

旧 CSV 无表头，格式 SKU,YYYY-MM-DD,数量，金额为0。订单详情另读取净商品销售额、结算总金额、订单创建日期、费用及退款等来源列；必要表头存在不等于各行内容完整。

SalesImportResponse 返回 success、行统计、sales_created、skipped_duplicates、pending_confirmation、import_batch_id、errors、warnings。格式/行校验错误400，汇率异常502，数据库冲突409；成功仍可能有待确认行。没有设置完整上传大小限制。

预分配按来源行销售日期核对批次层，销售日可用量不足时整行进入待确认，不扣部分组件；数据库占位冲突仍按整批回滚处理。组合订单允许多条销售明细，共用order_no但仅第一条占位。详细规则见[销售流程](workflow.md)。

## 待确认、历史与撤销

待确认列表固定分页；导出不接收分页参数，按授权范围导出全部并按 SKU ID/原因归组，金额为原币汇总，不能直接作财务记账结果。赔付类型不进入待确认列表。

待确认导出的“涉及店铺”保留真实店铺名称；缺失归属明确显示“未关联店铺”，与有归属记录合并时也保留该提示，不猜测店铺。

imports 的 limit 默认20、1–100；can_rollback 为 UI 提示，后端重新校验角色、店铺和 completed 状态。rollback 无请求体；已撤销409，越店403，库存恢复异常409；返回恢复件数、删除销售和结算行数。

请求/响应定义见 [schemas.py](../../../schemas.py)，实际异常和兼容行为见 [sales.py](../../../routers/sales.py)。不存在销售编辑/普通删除、完整退款恢复或平台同步接口；单行确认使用待确认重试接口。

## 成本追溯兼容扩展

开关启用后total_cost、profit_cny及成本明细unit_cost含实际成本层，original_total_cost、cost_adjustment_cny、cost_status及明细base_unit_cost用于解释原值与调整。数据库原Sale.profit/total_cost和SaleCostDetail.unit_cost保持初始值；原币profit沿用旧契约。月度汇总同步成本层，归月不变。新接口见[财务增强API](../financial-control/api.md)。
