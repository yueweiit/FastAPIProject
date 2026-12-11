# FastAPIProject 开发约定

本文件是项目级规则，补充全局开发规范。默认使用简体中文；文档与代码不一致时，以核实后的当前实现为准，不覆盖用户已有修改。

## 项目与上下文入口

- 系统是跨境电商 FIFO 库存及财务核算单体：FastAPI/Uvicorn、SQLAlchemy 2 异步 ORM、MySQL、Pydantic 2；前端为原生 HTML/CSS/JavaScript，没有独立前端构建项目。
- `main.py` 注册十组路由（本地认证与 EIMS 各一组，库存工作台含盘点对照记录，批次写入独立，操作日志只读查询）；业务位于 `routers/`，算法/外部服务位于 `services/`，表/契约为 `models.py`、`schemas.py`。ORM含36张表（8张财务增强表及1张扩展业务审计表默认关闭，实际库需核验）。外部依赖包括 EIMS 认证、OA 运营费用和 Frankfurter 汇率。OA 取数支持 HTTP 和只读 PostgreSQL。
- 先读 [知识库索引](docs/knowledge/README.md)，再按任务读取对应模块的 `overview.md`、`workflow.md`、`code-map.md`，按需补读 `database.md`、`api.md`，不要每次加载全部模块。
- 字段/状态变更查[数据字典导航](docs/knowledge/data-dictionary.md)，API 变更查[接口总览](docs/knowledge/api-overview.md)，外部调用查[集成关系](docs/knowledge/integrations.md)；公共能力影响范围见[架构](docs/knowledge/architecture.md)。
- 当前为中文原生页面，尚无统一翻译资源或语言切换；新增可见文本先读[国际化规范](docs/knowledge/internationalization.md)，区分展示标签与状态编码、导入表头、OA 取数名称。按实际任务渐进建设，不默认引入依赖或迁移业务名称字段。

| 任务 | 模块入口 |
| --- | --- |
| 登录、账号、角色、店铺绑定 | [认证](docs/modules/auth/overview.md) |
| 商品、Excel 批量新增、图片、图册、安全库存、类型规则 | [商品](docs/modules/products/overview.md) |
| 入库、批次、库存总览/每日进出、成本、批次导出 | [库存](docs/modules/inventory/overview.md) |
| 销售、文件导入、FIFO、结算、汇率、撤销 | [销售](docs/modules/sales/overview.md) |
| 店铺、产品线、店铺/平台 SKU 映射 | [财务主数据](docs/modules/finance-masters/overview.md) |
| 存货、损益、产品线、快照、OA、财务 Excel | [报表](docs/modules/reports/overview.md) |
| 实际成本补差、费用台账、平台分类/回款、不可变月度版本 | [财务增强](docs/modules/financial-control/overview.md) |
| 统一日志查询、商品/账号/主数据/销售处理/损益变更留痕 | [操作日志](docs/modules/operation-logs/overview.md) |

运行、配置、数据库或部署任务还应阅读 [PROJECT_ARCHITECTURE.md](PROJECT_ARCHITECTURE.md)、[PROJECT_RUNBOOK.md](PROJECT_RUNBOOK.md)，部署另读 [DEPLOYMENT_HANDOFF.md](DEPLOYMENT_HANDOFF.md)。财务主数据、销售结算、成本和报表任务另读 [FINANCIAL_REPORTING_TARGET.md](FINANCIAL_REPORTING_TARGET.md)，区分目标与已实现功能、历史环境与当前状态。

## 修改与项目约束

1. 修改前检查 Git 状态；核对实际页面、路由、服务、模型、校验、权限、事务和上下游，只分析实际存在的层次。知识库提供定位，不替代源码核验。
2. 优先最小修改，不擅自增加依赖、重构架构或改变接口。商品/批次/销售列表不传 page 是数组、传 page 是分页对象，保持兼容。
3. 金额用 Decimal 与 DECIMAL；FIFO、导入、撤销、批次修改必须维持行锁和相同锁序，库存、销售、成本明细在同一事务内保持一致。销售只用到货自然日不晚于销售日的批次；新订单仅首条明细占用order_claim唯一值，组合后续明细为NULL，不得移除数据库兜底。勿随意改写历史成本或直接修正剩余库存。

   已售批次可按授权更正数量/金额：保留已售数、冻结cost_basis、原FIFO单价不改写，追加财务差额追溯原销售月；旧月度版本保留。编辑版本需含调整明细，旧补差冲销用原分配quantity，不能用当前批次数量。启用与结构前提见运行说明。
