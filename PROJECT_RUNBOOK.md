# FastAPIProject 运行与维护说明

## 店铺销售映射与扣库预览（2026-11-23）

增加sales_product_mappings和sales_product_mapping_components两张基础表；ORM当前共36表。销售优先明确本地SKU或本店已确认映射，名称仅候选（确认唯一的本店别名例外），不要求每次补规格。旧全局映射/API、历史来源/扣库/成本保持，不自动转换或重导。

1. 核验目标环境与备份，先离线生成待审核DDL：`.\.venv\Scripts\python.exe migrations/add_sales_product_mappings.py --write-sql output/sales_product_mappings.sql`。此脚本不连接数据库。核验父表、已有同名结构、引擎及索引，再由获授权维护者执行；MySQL DDL不能依赖事务回滚。
2. 同时核验先前的products.specification和sales_import_batches.result_snapshot字段；缺少时按下节对应步骤准备。新代码依赖两表及这两列。停止并统一更新全部库存写入进程，避免新旧匹配规则并行；同步models/schemas、销售/商品/主数据路由、sales_mapping/sales_preview/sales_pending/business_audit及既有来源展示服务、main.py、两份首页和关联静态资源。
3. 结构准备后按获准流程重载后端并刷新页面。页面先只读预览再提交；历史待确认通过原记录确认/重试，可显式保存映射；版本维护位于销售页“店铺销售映射”。本次只完成代码、隔离测试及离线DDL，未执行实际业务库迁移、历史回填、服务重启或部署。
4. 升级后先验证本店映射、两种来源编码/仅名称、组合倍数、库存不足、预览取消与变化重验、重复文件/重复确认、导出及权限。真实MySQL并发、目标结构及真实来源仍需在获授权环境核验；SQLite/SQL编译不能代替InnoDB并发验收。回退保留新增表和raw_data快照，使用理解映射/幂等规则的兼容代码，不删除版本或重导历史。

流程/API/字段统一见[销售模块](docs/modules/sales/overview.md)；回归入口为test_sales_mapping_workflow及原销售/FIFO/财务/审计用例，前端sales_pending_browser_checks、sales_import_page_checks、inventory_workspace_browser_checks。测试进程沿用项目默认FIFO_OPERATION_AUDIT_ENABLED=0，专项审计用例自行启用1并验证失败回滚，不改运行配置。


## 销售导入结果回看（2026-11-23）

新增`sales_import_batches.result_snapshot JSON NULL`保存文件导入当时的完整结果，同原导入事务提交；待确认重试/撤销不覆盖，不改FIFO算法、锁序或库存口径。历史记录及未保存快照的手工结算显示“未保存完整结果”，不回填。

1. 发布前核验目标库及备份，准备可空加列DDL。离线命令仅写SQL文件，不连接数据库：

   ```powershell
   .\.venv\Scripts\python.exe migrations/add_sales_import_result.py --write-sql output/sales_import_result.sql
   ```

2. 由获授权维护者审核目标表、已有同名字段及加列锁表影响后执行；已有列不重复ALTER。MySQL DDL不能依赖事务回滚；本次未对本地业务库或生产库执行迁移。回退代码时保留此列及快照，旧代码可忽略新增列。
3. 新后端写入依赖此列，须先准备结构，再同步`models.py/schemas.py/routers/sales.py/migrate.py/main.py`、两份首页、`static/page-interactions.js/sales-import-progress.js/sales-import-results.js`。启动兼容迁移也包含该列，但启动还会执行原建表、历史修复和快照等操作，不能用启动服务代替只读预检。
4. 按获准发布流程重启后端并刷新页面；只更新HTML不能启用新增`GET /sales/imports/{id}/result`及脚本入口。成功5秒、待核对8秒消失，失败手动关闭；悬停、聚焦、展开暂停计时。历史“查看导入结果”可只读回看完整警告/待确认原因，旧记录及已撤销记录有明确说明。
5. 隔离回归入口：`test_sales_import_results/test_sales_import_progress`及既有销售/FIFO用例；前端`sales_import_progress_checks.cjs/sales_import_page_checks.cjs/sales_import_results_checks.cjs`。回看只SELECT、按店铺授权、不重跑导入；真实目标库DDL和InnoDB并发仍须按对应环境授权验证。本次未启动业务服务或部署。

## 商品规格字段（2026-11-23）