4. 权限由服务端保证。viewer 当前可写商品与平台 SKU 映射；敏感销售/损益按店铺限制，但共享库存和独立存货接口有例外，修改前读权限文档。批次没有固化店铺字段，FIFO 当前按商品共享扣库。
5. 商品类型为stable/new/no_impairment三类，旧safe_stock兼容stable；只有稳健商品扣除独立安全库存。规则按生效历史回放、旧月度版本不覆盖。批次归属在库存页手工维护，多店先算全局准备后均分，不限制销售；新入库可待分配，显式空日规则防止自动沿用创建人绑定。活动批次待分配期间有非零或未知金额的增提/转销则店铺分摊待核对；已知零金额不污染损益。作废批次从动态跌价和盘点账面回放中排除，关联实际出库按发生期间核对。历史无日规则读取保留旧绑定兼容；归属更正支持入库日起或修改日起生效。详见库存/报表流程，不擅自改币种、成本分类、差额方向及分摊口径。
6. 实际首页为 `templates/index.html`；根目录 `index.html` 是副本且当前存在差异。页面修改先核对差异和用户改动，按任务范围决定同步，不能用副本替代运行模板。
7. 启动会建表、兼容迁移、修复历史数据、初始化用户和生成快照，不可当只读检查。07存货查询/导出按截止日剩余数量计算准备余额，账面为现存成本减准备；上月从流水重算，不补建快照。采用持有期间回放，入库当天0天、销售当天先计提再转销；本月总计提含已售部分售前增提。店铺损益及09、10实时导出按本期总计提扣减。07使用销售转销勾稽准备余额，产品线仍按原规则抵减转销，旧月度版本按原快照导出。相关核算来源未知时传播null及warnings，不能填0；修改前读报表模块，其他入口仍需核实副作用。
8. 不输出或保存密码、Token、JWT 密钥、私钥、完整连接串；保护 `.env`、`uploads/` 和实际数据库。代码存在默认安全配置，不能视为生产可用配置。
9. 未经明确授权，不提交/推送/发布，不操作生产部署/迁移，不删除业务数据、上传文件或 Docker 卷，不执行危险 Git 清理。重要不可逆操作须先说明影响、确认授权和备份/回滚条件。
10. 认证为 local/hybrid/eims，浏览器使用可撤销 Cookie 和 CSRF；EIMS app_user_id 只绑定本地 users.id，角色/店铺仍从本地读取。密码/启停与会话创建统一 User → AuthSession 锁序；刷新临时失败保留已收到的新 Token 为待复核状态，不能跳过验签/绑定。认证锁须在进入库存业务前释放，不记录认证查询。改密/停用撤销 Cookie，传统 Bearer 吊销限制见[认证模块](docs/modules/auth/overview.md)，配置/发布见[接入说明](docs/modules/auth/eims-sso-setup.md)。

## 验证与知识库维护

- 扩展审计默认FIFO_OPERATION_AUDIT_ENABLED=0；启用前按授权准备business_operation_logs。路由白名单与原业务同事务写入，不能吞掉审计失败后继续提交；保留原权限/锁序。无业务外键，删除对象后保留身份及前后值，不保存密码/哈希/Token。捕获关闭管理员仍可读已存在历史；统一日志和兼容批次日志查询仅RequireAdmin，运营/查看者的业务操作仍照常留痕。见[日志模块](docs/modules/operation-logs/code-map.md)。

- 财务增强默认FIFO_FINANCIAL_CONTROLS_ENABLED=0；已售晚到成本追溯原销售月，原批次/FIFO成本不改写，旧月度版本不覆盖。新增结构/启动与关闭开关的影响见[运行步骤](PROJECT_RUNBOOK.md#财务增强结构与启用)；不得用启动服务代替预检。费用manual/ledger互斥，保存损益不得覆盖ledger科目的人工备选值。

- 使用现有 unittest/IsolatedAsyncioTestCase，优先受影响测试；测试映射见 [conventions.md](docs/knowledge/conventions.md)。常用命令为 `.\.venv\Scripts\python.exe -m unittest discover -s tests -v`，运行前确认已有环境，不在纯分析/文档任务中安装依赖或启动服务。
- `tests/mysql_fifo_concurrency.py` 会建表、迁移并写本地测试库，只在对应运行任务已授权且目标核实后执行；模拟锁测试不等于真实 MySQL/InnoDB 集成验证。
- `tests/mysql_sales_integrity.py` 默认只读检查订单结构；`--apply-local-order-schema` 会补sales.order_claim及唯一索引、写入并清理自建记录。只允许核实的 `127.0.0.1:3309 / inventory_fifo_test / fifo_local_app`，必须有本地结构变更及运行授权；不可用于生产，不回填历史订单。
- SSO 优先 `test_eims_sso` 与 `node tests/auth_page_checks.cjs`。`tests/mysql_auth_sessions.py --apply-local-auth-schema` 会补认证结构及写临时记录，只允许核实的 `127.0.0.1:3309 / inventory_fifo_test / fifo_local_app`，有相应本地运行授权后执行；不得用于生产。
- 纯文档任务验证链接、源码路径/符号、表/接口覆盖和变更范围，不调用有写入副作用的入口。不能执行的检查如实说明。
- 业务、API、表、权限、核心算法或部署方式实质变化后，按需更新相关现有模块文档、全局索引及根目录维护文档；不因格式/注释小改动批量建文档。
- 字段字典维护于各模块 `database.md`，接口清单维护于 `api.md`，全局文档通过链接引用。重要决策按需放 `docs/development/`，大型方案按需放 `docs/plans/`；不重复维护或保存敏感信息。
- 交付报告修改文件、核心逻辑、影响、实际验证结果和待验证事项；不把旧记录或未运行测试描述为当前已验证事实。