销售规格展示及匹配同样依赖此字段：同步销售路由/契约、sales_product_identity、financial_facts、sales_reconciliation、sales_export及sales-ledger/sales-pending/product-search脚本和sales-fields.zh-CN.json；字段资源与脚本须成套更新。此扩展不新增销售数据库列，不回填历史规格、不重新扣库。若目标库仍无products.specification，先按下述原商品规格步骤准备结构；当前版本的文件导入也依赖上节result_snapshot。通过目标预检后再按获准流程重载Python进程并刷新页面，不能用静态页面已更新推断后端或数据库已升级。业务规则及隔离回归见[销售流程](docs/modules/sales/workflow.md#文件导入)和[代码映射](docs/modules/sales/code-map.md)。

`products.specification VARCHAR(255) NULL` 用于规格/型号，历史记录保留 NULL；2026-11-24 起新增及编辑保存、Excel 新增均为选填，空内容按 NULL 保存，换行转为空格后去首尾空白，最多255字符；拒绝XML非法字符。已有异常规格的导出以码点和批注提示，不回填原数据；此边界修复不再增加数据库结构。页面位置在产品名称后，列表、图册及导出空值均显示空白。兼容没有规格列的旧模板，已有SKU仍只跳过、不覆盖，详情见[商品流程](docs/modules/products/workflow.md)。库存/FIFO/成本和历史规则不回填。

1. 离线生成待审核DDL：`python migrations/add_product_specification.py --write-sql output/product_specification.sql`。脚本不连接数据库。执行前核验目标库、备份及加列锁表影响；已有同名列先核对类型/长度/可空性，不重复执行ALTER。
2. 同步 models.py、schemas.py、migrate.py、商品路由/导入/规格校验服务、审计字段、两份首页及日志页面；字段准备完成后再按原流程重载后端并刷新页面。POST省略specification保存为NULL，PUT省略保留原值、显式提交空串或纯空白则清空；仅更新HTML或仅更新数据库均不足以启用。
3. 启动兼容迁移已登记该可空列，按列存在性检查添加；不要用启动服务代替迁移预检，启动仍执行其他建表/兼容修复/快照逻辑。回退代码时保留规格列及已填数据，不以删列回退。
4. 回归使用隔离SQLite/ASGI和页面测试，未执行本地业务库或生产DDL、历史数据回填、服务重启及部署；真实目标MySQL结构与上线表现需在获准环境核验。验证入口见[商品代码映射](docs/modules/products/code-map.md)。

## 历史汇率来源与原币对账（2026-11-19）

2026-11-25起，新导入及报表自动参考统一使用Frankfurter历史汇率，已移除百度来源及`FIFO_FX_PROVIDER`切换配置。Compose和`.env.example`不再提供该变量；旧环境中遗留的同名变量不再读取，可清理。发布时需按既有流程构建镜像并重建web，使Python与静态字段资源同时生效；仅修改配置或构建镜像不会更新运行中的容器。无需新增数据库结构、重导历史Excel或批量改写旧汇率。销售台账、月度汇总、计算明细及普通/批次对账导出与报表共用各店各月手动设置或Frankfurter月末汇率，页面和Excel只展示核算汇率。原始导入凭据与旧固定报表版本保留原值；跨月分别核算，缺失不回退逐日值。无需重新导入销售。

取数入口为`services/exchange_rates.py::get_cny_rates`，通过Frankfurter v1查询原币→CNY历史区间，查询起点向前扩展14天；每个目标日独立限定在该日及此前14天内（含第14天）取最近有效汇率，跨月请求也不能沿用更早月份的过期数据。CNY直接返回1；拒绝非有限或非正汇率，不用未来汇率填补历史日期。响应顶层及`rates`必须为JSON对象；结构异常、超时、连接/协议异常、响应中断和解码失败统一为`ExchangeRateError`，导入返回502且不写入销售/结算或扣库，报表相关金额待核对，不切换其他来源。历史记录中的其他来源标识仍按原值显示。

原币对账合计`allocated_net_product_sales/allocated_settlement_total`；整行来源字段重复展示，不可合计。两类字段都从已有结算与组件份额读取，不修改库存或销售原金额。损益另将赔付单列“其他收入（赔付）”，人工其他收入保留。验证入口：`tests/test_exchange_rates.py`、`tests/test_sales_currency_reconciliation.py`、`tests/test_financial_facts.py`；来源、实际汇率日期及月末目标日期可在报表“汇率明细”核对。

## 非实物结算与初始化分类（2026-11-10）

新增基础表non_inventory_sku_rules及sales.business_metadata JSON NULL，不依赖财务增强开关；普通销售默认兼容。业务用途、字段及范围见[销售分类](docs/modules/sales/workflow.md#非实物结算与初始化扣减2026-11-10)、[销售字典](docs/modules/sales/database.md#non_inventory_sku_rules)、[库存基线](docs/modules/inventory/workflow.md#初始化历史扣减)。当前ORM为34表。新增稳定分类，不改既有库存数量、FIFO单价/成本、真实入库日或旧版本。

1. 离线生成供审核的DDL：`python migrations/add_sales_classification.py --write-sql output/sales_classification.sql`。先核实目标库/父表/外键/唯一键/引擎、备份并停止所有FIFO写入进程，再执行。已有同名列/表须逐项核对；DDL不受后续DML事务回滚保护，不删除新增结构来回退。
2. 按 Git 发布流程同步后端代码、migrate.py 和 inventory-workspace.js，不能只更新前端。migrate新增业务元数据兼容列，且启动修复保留已确认的non_inventory/运费/退款/金额调整标记。启动仍有原建表、历史兼容和快照副作用，不能替代迁移预检。Compose先停止所有FIFO写入进程，再应用代码并build；结构/数据准备后仅重新创建web，不重建或删除数据库/卷。
3. 2026-11-10 专项维护清单为8条初始化扣减449件和2条非实物结算；匹配ID/SKU/批次号/原日期/数量/成本/金额等后才提交，重复执行无新增扣库。当时其余7条真实销售80件店铺待补，不做归属推断，相关准备/累计可能仍留空。交付脚本先私有mysqldump，事务内校验全局数量成本、FIFO明细、来源金额汇率/日期及无关记录；结果以CLASSIFICATION_FIX_COMMITTED为准。此清单是历史专项记录，不适用于其他数据库或其他销售。
4. 备份目录为脚本打印的`/tmp/fifo_classification_20261110.*`，含正式库备份，必须私密保留并另存到宿主机。失败停止并核对日志，不跳过guard、不强制继续或直接恢复整库覆盖新交易。回退须使用理解分类的兼容代码，保留元数据、规则和原凭据；未授权不撤销已扣库存或覆盖旧版本。
5. 核实目标数据库及上述专项清单后，可在对应Compose项目中执行`docker compose exec -T web python migrations/verify_sales_classification.py`。脚本连接应用配置中的数据库，各段查询显式开启只读事务并最终回滚、释放连接，不运行main生命周期、迁移、OA或保存版本。它核对8条扣减的销售ID/数量、两条结算的店铺/SKU/金额/分类及无库存关联、两条有效非实物规则，再输出店铺1在2026年9/10月的准备回放。`CLASSIFICATION_VERIFIED_REPORTS_REQUIRE_REVIEW`仅表示专项记录核验通过且回放完成，金额和归属警示仍须人工核对，不能填0；记录不符或查询异常以非零退出。此工具不是任意环境的通用健康检查，真实服务器结果仍须维护者核对。

2026-11-11 维护脚本修正记录：原脚本将销售单价为零用作匹配条件，历史库存对账凭据实际按原单位成本保存单价，导致数据事务在匹配校验时回滚。修正版以已核对的销售 ID、成本明细 ID、单号、数量及原金额匹配 8 条记录。私有交付件为 `fix_fifo_classification_20261111.sh`；该历史记录不代表当前镜像、数据库或上线状态，重新维护仍需重新核实目标、清单和授权。

核验工具的无数据库回归：`python -m unittest tests.test_verify_sales_classification -v`。覆盖精确清单、异常/缺失数据、未知金额、只读事务和失败清理；不代表已执行真实目标库核验。

回归：`FIFO_OPERATION_AUDIT_ENABLED=0 python -m unittest tests.test_sales_classification tests.test_sales_name_import tests.test_sales_pending tests.test_inventory_workspace tests.test_batch_store_allocations tests.test_provision_reporting tests.test_inventory_assessment tests.test_sales_export -v`，使用独立SQLite/ASGI及现有测试汇率，不启动业务服务。默认关闭审计的夹具使用该环境值，审计功能由专用测试单独开启验证，不修改生产审计配置。临时MySQL影子表验证仅覆盖维护DML、幂等及失败保护，不代替目标DDL外键和真实并发验证。

> 强制约定：以后每次运行、部署、排障或修改本项目之前，先完整阅读本文件。代码、配置或部署方式变化后，同步更新本文件。

> 财务报表改造：涉及店铺、TikTok Shop 同步、订单/结算/费用、库存成本或四张财务 Excel 导出时，还必须阅读 `FINANCIAL_REPORTING_TARGET.md`。该文件定义目标模板、字段映射、待确认财务口径和实施顺序。

## 销售导入进度与自动归月（2026-11-02）

统一“操作日志”只读汇总已有批次日志、盘点、销售导入/补录/撤销及开启时的财务审计，仅管理员可查看，批次列表日志按钮已移除。另可启用商品、账号、主数据、新批次、销售处理和损益保存的事务留痕。代码更新后由用户手动重启本机8010并刷新；不为日志页面打开财务增强，不回填旧操作。已有来源缺结构时503，可切换单独可用分类；时间保留原记录并标注UTC/原时间，新审计为UTC。权限和范围见[操作日志](docs/modules/operation-logs/overview.md)。

### 扩展业务操作留痕结构与启用

新增business_operation_logs一张表及索引，无业务外键、无历史回填；默认FIFO_OPERATION_AUDIT_ENABLED=0。离线生成`python migrations/add_business_operation_logs.py --write-sql output/business_operation_logs.sql`，核实目标库及授权后审核执行；MySQL DDL不能依赖事务回滚。设置开关为1并更新所有写进程后才开始留痕，旧代码或关闭期间不会记录。禁止用main启动代替预检，原启动还会建其他表、迁移、修复、生成快照。

2026-11-02，经用户明确授权，已仅在本机127.0.0.1:3309 / inventory_fifo_test创建business_operation_logs：16列、4个二级索引、无外键，InnoDB/utf8mb4，创建后0条记录；本地.env已设置FIFO_OPERATION_AUDIT_ENABLED=1。未回填/修改既有业务行，未操作生产，未重启8010；由用户手动重启后才在运行服务生效，真实页面写入链路待验证。其他环境仍需各自授权和预检，不能沿用此状态。

表存在时即使开关关闭也能查历史，并提示已暂停；缺表且开关关闭兼容原业务。开启但缺表/审计失败时，相关业务503并回滚。回退保留表及记录，可关闭捕获并明确留痕中断；不删除表恢复旧行为。字段及边界见[审计字典](docs/modules/operation-logs/database.md)。

2026-11-03修复待确认重试的旧组件删除留痕和财务审计字段投影，保留来源店铺（空归属不套用操作者店铺）、原锁序和事务回滚，无新表/字段或历史回填。代码与operation-logs.js需一起更新，8010仍由用户手动重启并刷新页面。隔离验证及真实环境边界见[日志测试](docs/modules/operation-logs/code-map.md)。

同日按用户要求收紧查看权限：统一日志的选项/列表/详情与兼容批次日志GET均仅管理员读取；批次列表移除日志按钮，导航只在管理员恢复身份后显示，降权/退出清空旧内容。需同步routers/operation_logs.py、routers/batches.py、services/operation_logs.py、operation-logs.js、page-interactions.js及两份页面，手动重启8010后刷新。没有新增DDL，不删除旧日志，不改变运营/查看者原业务操作及同事务留痕。

日志缓存修复还需同步services/log_http.py和继承该策略的services/business_audit.py。四个日志读取接口返回private/no-store，页面日志请求显式no-store；不改变其他业务API缓存、响应结构或权限。重启后清理一次浏览器旧缓存再刷新；新响应头无法追溯抹除旧版本已缓存的数据。验证使用临时测试服务和隔离SQLite，无主应用启动、实际库写入或自动服务重启，详见[日志缓存回归](docs/modules/operation-logs/code-map.md)。

“产品线毛利”名称保留，改按本地商品编码逐行汇总；页面/12附件列出编码名称、本月实际出库数量、原收入成本和毛利比率，无商品关联调整单列。更新routers/reports.py、static/page-interactions.js及两份HTML后，由用户手动重启本机8010并刷新；旧接口分组响应会提示后端待更新。无需建表、回填、重导销售或改库存。商品、组合/调整、费用分摊及权限边界见[报表流程](docs/modules/reports/workflow.md#产品线跨店汇总与-excel)，回归见[代码映射](docs/modules/reports/code-map.md)。

销售明细取消上层分组标题行，只保留字段名及问号说明，原配色、多列固定、隐藏偏好、滚动对齐和Excel分组保持。更新static/sales-ledger.js及两份HTML后刷新页面即可，无需重启或修改数据库。

销售台账新增“显示字段”：取消勾选可同步隐藏表头、明细和本页合计，至少保留一列；“全部显示”恢复。按账号记住当前站点浏览器的隐藏字段，隐藏保留原固定选择，重新显示恢复；不会修改查询、计算、权限、导出或业务库。此项只涉及页面及static/sales-ledger.js，刷新加载，无需重启后端。相关规则和测试见[销售台账说明](docs/modules/sales/workflow.md#分组台账与字段计算说明)及[回归映射](docs/modules/sales/code-map.md)。

销售台账“固定字段”支持勾选多列，默认订单号，按原字段顺序前置并累计固定表头/数据/合计，清空还原；账号浏览器偏好升级v2数组并兼容v1单选。固定区在桌面最多70%视区、小屏55%，过宽会明确显示实际数/已选数并临时减少，窗口加宽恢复且不改变已选偏好。只修改static/sales-ledger.js与两份HTML及说明，无接口/表/数据变化，导出和金额不变；刷新加载，本轮未重启8010。若同时加载其他Python变更，仍需用户手动重启后端。存储不可用仍能当前页勾选，规则见[销售台账说明](docs/modules/sales/workflow.md#分组台账与字段计算说明)，回归node tests/sales_pinned_column_checks.cjs和现有本地模拟浏览器脚本，不写业务库。

待确认区新增原因/关键字筛选及原记录处理，支持所选或当前筛选（最多200条）重试、单行指定商品ID/倍数组合；原日期/金额/汇率与事件键保留，成功后更新原导入计数，旧月度版本不改。无需新表、迁移、依赖或重做Excel。获准更新时统一加载schemas.py、routers/sales.py、services/sales_pending.py、main.py新增静态路由、static/sales-pending.js及两份首页，再按原流程重载后端和刷新页面；本轮未启动main、重启服务或操作业务库。步骤与范围见[待确认流程](docs/modules/sales/workflow.md#待确认与文件撤销)及[API](docs/modules/sales/api.md#待确认筛选与原记录处理)，真实MySQL并发和实际账单勾稽待验证。

台账统一搜索新增原始订单号匹配，与商品名称/SKU共用原keyword，支持部分编号及回车查询，列表/统计/导出及导出计数同条件；月份、商品ID和店铺范围不变。更新routers/sales.py、services/financial_facts.py、services/sales_export.py、static/page-interactions.js及两份HTML后手动重启本机8010并刷新，无新增表/字段、回填或重新导入。详见[查询API](docs/modules/sales/api.md#手工销售与查询口径)。

订单号展示调整：台账、计算标题及销售Excel优先显示来源原订单ID，不再显示拼接的SKU；内部order_no/order_claim、防重、库存成本和分组不变。新增只读响应字段display_order_no，无DDL或历史数据修复；已有原始来源可直接显示，无来源保留原编号。同步加载schemas.py、routers/sales.py、services/sales_export.py、static/sales-ledger.js与sales-fields.zh-CN.json，再由用户手动重启8010并刷新；本轮未重启服务或重新导入。规则与验证入口见[销售流程](docs/modules/sales/workflow.md#分组台账与字段计算说明)及[代码映射](docs/modules/sales/code-map.md)。

销售页增加文件/店铺、阶段、真实行数及百分比进度，保留原JSON导入接口；新增`POST /sales/import-stream`与`/sales-import-progress.js`，两接口复用原FIFO/整体事务。校验和写入展示本阶段进度，文件读取/汇率/预检/提交显示处理中，提交成功才显示完成100%，待确认与失败单独显示。无需新增表、依赖或历史回填。日期和查询月份规则见[销售流程](docs/modules/sales/workflow.md#文件导入)，流协议/断线边界见[API](docs/modules/sales/api.md#导入进度流)。

更新时需同时加载`main.py`、`routers/sales.py`、`services/import_progress.py`、`static/sales-import-progress.js`、`static/page-interactions.js`及两份HTML；本机8010仍由用户手动重启后强制刷新，本轮未重启服务或重新导入业务数据。反向代理需允许响应逐块转发（接口发送`X-Accel-Buffering: no`/`Cache-Control: no-cache`），若代理仍缓冲只能末尾一次显示，目标部署链路待验证；不要把超时重试配置成自动重复POST。

导入任务自持数据库会话，关闭页面/断线不自动撤销已受理任务；进度不跨刷新恢复，应先查看导入历史核对，再决定是否重试或撤销。程序重启不是撤销；未提交事务按数据库事务规则处理，提交结果以业务库/历史为准。回归入口为`python -m unittest tests.test_sales_import_progress -q`、`node tests/sales_import_progress_checks.cjs`、`node tests/sales_import_page_checks.cjs`及现有浏览器脚本，均使用隔离/模拟数据，不替代真实MySQL并发或生产验收。

## 库存查看工作台（2026-10-28）

### 批次手工跌价归属（新增结构）

跌价归属在库存总览/盘点页逐批手工维护，可单店或多店均分，不设库存销售配额。入库/批次资料编辑不再要求同时选择；新入库未分配时写显式空日规则，库存跌价照算，店铺分摊待核对，不自动归给创建人店铺。历史无日规则记录读取仍沿用原兼容绑定；不批量重置。管理时至少一家，保留从入库日更正/从北京时间修改日生效两种模式，旧月度版本不覆盖。详见[库存规则](docs/modules/inventory/workflow.md#批次跌价归属)。

2026-10-29最新调整：商品界面/导入模板仅稳健、新品、不跌价三类，安全库存是稳健商品的独立字段；旧safe_stock/旧标签兼容为stable并保留数量，不批量改写规则历史。仅稳健扣安全库存后每日1%，新品全部库存0.5%，不跌价停止新增，90%上限及既有准备保留。归属管理新增`PUT /batches/{id}/impairment-stores`，只写归属与日志，复用行锁/内容版本；新入库允许待分配，不需新表或回填，沿用现有两张归属日规则表。加载routers/batches.py、schemas.py、batch_impairment_history/store_allocations、商品/准备公共服务与报表、inventory工作台/盘点脚本、新inventory-allocations.js静态路由及两份页面；本地8010由用户手动重启并刷新。本轮仅隔离回归/静态预览，未执行目标库DDL、业务写入或服务重启，生产仍须按授权发布。

该归属管理的后续审查修复加载routers/reports.py、services/batch_store_allocations.py及static/inventory-allocations.js：按金额识别活动待分配批次的零成本和非零或未知准备影响。店铺损益从入库日起排除作废批次；保存先恢复控件后刷新，避免旧分页状态覆盖新结果。回归覆盖零成本、微小非零成本、未知数量、作废前后和跨店范围，以及两份页面20→21/21→20分页边界。无新API字段、数据库结构或历史回填，沿用已有中文警示；本轮隔离测试不代替真实MySQL并发或生产验收，未重启8010。

新增基础表batch_impairment_stores（batch_id/store_id复合主键、外键、店铺索引），不依赖财务增强开关，不自动回填旧批次。离线生成：`.\.venv\Scripts\python.exe migrations/add_batch_impairment_stores.py --write-sql output/batch_impairment_stores.sql`。脚本不连接数据库；2026-10-28经用户明确授权，仅在本地127.0.0.1:3309 / inventory_fifo_test新建该表，复合主键、外键/索引核验通过，新表0行，9张既有业务表记录数及校验值一致，证据位于output/batch-store-allocation/verification.json。没有回填数据、重启8010或部署生产。其他目标环境应先备份、核验父表INT/InnoDB、外键/字符集、权限及现存表结构，取得相应环境变更授权后建表，再统一加载models/schemas、batch_store_allocations、批次/报表/店铺路由、financial_versions、page-interactions及两份页面。启动会create_all且有其他写入，不能作为结构预检。回退应保留关联表/日志与旧版本，不删除业务数据。

回归：`python -m unittest tests.test_batch_store_allocations -v`验证真实隔离批次路由、旧客户端保留、冲突、回滚、停用/权限、均分/历史更正/未知/尾差和产品线；`node tests/inventory_workspace_browser_checks.cjs`验证两份真实页面的多选创建、编辑和ID提交。真实MySQL锁等待/目标库结构及生产历史数据仍待环境验证。

2026-10-29按日归属新增两张基础表`batch_impairment_rules`、`batch_impairment_rule_stores`，不依赖财务增强开关。本轮仅提交源码改动及离线生成工具，**未执行任何目标库建表或部署**。获准上线前先离线生成供审核SQL：`python migrations/add_batch_impairment_history.py --write-sql output/batch_impairment_history.sql`。脚本不连接数据库；核验父表/外键/联合唯一键、InnoDB及备份，取得目标环境结构变更授权后再执行DDL，随后统一加载归属历史服务、回放/均分服务、批次/报表/店铺路由、models/schemas、financial_versions、共享JS及两份页面。不能只更新前端或通过启动代替预检。

首次编辑按规则建立基线，不批量回填。新旧写入进程不能混跑：旧版不会维护日规则，可能造成当前选择与历史不一致；回退须保持读取/维护历史的兼容能力并保留两表及审计日志。转入/转出是查询时从归属边界回放出的金额，不另写准备金额表。验证入口增加`python -m unittest tests.test_batch_impairment_history tests.test_provision_reporting -v`；前端默认按修改日，API遗漏模式默认历史更正，详见[批次API](docs/modules/inventory/api.md)。真实MySQL并发及财务真实月度核对仍待验证。

2026-10-29审查修复：按修改日调整归属同时替换当天及未来尚未生效的旧规则，防止未来到货时切回旧店铺；未知销售转销纳入存货“历史流水待核对”状态，优先于正常计提和已售完，已确认0元仍按正常规则展示。回归在`tests/test_batch_store_allocations.py`覆盖单店/多店未来入库、到货后金额、隐式跨店转销的Excel状态/空白合计及零转销。本次修复不新增结构、接口或翻译文案，不回填历史数据；仍以隔离测试验证，不操作目标库或重启服务。长期规则见[库存流程](docs/modules/inventory/workflow.md#批次跌价归属)及[报表流程](docs/modules/reports/workflow.md#页面与excel字段名称)。

新增库存总览、每日进出、来源弹窗及Excel导出，包含按天/按商品/横向日期表。新增代码为`routers/inventory.py`、`services/inventory_activity.py`、`services/inventory_export.py`、`static/inventory-workspace.js`，`main.py`注册4个只读API和静态脚本；两份首页同步菜单、挂载、样式及退出清理。不能只更新HTML；获准发布时应同时更新这些文件并按既有流程加载后端/刷新页面。本功能无新表、迁移、业务数据回填或新增运行依赖；代码验证未启动业务应用或发布服务器。

总览是共享记录余额与成本；完整每日期初/调整/期末仅管理员可见，其他绑定账号只看可见入库及本店出库。更正/作废单列调整，源记录矛盾返回null及待核对，不能补0或虚构平账数。历史按当前有效单据及既有日志重建，撤销删除的销售不重造；规则、权限和字段见[库存查看流程](docs/modules/inventory/workflow.md#库存查看与每日进出)及[API](docs/modules/inventory/api.md#库存查看-api)。

导出当前查询全部商品，不限当前页；每日视图导出所选整月，按商品查看仅导出所选商品。上限2,000个商品，超限须缩小查询；Excel保留权限/未知空白并含范围说明。新`/inventory/export`需重启后端才能注册；仅刷新旧进程会返回未加载，页面有明确提示。本地8010可在运行终端手动重启，随后强制刷新页面；生产加载仍须遵循既有授权和发布流程。

验证用`python -m unittest tests.test_inventory_workspace -v`（独立SQLite/ASGI）和`node tests/inventory_workspace_browser_checks.cjs`（现有Playwright/已安装浏览器、本地静态服务与模拟API）；详见[代码映射](docs/modules/inventory/code-map.md)。这些验证不运行main生命周期，不等于目标MySQL或生产历史数据验收。完整更新仍遵循本文既有备份、授权和启动副作用边界。

顶部“商品名称 / SKU”和按商品查看均支持输入联想，复用现有`GET /products`分页搜索全部商品，不限当前库存页；候选展示SKU及名称。点选按ID精确筛选和导出，不选则保留关键字查询。总览增量支持可选product_id，不改原响应、权限或数据库结构；这次需加载更新后的Python路由及共享JS/两份页面，手动重启本地后端并强制刷新。交互和导出选择规则见[库存查看流程](docs/modules/inventory/workflow.md#库存查看与每日进出)。

### 批量归属回执结构准备

批量分配归属的确认和回执查询使用 `batch_impairment_bulk_receipts`。回执与现有批次归属、逐批修改日志同事务保存。升级前在获准目标库核对并准备回执表，随后同步后端和两份首页所用的批量归属脚本。离线生成命令仅输出 SQL。

```powershell
.\.venv\Scripts\python.exe migrations/add_batch_impairment_bulk_receipts.py --write-sql output/batch_impairment_bulk_receipts.sql
```

表字段及复合主键见[库存字典](docs/modules/inventory/database.md#batch_impairment_bulk_receipts)。

## 库存盘点与跌价（2026-10-29）

该功能的审查修复同步services/inventory_activity.py（内部逐批截止日余量）、services/inventory_assessment.py、routers/inventory.py、services/inventory_export.py和static/inventory-assessment.js：跨批次数量更正抵消时仍标金额待核对；viewer入库统计排除作废；保存期间锁定表单，失败恢复并保留输入。该次修复无API字段/数据库结构变更，不需新DDL或回填；审查阶段仅执行隔离测试，未执行DDL或重启8010。当前本地表结构及真实页面核验结果见下文，不再将该本地库标为待建表。

库存增加同名页签，展示截止日成本、准备、逐批到货/库龄及手工实盘对照；保存仅追加盘点版本，不改库存/FIFO/成本。详细权限、历史对照、版本/幂等/冲突及数量异常见[盘点流程](docs/modules/inventory/workflow.md#人工盘点对照)。新增inventory_stock_counts，ORM现32表（8张财务增强默认关闭）。最初交付仅生成DDL及隔离测试；尚未具备此表的其他环境仍须先按授权准备空表，无历史回填。不要用启动应用代替单表预检：init_db会创建缺表，随后还执行现有迁移/修复/快照流程。

2026-10-29本地实际核验：`127.0.0.1:3309 / inventory_fifo_test`的`inventory_stock_counts`已经存在，11个字段的类型/非空约束、主键、商品/日期/版本联合唯一键、请求键唯一约束及products/users外键与ORM一致，InnoDB/utf8mb4。本次没有执行建表、迁移或重启服务；8010已具备三个盘点接口，提供的盘点脚本与工作区一致。此结论只适用于该本地测试库，不能代表生产已建表或已部署。

正常登录本地8010后，使用独立临时商品（账面20件）完成真实浏览器→FastAPI→MySQL验证：空值/负数不保存，实盘18、0、22依次保存为版本1/2/3，差异−2/−20/+2；刷新后读数和备注保留，历史记录倒序保留三版。实际下载Excel的四个工作表、筛选商品、最新实盘/差异/备注、批次成本及合计均已核对；清理测试数据后取消筛选再导出，得到全部48个商品和72条批次，覆盖当前页20条以外的商品，异常空值与不完整合计仍保留。保存前后测试批次数量20、单位成本10不变；清理自建盘点、归属、批次和商品后，11张相关业务表的既有记录数量/内容摘要与验证前一致，仅自增序列正常推进。证据位于本机忽略目录`output/inventory-count-live/`。52项库存/盘点隔离测试及两份页面362项浏览器检查通过；真实管理员链路已核验，其他角色/日期及异常由回归覆盖，真实MySQL并发锁等待、生产结构与完整历史财务验收仍待验证。

离线生成（不连接数据库）：

```powershell
.\.venv\Scripts\python.exe migrations/add_inventory_stock_counts.py --write-sql output/inventory_stock_counts.sql
```

以上离线DDL及以下准备步骤适用于尚未具备此表的环境，已核验的本地测试库无需重复建表。执行DDL前核实获准环境与products/users父表；数据库准备完成后再同步models/schemas、routers/inventory.py、services/inventory_assessment.py、services/inventory_export.py、main.py静态入口、两份HTML及两份库存脚本。缺结构接口返回503和明确提示，不自动迁移。8010仍由用户手动重启；生产DDL/部署需另行授权。记录表一旦有正式盘点数据，不通过删表回滚；可回退页面并保留记录，待兼容版本恢复。

## 盘点调整结构准备

运营授权使用 `users.can_confirm_inventory_adjustment`。正常启动时 `migrate.py` 检查并补列，既有及新增账号默认关闭。已准备盘点调整表的环境只需补齐此授权列，无需回填历史盘点和调整单。权限设置与生效规则见[认证模块](docs/modules/auth/overview.md)。

盘点确认依赖 `inventory_adjustments` 和 `inventory_adjustment_lines`。按授权核对目标库、盘点和批次父表、索引及外键后准备结构，再同步新后端与两份首页。两表一旦有库存调整记录，运行版本必须继续读取相同流水，否则日结和批次余量会失配。生产回退应保留调整记录并使用能读取调整流水的版本。

```powershell
.\.venv\Scripts\python.exe migrations/add_inventory_adjustments.py --write-sql output/inventory_adjustments.sql
```

命令默认离线生成两张调整表的建表 SQL。既有旧版 `inventory_stock_counts` 缺少 `counted_at`、`batch_basis_version` 时，加 `--upgrade-stock-counts` 生成两列的 `ALTER TABLE`。两张调整表已存在但缺少 `request_fingerprint`、`sale_detail_watermark` 时，加 `--upgrade-adjustments` 生成增量 SQL。两组缺列同时存在时可组合参数。全新环境由盘点表的生成脚本创建完整字段，再准备调整表。先核对各表当前列，再执行获准目标库所需的 SQL。历史记录保留空值。表结构和库存生效口径见[库存字典](docs/modules/inventory/database.md#inventory_adjustments-与-inventory_adjustment_lines)及[盘点调整](docs/modules/inventory/workflow.md#确认盘点调整)。

## 销售台账导出（2026-10-29）

2026-11-02导入冲突修复：同订单/SKU的纯运费调整或净商品额为0的退款冲账只保存结算，正常商品销售才FIFO出库；使用既有raw_data的应用元字段区分，公共财务查询统一纳入金额。真实重复货品销售在写入前返回行号，原order_claim唯一约束与事务回滚保留。识别条件及日期口径见[销售导入](docs/modules/sales/workflow.md#文件导入)。无DDL或历史改写；需加载routers/sales.py、services/financial_facts.py及字段说明JSON，由用户手动重启8010并刷新。本次验证使用隔离SQLite/ASGI，真实文件只在内存副本试导入，汇率使用测试值校验流程，不代表实际财务金额验收；没有在业务库重新导入。

2026-10-30产品名兼容：台账/详情/导出优先显示原始行的中文“产品名”，缺列的历史记录显示已经关联的本地商品名称，保存的平台标题仍可追溯；不回填名称、重建组合或重算库存/成本。中文BE列按表头读取，导入文件必须实际携带该列和值才能按其识别倍数及组合。加载routers/sales.py、services/financial_facts.py及sales-fields.zh-CN.json后，由用户手动重启8010并刷新。无需DDL；本轮仅对已核实的本地测试库做SELECT诊断，不启动服务或修改业务数据。详细规则见[销售流程](docs/modules/sales/workflow.md#分组台账与字段计算说明)。

同次增量为销售台账及Excel增加四项出库成本、本行订单展示总额及独立跌价参考，业务口径及异常空值见[销售成本流程](docs/modules/sales/workflow.md#出库成本拆分与跌价参考)。使用保存的FIFO明细自动派生，历史正常记录无需重新导入；无新表、迁移或历史回填。后端需同步`routers/sales.py`、`routers/reports.py`、`schemas.py`、`services/cost_layers.py`、`services/inventory_provision_data.py`、`services/sales_costs.py`、`services/sales_export.py`，页面同步两份HTML及`static/page-interactions.js`。按原运行方式重启后端并刷新页面即可加载；8010由用户手动重启，本轮未操作服务或业务数据库。新成本列在台账右侧，横向滚动查看。

销售记录筛选栏增加“导出销售记录”，按点击时月份及商品名称/SKU导出全部匹配记录，不限当前页；清空月份导出全部月份。新增GET /sales/export沿用销售权限及列表口径，包含独立退款/调整/赔付、实际成本追溯和缺失汇率空值。最多20,000条，超限拒绝、不截断；文件含台账、合计、筛选范围说明，文本按Excel字面量写入。规则及接口见[销售流程](docs/modules/sales/workflow.md#销售台账导出)和[API](docs/modules/sales/api.md#销售台账导出)。

无需新增依赖、DDL或历史回填，不能只更新HTML；加载routers/sales.py、services/financial_facts.py、services/sales_export.py、共享page-interactions.js及两份页面，后端新路径需重启进程后生效。服务启动仍有既有写入，按原环境预检与授权流程处理，本轮未重启8010、连接目标库或部署生产。导出请求只SELECT，取数后释放只读事务再生成文件。

验证入口：`python -m unittest tests.test_sales_export tests.test_financial_facts -v`、`node tests/sales_export_page_checks.cjs`及既有`inventory_workspace_browser_checks.cjs`。测试使用隔离SQLite/本地静态页面和模拟API，覆盖全筛选范围、店铺隔离、金额/未知值、源记录不改、文本安全、下载和会话隔离；真实MySQL性能及生产历史完整性仍待验证。

## 批次跨创建人编辑与修改日志

2026-10-26起，admin/operator可编辑任意创建人的历史批次并同事务写batch_change_logs；后续已开放已出库及已有补差批次的数量、金额和资料更正，处理规则见下节。原创建人、商品和库存归属不变；批次删除统一采用下节的软作废并保留日志。管理员统一在“操作日志”只读核对前后值；批次列表不再提供日志按钮。

此表属于默认基础结构，**不依赖财务增强开关**。发布必须同时更新后端模型、路由、契约、共享交互脚本及两份页面；只改HTML无法完成授权和留痕。`init_db`会创建缺失日志表，但启动还包含其他既有副作用，不能用启动应用代替生产预检。

1. 离线生成供审核的DDL（不连接数据库）：`python migrations/add_batch_change_logs.py --write-sql output/batch_change_logs.sql`。
2. 正式更新前核实目标库，按既有流程备份并审核新表、InnoDB、utf8mb4、索引和数据库权限；经生产变更授权后再执行DDL及部署。本轮代码开发未操作生产结构或历史业务数据。
3. 表为空时日志页显示暂无记录；不补造历史修改日志。日志保存失败必须让本次批次修改回滚，不能关闭日志校验强行保存。
4. 日志无级联外键，账号改名/删除及批次删除后保留当时身份和批次编号。回退应用版本时保留新增表和日志；旧版可编辑批次但没有此留痕能力，勿让新旧写入进程长期混跑。

同日并发修复：编辑和作废用load_cost_layers(lock=True)，在批次锁内当前读调整来源，避免RR旧快照漏检；日志刷新也用当前读。edit_version覆盖批次及调整明细，缺少编辑版本428、过期409。计算版本本身无需列，已售成本重述另需下节cost_basis列。

更新时必须统一后端、`static/page-interactions.js`、两份页面及外部PUT调用方。旧浏览器需刷新后重新打开编辑，不能省略版本或自动取新版本重试旧表单；新旧后端写进程不能混跑，以免旧进程绕过并发校验。详细契约和回归边界见[库存API](docs/modules/inventory/api.md#编辑并发保护)和[代码映射](docs/modules/inventory/code-map.md)。本轮自动回归使用隔离SQLite/模拟RR与页面VM，不作为真实MySQL锁等待或生产部署证据。

## 批次强制删除与作废

2026-10-27起，批次列表移除普通垃圾桶和旧删除函数，未出库、部分出库及售完批次统一走“强制删除”软作废。旧`DELETE /batches/{id}`保留为deprecated入口，对通过角色校验的请求返回410 `batch_delete_retired`，不执行库存读写或追加成功日志；旧浏览器和调用方须改用带`reason`、`edit_version`的`POST /batches/{id}/void`。更新后应刷新页面，不能只移除按钮而保留旧物理删除写入逻辑。

管理员或运营“强制删除”历史批次使用软作废；两者均可跨创建人作废共享批次。模型增加`inventory_batches.voided_at DATETIME NULL`、`voided_by INT NULL`、`void_reason VARCHAR(1000) NULL`。已售、成本补差和快照记录仍引用原批次，不做物理级联删除；原数量/剩余数量保留供审计，但FIFO、商品当前库存和动态存货不再计入它。原销售人民币利润、月度毛利以及原销售期间损益中的FIFO成本、存货跌价准备、销售转销改为待核对/留空，旧月度版本不覆盖。作废需管理员或运营角色、非空原因和当前edit_version，行锁内同事务写批次与action=void日志；批次字段落库并刷新后才生成日志及响应，确保时间和版本与数据库一致。重复/并发旧版本409。活动列表默认不显示，管理员和运营可用“查看已作废批次”读取/导出，日志仅管理员从统一入口查看；查看者无权作废或查看已作废批次。

店铺损益及财务附件重算时，从入库日起排除已作废批次的计提。实际销售引用作废批次时，包含该销售日期的期间返回相关金额待核对。回归见[test_store_profit_loss_report.py](tests/test_store_profit_loss_report.py)的`VoidedBatchProfitLossTests`，计算口径见[报表流程](docs/modules/reports/workflow.md)。

页面作废成功后刷新若失败，也须先核对会话版本，退出或重新登录后不显示旧提示。回归见[batch_edit_page_checks.cjs](tests/batch_edit_page_checks.cjs)，覆盖两份页面的退出及同账号重新登录场景。

发布前在目标库备份并确认三列不存在/类型正确，审核离线DDL：`python migrations/add_batch_void_fields.py --write-sql output/batch_void_fields.sql`。该脚本只写SQL文件；`migrate.py`也有兼容补列，但应用启动还执行其他既有写入，不能用启动替代生产结构预检。需获得目标环境变更授权后单独迁移并统一更新后端、两份页面和共享JS；旧写入进程不认识voided_at，会再次出售已作废的原剩余库存，不能与新版混跑。回退应用时保留列和原数据，需先阻止旧版销售写入，不能通过直接清除作废字段恢复库存。隔离测试入口：[test_batch_void.py](tests/test_batch_void.py)、[batch_edit_page_checks.cjs](tests/batch_edit_page_checks.cjs)；真实MySQL锁等待、目标库结构和历史利润需另行验证。本次代码修改未执行生产DDL或作废任何实际批次。

## 已出库批次编辑与成本重述

2026-10-26按用户追加确认开放数量、采购/物流金额及单号。保存必须保留实际已售数，新余量=新入库数−已售数，数量不能小于已售。随后按用户选择完全取消批次编辑时的入库日/既有销售日限制；已售明细不重分配，历史日期矛盾在存货准备回放中继续标记待核对，相关金额可能留空；新销售仍按销售日筛选已到货批次。首次重述在inventory_batches.cost_basis冻结原数量和成本构成，原unit_cost及FIFO明细单价不回写；新金额转为追加差额凭证，追溯原销售月。旧月度版本保留，复核后另存新版。

1. 离线生成加法列DDL：`python migrations/add_batch_cost_basis.py --write-sql output/batch_cost_basis.sql`。不连接数据库、不执行迁移、不回填历史数据；migrate.py也包含兼容补列，但启动仍有其他写入，不能代替预检。
2. 获准更新目标环境前，备份并确认cost_basis JSON NULL、日志表及8张财务增强表已准备，按[财务增强结构与启用](#财务增强结构与启用)启用FIFO_FINANCIAL_CONTROLS_ENABLED。本轮未迁移或启用生产。关闭时只开放单号/发货资料等不改成本的更正；受保护数量/成本修改明确返回503，不假装完成。
3. 统一后端和两份页面/共享JS，外部PUT调用方须采用edit_values回填有效金额，提交打开时edit_version及cost_edit_mode=restate。未声明模式428，防止旧页面拿原字段覆盖已确认成本；没有新增用户确认弹窗。
4. 修改与数量、原成本依据、差额凭证、财务审计和批次日志统一提交，任何失败全回滚。自动差额不等于四项账单已核对；凭证按四位小数保存，单位分摊有正常尾差。
5. 数量更正后的旧补差冲销按原分配行quantity校验与取反，不能用新数量摊薄负成本检查。旧代码不认识原成本依据和新编辑协议，不能与新写入进程混跑，也不能通过关闭财务功能隐藏已有调整。

回归入口：[test_batch_restatement.py](tests/test_batch_restatement.py)、库存[代码映射](docs/modules/inventory/code-map.md)。SQLite/页面模拟验证不等于真实InnoDB锁等待或生产验收。

## 2026-10-16 修复及更新注意

- 本次涉及商品图片服务、销售路由/FIFO、models.py、migrate.py、schemas.py、报表路由和两份页面，不能只上传HTML。损益页面新增update_scope=current，保留人工上月/年累计值；默认API仍整体替换，必须前后端一起更新。详细逻辑和验证见[修复记录](docs/development/2026-10-16-project-safety-fixes.md)。
- 启动兼容迁移新增sales.order_claim（可空VARCHAR(64)）和uq_sales_order_claim唯一索引；历史值保持NULL，不改写订单/成本。正式库先备份并确认DDL权限、索引创建的锁等待及回滚安排，统一更新所有销售写入进程；旧代码不会写占位值，不宜混跑。启动仍有其他既存迁移/历史修复副作用，不可当只读验证。
- 仅本地127.0.0.1:3309 / inventory_fifo_test已在明确授权后补订单结构、完成InnoDB验证，临时业务记录已清理且既有数据摘要一致。新增结构保留、自增推进。tests/mysql_sales_integrity.py默认只读检查；--apply-local-order-schema才有写入，不得用于生产。
- 入库其他成本现在自动计入09/10/12；财务应重新导出，并核对历史人工科目是否重复录过同笔费用。历史已用未来入库扣减的销售不会自动重写，需要业务核对后另定处理方案。
- 图片更新保留旧文件；历史HTML/SVG访问返回404，正常新图片重新编码，动图保留首帧。没有清理历史uploads。本次没有重启应用或发布服务器，运行中进程是否已加载本次代码需在获准更新时确认。

## 项目概览

- FastAPI + SQLAlchemy 异步 ORM + MySQL 的 FIFO 库存成本核算系统。
- 入口为 `main.py`；根路径 `/` 返回 `templates/index.html`，接口文档为 `/docs`。
- Compose 服务名 `web`，容器名 `fifo-inventory`，端口映射为宿主机 `8006` 到容器 `8000`。
- 商品图片在项目根目录 `uploads/`，挂载到容器 `/app/uploads`，访问路径 `/uploads/<文件名>`。
- `tests/` 是 `unittest` 自动化测试；`test_main.http` 是手工请求示例。

## 每次运行前检查

1. 阅读本文件和项目根目录的 `.env`，不要把密码复制到日志、截图或文档。
2. 检查 `MYSQL_HOST`、`MYSQL_PORT`、`MYSQL_DATABASE`、`MYSQL_USER`、`MYSQL_PASSWORD`。当前本地备份测试库位于 Docker `fifo-mysql8-test` 容器（MySQL 8.0.46），宿主机连接为 `127.0.0.1:3309`、用户 `fifo_local_app`、库名 `inventory_fifo_test`；本地 `.env` 使用已有的独立本地凭据。原 `mysql57` 与 `127.0.0.1:3308` 的 `inventory_fifo` 保留。Web 容器不能直接使用此宿主机回环地址，Docker 部署须另配容器可达的数据库地址。
3. 店铺损益表通过 OA HTTP 接口或 PostgreSQL 直连取数。两种方式都要填写目标企业的 `OA_EXPENSE_API_CORP_ID`。HTTP 另配 `OA_EXPENSE_API_BASE_URL`、`OA_EXPENSE_API_TOKEN`。直连将接口地址留空，填写 `OA_DB_HOST`、`OA_DB_PORT`、`OA_DB_DATABASE`、`OA_DB_USER`、`OA_DB_PASSWORD`。切换前用同一批审批核对工资、个税和社保公积金公司金额。
   如果 OA PostgreSQL 与服务器同机且 OA 项目的 `PGHOST=localhost`，Docker 部署时将 `OA_DB_HOST` 配为 `host.docker.internal`；Compose 已加入 Linux 所需的 host-gateway 映射。若 PostgreSQL 在内网主机，则填写该内网地址。
4. 确认运行服务器能连接 MySQL，且数据库账号有建表和改表权限。应用启动会创建缺失表。
5. 确认 `uploads/` 可写、磁盘空间足够、宿主机端口 `8006` 未被占用。
6. 生产环境必须更换数据库密码、默认账号密码和 JWT 密钥，并使用 HTTPS/反向代理。
7. 启动后检查日志，确认数据库连接、建表和默认用户初始化没有异常。

## 启动与停止

在 `docker-compose.yml` 所在目录执行：

```bash
docker compose up -d --build
docker compose logs -f web
```

访问 `http://服务器地址:8006/`；接口文档为 `http://服务器地址:8006/docs`。

```bash
docker compose stop
docker compose restart
docker compose up -d --build
```

本地开发或排障：准备 `.env` 和可用 MySQL、安装 `requirements.txt` 后运行：

```bash
python -m uvicorn main:app --host 127.0.0.1 --port 8010
```

`tests/mysql_fifo_concurrency.py` 的真实 MySQL 并发验证固定只接受 `127.0.0.1:3308` 的 `inventory_fifo`，会创建并清理测试业务记录；当前 `.env` 指向新的备份测试库，直接执行该脚本会被目标校验阻止。需要运行时，先核实并切换到旧的独立测试连接，不能取消保护后对备份副本执行。普通单元测试命令为 `\.venv\Scripts\python.exe -m unittest discover -s tests -v`。本机端口 `8006` 当前已由其他项目占用，因此上面的直接运行示例使用 `8010`。

## 服务器备份的本地恢复

### 2026-11-23 本地数据与图片刷新

本节记录当次恢复完成时的结果，不表示此后的实时数据库状态。按用户当时授权，使用 `D:\inventory_fifo_20261123.sql` 刷新 `127.0.0.1:3309 / inventory_fifo_test`，跳过旧本地数据备份。先在 `fifo-mysql8-test` 的临时库导入并核对 25 张来源表，再补齐本地缺少的 `non_inventory_sku_rules` 表和 `sales.business_metadata JSON NULL` 字段。数据通过显式列映射在同一事务中替换，90 项行数、逐字段及外键校验通过。当时本地共 26 张表，额外的业务审计表为空。

恢复后有商品 129、入库批次 159、销售 2,448、销售成本明细 2,449、结算记录 2,187、店铺 4、用户 16。应用数据库账号读取及库存数量边界检查通过。`D:\fifo_uploads_20261123.tar.gz` 中的 58 张图片已恢复到 `uploads/`，57 个商品图片引用全部通过本地静态资源请求核对。临时校验库和解压暂存目录已清理，核验摘要保存在 Git 忽略目录 `output/server-refresh-20261123-hrnevdun/verification.json`。

### 2026-11-03 本地数据更新

按用户授权，以 `D:\inventory_fifo_20261103_014359.sql` 的服务器数据替换 `127.0.0.1:3309 / inventory_fifo_test` 本地数据，未备份旧本地数据。文件为 MySQL 8.0.46 的完整结束 SQL，包含20张表；先在同一本地容器的临时校验库导入并核对 INSERT 行数、字段类型、唯一约束和外键，再仅按显式列映射在事务中替换数据，没有对目标库执行备份里的旧建表语句。

本地25张表的字段、索引和外键结构保留；服务器缺少的 `batch_impairment_stores`、`batch_impairment_rules`、`batch_impairment_rule_stores`、`business_operation_logs`、`inventory_stock_counts` 保留为空表，不补造归属、审计或盘点历史。82项事务内行数/逐字段/外键检查通过，重启后共有业务数据仍与备份一致：商品51、批次76、销售49、FIFO成本明细49、用户15、快照181、批次日志41。认证会话是运行时数据，启动后不要求与备份行数固定一致。

8010已按原方式重启，首页和认证配置返回200；本地连接配置、业务源码、上传文件和其他数据库未修改，临时校验库已清理。51条商品图片引用均缺少本地文件，SQL不含图片内容，需另同步服务器 `uploads/`。本机校验摘要在 Git 忽略目录 `output/server-refresh-20261103-vdlp0vdj/`；仅适用于该本地测试库，不代表生产迁移或完整财务验收。

以下为2026-10-12首次恢复的历史记录。

2026-10-12 已将 `D:\inventory_fifo_20261010_115703.sql` 恢复到独立的本地测试库。备份约 3.4 MB，包含完成标记；其服务器版本为 MySQL 8.0.46，表排序规则为 `utf8mb4_0900_ai_ci`。没有修改备份文件内容，也没有连接生产数据库执行恢复。

| 项目 | 本次核实的本地配置 |
| --- | --- |
| Docker 容器 / 镜像 | `fifo-mysql8-test` / `mysql:8.0.46` |
| 连接地址 / 库名 | `127.0.0.1:3309` / `inventory_fifo_test` |
| 本地账号 | `fifo_local_app`，凭据保存在 Git 忽略的 `.env` |
| 数据卷 | `fifo-mysql8-test-data`，挂载 `/var/lib/mysql` |
| 旧测试环境 | `mysql57` / `127.0.0.1:3308` / `inventory_fifo`，保留 |

恢复后逐表核对 17 张表，共 5,631 条记录，与 SQL 备份中的插入数量一致；其中商品 48、入库批次 72、销售 1,396、销售成本明细 1,396、用户 12。17 张表均为 InnoDB；外键关联没有孤立记录，批次没有负库存或剩余数量超过入库数量的记录。当前 ORM 所需字段均存在，应用的 SQLAlchemy/aiomysql 异步连接已成功读取导入数据，旧测试库逐表数量保持不变。核验摘要保存在 Git 忽略的 `output/local-db-restore/verification.json` 与 `application-connection.json`，不包含凭据或业务原始行。

恢复阶段仅导入 SQL 并切换本地 `.env`。随后于 2026-10-12 在 `http://127.0.0.1:8010` 成功启动应用，正常执行 `main.py` 的建表、兼容迁移、用户初始化和月末快照检查；首页及 `/openapi.json` 均返回 HTTP 200。启动后再次读取本地库，商品 48、入库批次 72、销售 1,396、用户 12、存货快照 105、会计期间 3、导入批次 5，数量与恢复时一致。

后续对 `2026-09-30` 存货报表执行只读数据库计算核验、本地 HTTP 查询与 Excel 导出核对：68 行金额一致，相关 34 项回归测试通过，已有快照内容未改变。其中 15 行缺少对应的 8 月末批次快照，上月账面差额保留未知；规则历史及缺失原因仍待业务核实。独立核验范围与限制见[报表流程](docs/modules/reports/workflow.md#自动月末快照与比较值)，完整财务业务验收及生产更新仍待验证。

OA 未配置，店铺损益中需要 OA 自动取数的字段不代表生产完整结果。SQL 只包含商品图片路径；本次检查的 48 个图片引用在本机均缺少对应文件，服务器 `uploads/` 图片文件需要单独备份和复制。

重启本机后如测试库未运行，可以执行 `docker start fifo-mysql8-test`。在现有虚拟环境中，按上方 `8010` 端口命令启动本地项目即可使用导入的数据；使用前仍须核对实际 `.env` 和端口。

Windows PowerShell 终端已位于 `D:\product\FastAPIProject` 时，只需执行以下一条命令。切换目录与启动命令应分别执行，不能拼接成同一条 `Set-Location` 命令：

```powershell
.\.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8010
```

## 启动逻辑与配置

`main.py` 启动时先执行 `database.init_db()`，用 SQLAlchemy `create_all` 创建缺失表；再执行 `migrate()` 添加缺失的兼容字段；最后执行 `auth.seed_users()`，仅在 `users` 表为空时创建默认用户。这不是完整的版本化迁移。

`database.py` 从项目根目录 `.env` 读取 MySQL 配置，使用 `mysql+aiomysql` 异步连接。当前 `.env` 适合直接在本机运行 FastAPI；Docker 容器内的 `127.0.0.1` 指向容器自身，因此 Docker 或服务器部署必须单独配置数据库地址。浏览器使用可撤销的24小时Cookie会话；local/hybrid兼容无Cookie的HS256 Bearer。Compose 已要求 JWT_SECRET 并传入认证配置，生产显式使用强随机值。EIMS 参数与回调注册见[接入说明](docs/modules/auth/eims-sso-setup.md)。

直连查询按 `OA_EXPENSE_API_CORP_ID` 和运营支出流程筛选已通过审批。办公场地费用按申请日期归期，拉丁购的租金和电费合计后均分给有效店铺。工资中国按申请日期和明细部门归期，个税归发起上月，社保公积金公司部分归发起当月。平摊管理费用按费用所属月向每家匹配店铺计入一次。配置了直连账号但遗漏企业标识时，报表提示配置错误。[报表 OA 来源](docs/modules/reports/workflow.md#oa-来源)

## 文件职责

```text
main.py                 应用入口、生命周期、首页、静态 uploads
database.py             .env、异步 MySQL 引擎、会话、建表
auth.py                 Cookie/Bearer 认证、密码、角色与初始用户
models.py               29 张 ORM 表，含批次修改日志；8 张财务增强表默认关闭
schemas.py              Pydantic 请求和响应模型
migrate.py              启动时自动执行的兼容迁移
routers/auth.py         本地登录、建号、启停、角色/店铺和密码管理
routers/eims_auth.py    EIMS 登录、回调、退出和登录配置
services/auth_sessions.py  Cookie/CSRF、独立认证事务、刷新和撤销
routers/products.py     商品和图片上传
routers/batches.py      入库批次与单件成本
routers/inventory.py    共享库存总览、日结与受限来源明细（只读）
services/inventory_activity.py  当前有效批次/FIFO/日志重建每日进出
static/inventory-workspace.js  库存三视图、来源弹窗及会话隔离
routers/sales.py        销售记录和 FIFO 出库
routers/reports.py      月度报表
services/fifo.py        FIFO 扣减和利润计算核心
templates/index.html    单页中文管理界面
uploads/                商品图片的持久化目录
mysql-init/init.sql     root 密码初始化 SQL，web 服务不会自动执行
Dockerfile              Python 3.13-slim 构建和 uvicorn 启动
docker-compose.yml      web 服务、8006:8000、uploads 挂载、MySQL 环境变量
```

## 数据模型与业务规则

数据库 ORM 定义了 34 张表（8 张财务增强表及1张扩展业务审计表默认关闭）。以下五张是 FIFO 核心表，其余用于店铺、导入、结算、财务报表与认证状态；完整字典见[数据库总览](docs/knowledge/database.md)：

- `users`：用户名唯一、密码哈希、角色 `admin`、`operator`、`viewer`，非管理员可绑定一个店铺。
- `products`：SKU 唯一、名称、图片路径。
- `inventory_batches`：批次、入库和剩余数量、采购价、钉钉单号、总金额、头程/尾程/其他成本及其可选单号、单件成本、发货和入库时间、创建者。总金额由用户填写，后端固定计算采购单价为 `总金额 ÷ 数量`，不接受前端覆盖；旧接口未传总金额时仍兼容采购单价输入。
- `sales`：订单、数量、销售单价、FIFO 总成本、平台费、利润、创建者及导入时固化的店铺。
- `sale_cost_details`：一笔销售对应的批次扣减明细。

单件成本：

```text
purchase_price + (shipping_cost + last_mile_cost + other_cost) / quantity
```

利润：

```text
selling_price * quantity - total_cost - platform_fee
```

FIFO 依据批次 `arrived_at`、批次 ID 升序，从 `remaining_quantity > 0` 且未作废的批次扣减。`services/fifo.py` 使用 `SELECT ... FOR UPDATE` 锁定商品的可用批次，在事务提交或回滚前保持锁；等待中的销售随后读取最新剩余数量，再决定是否扣减。销售导入在逐行分配库存前锁定所有涉及商品的可用批次，批次编辑和作废也先锁目标行、当前读成本来源并校验版本，编辑另复查已售数量。此规则依赖 MySQL/InnoDB，新增直接修改库存的代码必须沿用事务内加锁和复查。一次销售跨多个采购成本不同的批次时，`total_cost` 为各批次 `unit_cost × 扣减数量` 之和，页面展示的 FIFO 成本单价为 `total_cost ÷ 销售数量`；这里使用包含采购价和物流费用的单件成本，保证与库存计价口径一致。库存不足时，手工销售返回 HTTP 400；订单详情批量导入按 Excel 行顺序逐行判断，每一行及其所有组合商品只有在库存能够完整满足时才整行扣减，否则整行进入待确认且不扣任何库存，剩余库存可继续匹配后续数量更小的行。

订单详情导入会解析 `A*3`、`A+B*3` 等商品名称。跨商品组合按同一导入文件中、同币种且日期最接近的单独销售价格分摊组合销售额和平台费；单独价格优先取 `商品原价小计 ÷ 数量`，缺失时回退到 `净商品销售额 ÷ 数量`，组成数量会计入权重。任一组成商品没有可用的单独售价时，整条结算行进入待确认区，不创建销售或扣减库存。

## API 与角色

业务接口按 Cookie 会话（写请求带 CSRF）或允许模式下的传统 Bearer 鉴权；用户仍由管理员创建，EIMS 不自动建号。模式和16个认证接口见[认证 API](docs/modules/auth/api.md)。

- `admin`：全部功能和用户管理。
- `operator`：共享商品读写，批次编辑和软作废均可跨创建人并留日志，作废须填写原因及当前版本；敏感销售和损益按当前店铺限制。
- `viewer`：可写共享商品/平台SKU；批次、销售及损益只读。完整权限和隔离例外以[权限矩阵](docs/knowledge/authentication.md)为准。

主要接口：`/auth/*` 登录和用户管理；`/products` 商品和图片；`/products/options` 商品下拉框轻量数据；`/batches` 入库批次；`/batches/export?batch_ids=1&batch_ids=2` 导出一个或多个批次为带图片 Excel；`/sales` 销售和成本明细；`/reports/monthly?start_date=YYYY-MM-DD&end_date=YYYY-MM-DD` 月度报表。

商品、批次和销售列表在传入 `page`（从 1 开始）与 `page_size`（1-100）时返回 `{items,total,page,page_size}`，供页面服务端分页使用；超过末页会自动返回最后一页。不传 `page` 时保留原有数组响应，兼容旧调用。商品/批次未勾选时的批量导出仍导出全部匹配数据。应用启动迁移会补齐批次按到货时间和 ID、批次商品加到货时间、销售时间和销售创建人加时间的索引；首次生产部署前应先备份数据库。

07存货导出按FIFO销售重建报告日及上月末剩余库存，期末准备按累计比例计算一次；账面为现存库存成本减期末准备，本月计提仅为现存库存本月新增准备。上月用相同余额规则重算，不读/补建准备余额快照，不能导出未来日。后台仍按Asia/Shanghai生成上一完整自然月的原准备余额快照，已有快照不覆盖；无人工结账页面或公开会计期间接口。

## 前端行为

前端有商品、入库、图册、销售、报表和管理员用户管理。入库表单在头程运费、尾程派送费和其他成本后各提供一个可选的钉钉单号字段：头程运费钉钉单号、尾程派送费钉钉单号、其他成本钉钉单号；批次列表、“显示字段”面板和 Excel 导出表头同步使用这些名称。批次操作栏可单条导出，列表工具栏可批量导出当前列表，导出 Excel 会嵌入商品图片。图册图片右下角提供下载按钮。批次字段勾选只影响页面列显示，不筛掉批次、修改数据库或影响 FIFO 成本。管理员可在用户管理中建立店铺，并将非管理员账号绑定到一个有效店铺；未绑定店铺的运营账号不能执行销售文件导入。导入时会把用户当时绑定的店铺同时固化到销售和结算记录，之后改绑不会改变历史店铺归属。销售页面按天录入，会自动把 `selling_price` 与 `platform_fee` 传为 `0`，订单号为 `日期-SKU`。CSV 格式为 `SKU,YYYY-MM-DD,数量`，逐行调用销售接口。销售列表按“销售单录入模板”展示店铺、日期、SKU、产品名称、销售数量、人民币销售单价、FIFO 成本单价、人民币销售收入、销售成本、人民币平台费和人民币毛利，并在表尾汇总当前页。非 CNY 导入按订单日期从 Frankfurter/ECB 获取历史汇率，非交易日使用该日之前最近的可用交易日；汇率、实际汇率日期和来源在导入时固化到结算行，页面只显示人民币金额并在销售单价悬浮提示中保留原币与汇率依据。汇率缺失会阻止导入，不能静默按零处理。每次成功上传会创建 `sales_import_batches` 记录；导入人可撤销自己的文件，管理员可撤销全部文件，撤销会按 `sale_cost_details` 恢复原 FIFO 批次库存并删除该批次产生的销售、分摊和结算行，导入批次保留为已撤销状态。新导入记录优先展示导入时固化的店铺，旧记录没有固化店铺时才尝试通过有效店铺 SKU 映射推断，否则标记为未关联店铺。需要准确利润时，必须通过 API 传入真实售价和平台费，不能把当前页面录入的利润当真实利润。

界面样式以桌面端为主：统一使用浅灰画布、白色内容卡片、深色标题栏和红色主操作色；批次列表使用固定最小宽度的横向滚动宽表，避免字段标题被压缩成竖排；商品、销售、报表和用户列表也使用统一的表格容器、表头、边框和按钮样式。该次视觉调整只修改前端 HTML/CSS，不改变 API、数据库字段、导出逻辑或权限行为。`templates/index.html` 是运行时首页，根目录 `index.html` 与其保持同步。

批次与商品列表默认每页显示 20 条，可切换为每页 10、20、50 或 100 条并通过页码翻页。复选框选择会跨页保留，表头全选仅选择当前页；选中一条或多条后点击“批量导出”只导出所选记录，没有任何勾选时导出当前完整列表。批次列表提供“搜索商品”输入框，可按商品名称、SKU 或批次号模糊搜索；搜索结果同样可分页、勾选和导出。批次宽表使用固定高度的独立滚动区域：仅保留表格底部原生横向滚动条，数据较多时横向滚动条固定在该区域底部、表头固定在区域顶部，无需滚到整个列表底部即可左右查看字段。编辑商品和编辑批次均在页面中央固定窗口中打开，不再调用 `scrollIntoView` 改变页面滚动位置。

商品列表同样提供左侧复选框、表头全选、单条导出和批量导出；勾选商品后批量导出只导出所选商品，未勾选时导出当前商品列表全部商品。`GET /products/export?product_ids=1&product_ids=2` 返回带商品图片的 Excel，权限与商品查询一致。

### 商品批量新增

2026-10-12 新增商品列表“批量导入”入口。下载模板，填写 SKU、商品名称、商品类型、安全库存四列，选择 .xlsx 后校验预览，核对新增/跳过/错误行，确认导入并下载结果。有错误须修正后重新预览；已有 SKU 保留原资料。每次最多 2,000 条、5 MB，SKU 按文本填写以保留前导零；新品安全库存填 0，预览有效 15 分钟。导入不包含图片、批次库存、成本和历史日期。

三种现有角色均可使用，商品与当日规则统一提交，失败整批回滚。无需新增依赖或数据库结构迁移；更新 Python 文件后需要重启应用，页面需刷新。具体契约与维护入口见[商品导入流程](docs/modules/products/workflow.md#商品-excel-批量新增)、[商品 API](docs/modules/products/api.md#批量新增契约)。

真实 MySQL 手工验证脚本为 `python -m tests.mysql_product_import`，运行前显式设置专用 PRODUCT_IMPORT_TEST_* 变量并核实本机目标，不能复用 `inventory_fifo_test` 或生产数据库。脚本保留专用库测试记录，常规 unittest 不会执行它。

### 存货成本追溯与 SKU 汇总

以下为2026-10-12调整前的功能/运行验证历史记录，不代表2026-10-15新口径验收。最新实现见下方持有期间计提及销售转销一节。

2026-10-12 报表增加原始入库数量/成本、累计销售出库数量/成本四列；现存库存成本、累计准备和账面价值明确标注现存口径。选择“批次明细”或“按SKU汇总”后可导出当前视图；财务附件保留原有工作表顺序，末尾追加 `07-存货SKU汇总表`（管理员共5张，非管理员4张）。SKU 汇总纳入截止日前全部批次，包括已售完旧批；各批沿用自己的成本与规则，累计入库/出库合计可能不同于批次明细。

接口新增 `GET /reports/inventory-impairment/summary`，独立导出增加可选 `view=batch/sku`，默认兼容原批次导出。无需增加依赖或迁移数据库；更新 `routers/reports.py` 和两份首页后重启应用并刷新页面。批次/FIFO/跌价算法和账面价值公式保留，历史快照未知值不补零；新增查询同样可能补建快照，不能默认视为只读。完整说明见[存货字段说明](docs/modules/reports/inventory-impairment-fields.md)。

如果新增数量列显示 `undefined`、对应金额显示 `-`，先排查页面与后端版本是否一致，不要直接补录历史数据。首页每次请求读取模板文件，而后端 Python 路由在进程启动时加载，因此只刷新页面可能出现新页面配旧接口。可只读检查 `/openapi.json` 是否包含 `/reports/inventory-impairment/summary` 路径，以及独立导出的 `view` 参数；缺少这些定义时应更新并重启后端，再刷新报表。四个新字段由已有批次入库量、批次单价和销售成本明细动态计算，不需要新增数据库列或回填报表金额。若数据库不可用，应先恢复对应环境的数据库；重启整个 Docker Desktop 会影响其他本地容器，须确认范围。

功能实现阶段59项受影响模块测试、两份页面脚本语法及10项DOM模拟交互检查通过。对独立本地备份库做只读核验，替换快照生成并禁止写 SQL/commit：68行明细、72个全部批次、48行SKU汇总，976个Excel数值与计算一致，成本勾稽差异0，快照内容校验值未变。核验摘要和Excel位于Git忽略的 `output/inventory-cost-summary/`。

2026-10-12 完成本地运行排查：旧进程未加载新增接口定义；经授权重启本机 Docker Desktop，恢复测试库后启动更新后的 8010 应用。实际鉴权 HTTP 验证中，9月30日为68行明细/48行SKU汇总，10月12日为64行明细/48行SKU汇总，四个新增字段全部有值；912个接口数值及448个实际导出Excel数值与数据库来源一致。应用启动与查询前后，入库批次、销售、销售成本明细、会计期间和库存快照共五张表的数量及内容哈希一致，没有回填历史金额。证据为 `output/inventory-cost-summary/live-backend-verification.json`，两份当前视图导出为 `live_20261012_batch.xlsx`、`live_20261012_sku.xlsx`。浏览器自动检查因无法可靠识别当前URL被工具中止，真实页面视觉验收仍待验证；本次未操作生产或部署服务器。

## 持有期间计提及销售转销（2026-10-15现行）

07新增期初准备、本月总计提、本月销售转销；每天按实际在库层增加准备，销售当天先计提再出库。新增服务 `services/inventory_provision_movements.py`，同步 `routers/reports.py`、`schemas.py`、`templates/index.html` 和根目录副本；不能只上传页面。无需新依赖或数据库迁移/金额回填，Python更新后重启已核实的目标应用并重新导出Excel。旧快照保持原样，财务数据会按现有流水重算。

历史时序异常金额及不完整合计留空；跨店/缺失归属的损益准备和转销待核对，不猜测承担店铺。查看状态、比较说明、损益warnings及Excel备注，不能用0填补。最新验证及边界见[实施记录](docs/development/2026-10-15-holding-period-impairment.md)。本地8010已加载此版本，服务器未发布。

## 历史：静态期末准备余额（2026-10-15早期版本）

账面=报告日剩余数量×批次单价−期末累计准备；新品100件×10元，售40件、库龄40天时，现存成本600、累计准备120、账面480。本月列只统计期末仍在库商品本月新增准备；上月账面按上月末真实余量重算，差额含销售/入库影响。原始入库/销售成本追溯列保留，售完期末准备/账面为0。

同步更新 `services/inventory_balance_impairment.py`、`routers/reports.py`、`templates/index.html` 和根目录副本，保留共享 `services/inventory_impairment.py` 规则。无需新依赖、数据库迁移或金额回填；更新Python代码后需重启已核实的目标应用，刷新报表并重新导出Excel。07查询/导出不补建快照；启动仍有原有写入，重启前必须核实本地/获准目标。当前未发布服务器。字段和验证见[字段说明](docs/modules/reports/inventory-impairment-fields.md)及[开发决策](docs/development/2026-10-15-inventory-balance-impairment.md)。

本次170项单元测试及两份页面70项模拟检查通过；已核实本地MySQL备份两期各72批次/48个SKU，独立复算、实际鉴权HTTP及Excel结果一致，8010已重启加载余额版本。七张核心事实/规则/快照表在核验及重启前后哈希一致。此结果不代表生产或真实SSO/密码登录已验收，详见上述开发决策。

## 历史：财务自定义逐日累计（2026-10-12，已被2026-10-15替代）

以下部署文件及验收记录仅对应当时版本，不能作为当前操作清单或当前金额依据。

07明细/汇总/独立导出与财务附件同步改为逐日金额累计：每日销售后库存×当天累计比例×批次单价；原始入库成本减累计跌价，可为负。单日比例最多90%，合计金额不封顶；本月只加总当月各天金额，已售完批次保留售前累计。两种视图包含全部已到货批次。

无需安装依赖、数据库迁移或回填报表金额。发布文件包含 `services/inventory_daily_impairment.py`、`routers/reports.py`、`templates/index.html` 和根目录 `index.html`，连同相关测试/文档同步；不能只更新页面。更新后重启应用并刷新报表，接口字段名不变但金额语义已改变，详细见[字段说明](docs/modules/reports/inventory-impairment-fields.md)。

上月比较从相同保存流水重算，不依赖旧准备余额快照。应用启动仍有迁移/快照检查，执行前核实本地或获准目标。自动快照和店铺损益继续用原余额口径。旧导出文件不会自动重算，财务应重新导出所需日期。只导入盘点库存且缺少先前业务流水时不能自动补齐真实历史。

新口径已通过58项相关回归、两份页面脚本语法和22项DOM模拟检查；本地备份的两个截止日各72个批次/48行SKU，直接SQL复算与实际鉴权HTTP及Excel一致。8010已重启加载新版本，七张核心事实/快照表在重启和核验前后数量/内容哈希相同。证据位于Git忽略的 `output/daily-finance/`，详细验证边界见[开发决策](docs/development/2026-10-12-daily-accumulated-impairment.md#本次实际验证)。这些结果不代表生产已更新或历史事实完整。

## 默认账号与敏感信息

仅 users 为空时初始化 admin/operator/viewer 三种角色；首次部署立即设置安全密码，文档和初始化日志不记录密码。源码的初始账号、数据库及 JWT 默认配置不能用于长期生产；部署密钥仅在受控后端配置保存，禁止复制到聊天/Git。EIMS 客户端和 Token 加密密钥与数据库/JWT 密钥分别维护。

## 已知问题与维护风险

1. Compose 已要求 JWT_SECRET；源码仍有默认配置和初始账号，生产需显式设置并改密。SSO 真实客户端/日志/撤权行为待联调。
2. `viewer` 当前可修改商品和平台 SKU 映射；若该角色应只读，需调整服务端权限。
3. 月度报表会过滤 operator 的销售，但库存汇总未按用户过滤，可能泄露全局库存。
4. 删除商品或用户没有显式级联策略；有批次或销售关联时，删除前必须备份并确认外键影响。
5. FIFO 扣库、导入预检和批次编辑/作废已有行锁；并发库存写入必须沿用该事务约束，且大批量导入可能增加锁等待时间。
6. 批次号按到货日前缀的最大有效序号加一，唯一约束冲突后最多尝试三次，仍冲突返回409；目标环境并发入库待验证，见[库存流程](docs/modules/inventory/workflow.md#新建批次)。
7. `test_main.http` 使用过时字段 `duty_cost` 且缺少认证头；当前字段为 `last_mile_cost`。
8. `migrate.py` 在应用启动时运行，尚非完整的版本化迁移；部署含结构变更的版本前仍须备份数据库。新增批次留档字段（含三个成本单号）的历史独立脚本为 `migrations/20260820_add_batch_dingtalk_fields.py`，执行前应核对目标库与现有列。
9. 商品图片现有限制大小/像素、实际解码和重新编码，静态/uploads有扩展名及响应头保护；销售文件等其他入口和反向代理上传额度仍需单独核查，见[商品流程](docs/modules/products/workflow.md#创建与图片)。

## 备份与排障

先备份，再迁移、删除或批量导入：

```bash
mysqldump -h $MYSQL_HOST -P $MYSQL_PORT -u $MYSQL_USER -p $MYSQL_DATABASE > inventory_fifo_YYYYMMDD.sql
docker compose ps
docker compose logs --tail=200 web
```

若批次导出约 30 秒后返回 500，日志在 `get_current_user` / `auth_sessions.authenticate` 处出现 `QueuePool ... timeout 30`，说明请求尚未进入导出函数，认证阶段已无法取得 MySQL 连接。先查看同一时段的数据库连接状态、慢查询及 EIMS 复核，再检查文件内容；不要将该异常误判为某个批次或图片数据错误。同一进程内的同 Cookie 请求现从认证首次读取前排队，EIMS 跨进程 Token 轮换仍由 MySQL 会话行锁保证；店铺损益及财务附件读取 OA 前也会先释放 MySQL 读取事务。仍须在服务器复测连接池与导出响应，离线测试不能证明所有连接占用原因已消除。代码见 [auth_sessions.py](services/auth_sessions.py)、[reports.py](routers/reports.py)，口径见[认证流程](docs/modules/auth/workflow.md)与[报表流程](docs/modules/reports/workflow.md)。

数据库核对：

```sql
SHOW TABLES;
SHOW CREATE TABLE inventory_batches;
SELECT COUNT(*) FROM products;
SELECT COUNT(*) FROM inventory_batches;
SELECT COUNT(*) FROM sales;
```

仅当目标库仍缺少钉钉单号、总金额或成本单号字段，且未通过应用启动迁移补齐时，先备份目标库，再执行历史脚本：

```bash
python migrations/20260820_add_batch_dingtalk_fields.py
```

将黄丽瑶名下入库批次的操作归属转给 `Navi` 前，先备份目标库；然后在已更新的 `web` 容器中执行一次：

```bash
docker compose exec web python migrations/20260909_transfer_huang_liyao_batches_to_navi.py
```

该历史脚本仅转移创建人，不改数量/成本；当前跨创建人编辑已无需执行此脚本。已出库批次编辑依照上述成本重述规则，删除统一采用有原因及版本校验的软作废。不得为打开编辑入口而迁移历史归属。

容器无法启动时，依次检查 `.env` 是否完整、MySQL 是否可达、用户是否允许该来源和具备权限、端口 `8006` 是否被占用。不要为了重置问题直接删除容器、数据卷或数据库。

## EIMS 统一登录运行配置

缺省 hybrid；客户端未配置时本地登录仍可用，SSO 按钮不可用。生产域名为 https://fifo.yueweiportal.com，issuer 为 https://eims.yueweiportal.com。配置/注册/账号绑定/验收统一见[接入说明](docs/modules/auth/eims-sso-setup.md)。不要在本地 .env 使用生产公开来源；8010 开发使用空来源或 loopback。

局域网 HTTP 本地登录测试可将 `FIFO_PUBLIC_BASE_URL` 留空，并设置 `FIFO_LAN_HTTP_TEST_ORIGINS=http://192.168.5.238:8010`；该白名单默认空，仅精确接受内网 IPv4 来源且只在 local/hybrid 生效，生产公开来源和 HTTPS 不降级，CSRF/来源校验保留。配置后须重启测试服务，测试结束清空并重启；无新增数据库结构。具体边界、启动命令及会话失败提示见[局域网 HTTP 本地测试](docs/modules/auth/eims-sso-setup.md#局域网-http-本地测试)。

登录反馈由两份首页内联 `authText` 提供，公共交互脚本缺失时仍可用；已登录后商品首屏失败在页面消息区提示，401 仍清会话并返回登录框。验证用 `node tests/auth_page_checks.cjs` 执行实际函数链，不需要启动服务或写数据库；流程及测试边界见[认证流程](docs/modules/auth/workflow.md)与[代码映射](docs/modules/auth/code-map.md)。

新增 users.is_active 和两张认证表会随启动创建/兼容迁移，旧用户默认启用；启动仍有原修复/快照副作用，发布前先备份。每小时清过期认证记录，提供方网络请求按需发生，不在启动时认证真实用户。环境或加密密钥变更后重启应用；密钥更换需重新登录。改密/停用撤销 Cookie，传统 Bearer 吊销限制见[认证概览](docs/modules/auth/overview.md)。

2026-10-13 本地验证：150项 unittest、两份页面48项认证检查通过；真实本地InnoDB验证单次消费/并发一次刷新/撤销，校验既有业务记录一致。8010已更新，Cookie me、商品/72条存货、CSRF和退出通过；旧登录缓存已清理，浏览器需重新登录一次。未安装依赖、修改生产配置/数据库或发布；真实 EIMS 授权、绑定及退出尚未验收。

## GitHub 代码发布与服务器更新

当前 GitHub 公有仓库为 `https://github.com/yueweiit/FastAPIProject`，默认分支为 `main`。服务器通过 `git pull --ff-only` 获取新版本，公有仓库无需在服务器配置 GitHub Token 或 Deploy Key。`.gitignore` 排除了 `.env`、`uploads/`、`output/`、`.deploy/`、虚拟环境和压缩包；仓库只保存代码、Docker 配置和文档。首次发布可参考 `DEPLOYMENT_HANDOFF.md` 第 13 节。服务器更新前必须先确认 `.env` 和 `uploads/` 仍在项目目录，并备份数据库；更新后执行 `docker compose build web` 和 `docker compose up -d --force-recreate web`，再检查容器、日志和 `curl` 页面状态。禁止将个人 Token、数据库密码或服务器密码提交到 GitHub。

## 审阅来源

本文件基于 `FastAPIProject_mefrn.tar.gz` 于 2026-08-19 解压后审阅的源码、部署文件、配置、前端和手工示例整理。`.venv/`、`.idea/`、`__pycache__/` 为第三方或本地生成内容，未作为业务逻辑审阅。

## 变更记录

- 2026-10-14：修复认证的改密/会话竞态、轮换Token后临时故障恢复、延迟退出回调；未新增表/字段，未改变库存/财务口径。160项单元测试、两份页面48项检查及真实本地InnoDB双向用户锁/刷新恢复通过，8010已加载修复版并通过商品、存货、Cookie、CSRF和退出检查。正式EIMS仍待配置和联调；详细逻辑及边界维护于[认证流程](docs/modules/auth/workflow.md)和[方案修复记录](docs/plans/2026-10-13-eims-sso-integration.md#9-2026-10-14-审查问题修复)，未生产部署或提交推送。
- 2026-10-08：FIFO 销售改为锁定可用库存批次后复查数量；销售文件导入在库存预检前锁定相关批次；批次编辑、删除及导入撤销读取批次时使用行锁。无需数据库结构迁移。
- 2026-10-08：在本机 Docker `mysql57` 建立 `inventory_fifo` 和独立测试账号，项目本地 `.env` 指向 `127.0.0.1:3308`。已初始化 17 张表；真实 MySQL 并发验证确认两笔销售争用最后一件库存时仅一笔成功，测试业务记录已清理。
- 2026-10-12：从下载的 MySQL 8.0.46 服务器备份恢复独立本地测试库 `inventory_fifo_test`（`127.0.0.1:3309`），逐表核对 17 张表、5,631 条记录及外键、库存边界，项目 `.env` 已切换，旧测试库保留；随后在本机 `8010` 端口成功启动应用，首页和接口定义检查通过。
- 2026-10-12：增加商品 Excel 批量新增的模板、预览、确认及结果下载，已有 SKU 跳过，商品与规则统一提交；96 项单元测试通过，独立本地 MySQL 8.0.46 验证 2,000 条导入、重复/并发冲突和整批回滚。原业务测试库在验证期间数量和校验值未变化；服务器尚未更新，浏览器视觉验收因自动化工具启动失败待验证。

## 财务增强结构与启用

2026-10-19新增[财务增强模块](docs/modules/financial-control/overview.md)。FIFO_FINANCIAL_CONTROLS_ENABLED默认0，Compose已传递；尚未对目标库执行加表、启用或部署。

1. 先审核基础业务/认证/批次日志表及8张财务增强表和外键/唯一约束/DECIMAL精度，备份并确认InnoDB、utf8mb4及会话REPEATABLE READ。保存版本会拒绝MySQL非REPEATABLE READ；不修改服务器隔离配置。
2. 离线生成DDL（不连接数据库）：

   ```powershell
   .\.venv\Scripts\python.exe migrations/add_financial_controls.py --write-sql output/financial-controls/schema.mysql.sql
   ```

3. 隔离库默认只读核验：` .\.venv\Scripts\python.exe migrations/add_financial_controls.py `。脚本仅接受已核实127.0.0.1:3309 / inventory_fifo_test / fifo_local_app；凭证在本地环境，不输出连接串。只有该库的结构修改已获授权，才增加`--apply-local-finance-schema`创建8表；不创建数据库，不运行migrate/种子/历史修复，不写业务记录。脚本核验字段清单/可空性/外键/唯一键/引擎/隔离级别；精度、字符集、权限及执行计划仍需审核DDL和实际结构。
4. 正式环境由有权限维护者另行审核和执行加法DDL，脚本的隔离目标保护不可移除；本次没有生产授权。MySQL DDL不能依赖事务回滚。已有同名表不自动改造，结构差异需逐项处理。
5. 验证完成后持久配置FIFO_FINANCIAL_CONTROLS_ENABLED=1，按既有发布流程加载新代码。应用启动会运行既有迁移、初始化、快照等写入副作用；不能用启动代替预检。确认实际静态脚本、22个新API、角色/店铺、实际账单和旧版导出。
6. 补录9月成本后到9月工作台比较旧版，复核并保存新版；旧版不覆盖。已有财务记录时不能通过关闭开关回退版本：init_db会拒绝启动，避免成本/费用静默恢复旧值。不要删除表/凭证或批量回填原FIFO成本，回滚需要保持可读取调整层的兼容代码及备份方案。

本次仅离线DDL与隔离SQLite/VM验证；真实MySQL锁等待、并发成本/FIFO、旧库结构及浏览器/OA/平台凭证待环境验收。测试命令见[约定](docs/knowledge/conventions.md)。

2026-10-19后续回归：在本机3309的独立副本`fifo_browser_20261019`及8011临时服务中定位并修复财务保存500。公共audit现显式异步加载MySQL默认时间字段，包括更新时的updated_at；无需DDL，更新相关Python文件后重启获准目标服务。原8010服务及inventory_fifo_test结构未修改；生产未迁移、启用或部署。专用MySQL脚本运行限制、事务回滚和命令见[财务增强回归](docs/knowledge/conventions.md#财务增强回归)，不得用它连接业务库。

## 销售单件成本、公式说明与整单解释（2026-10-30）

本次无DDL/数据回填，保留原FIFO和持久化成本。加载routers/sales.py、schemas.py、cost_layers/sales_costs/sales_export/sales_fields.py、main新增的sales-ledger.js与sales-fields.json静态入口、两份首页及局部JSON资源。只更新HTML会缺少字段或接口；旧模块/资源不可用时页面提示更新并重启。当前本地8010仍由用户手动重启，然后Ctrl+F5刷新；未在本任务执行服务重启或生产发布，启动的既有副作用沿用本文说明。

单件按未舍入金额/实际库存出库件数，分位和原利润计算不改。解释接口及导出订单汇总跨当前筛选取同店完整订单，未知店铺或金额保持待核对；整单明细1000/导出关联20000上限不截断。部署需包含static/sales-fields.zh-CN.json，页面与Excel共用同源字段说明。隔离回归入口为test_sales_cost_explanations/test_sales_costs/test_sales_export、sales_cost_page_checks.cjs及inventory_workspace_browser_checks.cjs；实际目标库性能和历史资料完整性仍需按环境核验，隔离通过不等于生产验收。

复查修复：整单解释及订单汇总名称按分组店铺ID读取，覆盖历史绑定与商品映射缺失/冲突；两份首页独立处理待确认区域失败，保留已加载台账和统计。无新增结构或数据修复步骤，仍按上述方式手动重启后端并刷新静态页面。

产品名识别与结算补录更新（2026-10-30）：订单详情不再要求平台SKU映射，按产品名拆解倍数/组合后FIFO扣库；台账保留来源SKU ID、产品名、交易类型和来源数量（24列），导出29列。手工录入改用不扣库的人民币结算补录，物流/平台/物料赔付按结算金额计收入。复用现有表与source_key唯一键，无DDL、无历史回填；同步更新routers/sales.py、schemas.py、financial_facts.py、sales_export.py、静态模块/JSON及两份页面后，由用户手动重启8010并Ctrl+F5刷新。旧报表版本和原始数据保留，动态查询按新赔付口径计算。

后续审查修复：非赔付退款按产品名保留可靠商品/组件归属，不创建出库或恢复库存；手工补录仍不关联商品。销售工作台刷新增加可选会话校验，旧响应/401不影响重登后的页面，当前刷新失败保留已保存结果并提示。仅更新销售路由、前端模块和两份页面；无DDL或历史回填，服务仍由用户手动重启。规则及隔离回归入口见[销售流程](docs/modules/sales/workflow.md)。

产品名输入联想：库存与销售共用新增static/product-search.js，main.py以/product-search.js公开该静态脚本，两份首页在sales-ledger.js和inventory-workspace.js之前加载。更新时需同时包含这些脚本、main.py与两份页面；由用户按原约定手动重启8010并Ctrl+F5刷新。此功能只查已有GET /products候选、选择后填写产品名，不改平台SKU、补录库存规则或数据库结构。

精确SKU联想修复需同步routers/products.py与static/product-search.js：组件传prioritize_exact_sku=true，服务端在分页前置顶精确项；旧服务会忽略新参数，不能只刷新静态文件作为修复生效的依据。默认列表和库存总览查询顺序保持兼容，无DDL/数据回填，仍由用户手动重启8010后刷新。

## 手动报表汇率

店铺损益页可按店铺/月/原币保存手动汇率并重算，或恢复自动；销售读取及导出与报表同步采用当前核算汇率，销售逐日原始凭据、库存成本和旧版本保持。规则见[报表流程](docs/modules/reports/workflow.md#手动报表汇率)，接口与存储见对应模块文档。复用store_profit_loss_reports.metadata，无新增DDL或配置；部署时需同时更新后端、两份页面及static/report-exchange-rates.js，不能只替换HTML。启动仍有既有迁移/修复副作用，须按原授权流程执行。

本地验证入口为tests.test_report_fx_overrides与node tests/report_fx_page_checks.cjs，外部汇率/OA隔离，使用SQLite和Chromium，不连接业务库。真实MySQL行锁并发、运行服务加载和业务验收需单独验证，不能以离线测试代替。
