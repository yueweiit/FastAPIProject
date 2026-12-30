/* 局部交互共用能力；业务日期不转换时区，确认操作使用页面内弹窗。 */
(() => {
    'use strict';
    const messages = {'zh-CN': {
        helpTip: '查看说明',
        operationLogsTitle: '操作日志', operationLogsUnavailable:'操作日志模块尚未加载，请重启后端并刷新页面。',
        confirm: '确认', cancel: '取消', reason: '更正原因', requiredReason: '请填写更正原因。',
        longReason: '更正原因不能超过1000字。', rollbackTitle: '撤销导入',
        rollbackMessage: '确认撤销这次导入？销售记录将删除，已扣库存会恢复。',
        importStore: '导入店铺', chooseImportStore: '请选择导入店铺', importOrders: '导入订单详情',
        importSelectHelp: '请选择这次文件所属店铺', importBoundHelp: '文件将归入账号绑定的店铺',
        importNoBoundStore: '请联系管理员绑定有效店铺后导入', importStoresLoading: '正在加载导入店铺…',
        importFailed: '导入失败',
        importBusy: '正在导入…',
        importDateHelp: '导入时先预览扣库。优先识别SKU/本地SKU编码及组合倍数，例如CW000007*2；填写编码但无法匹配时提示核对，不改用产品名。没有本地编码时可按产品名及组合表达式唯一匹配，无需预先配置平台SKU映射；已有店铺映射保留兼容，文件明确本地编码优先。重名、规格冲突或库存不足仍待确认。核算月份按订单创建日期确定，商品销售、赠品、运费调整和退款冲账使用同一口径；缺少订单创建日期时才用结算日期，独立结算两者均缺少时用导入时间并提示核对。代发按交易类型为“订单”的原始订单号在店铺内去重，赠品也参与。下方月份只控制查询。',
        importUploading: '正在上传文件', importParsing: '正在读取文件', importValidating: '正在校验数据',
        importExchangeRates: '正在获取汇率', importInventory: '正在核对库存',
        importWriting: '正在计算成本并写入数据', importCommitting: '正在确认保存结果',
        importWorking: '正在处理，请稍候…', importRowProgress: '本阶段 {done} / {total} 行（{percent}%）',
        importFileStore: '{file} · {store}', importComplete: '导入完成', importCompleteReview: '导入完成，部分记录待核对',
        importCompactSummary: '结算行{settlements}条，销售扣库存{sales}条，重复跳过{duplicates}条{pending}{warnings}',
        importShowDetails: '查看详情', importHideDetails: '收起详情', importDismiss: '关闭提示',
        importSuccess: '导入完成：结算行{settlements}条，销售扣库存{sales}条，重复跳过{duplicates}条{pending}{warnings}。按文件日期自动归月，请切换查询月份查看。',
        importPending: '；待确认{count}条', importWarnings: '；提示{count}条',
        importFailedRows: '导入失败，{count}条数据需修正，请查看详情。',
        importWarningsTitle: '提示详情', importPendingTitle: '导入时待确认原因', importErrorsTitle: '错误详情',
        importIssue: '第 {row} 行：{message}', importIssueIdentifier: '（{identifier}）',
        importResultView: '查看导入结果', importResultTitle: '导入结果', importResultClose: '关闭',
        salesHistoryTitle: '导入历史', salesHistoryStatus: '状态', salesHistorySuccess: '成功',
        salesHistoryAll: '全部', salesHistoryRolledBack: '已撤销', salesHistoryRefresh: '刷新',
        salesHistoryEmpty: '暂无符合当前状态的导入记录', salesHistoryLoading: '正在加载导入记录…',
        importResultLoading: '正在读取导入结果…', importResultFailed: '导入结果读取失败，请关闭后重试。',
        importResultUnavailable: '导入结果模块未加载，请更新并重启后端后刷新页面。',
        importResultNotFound: '导入记录不存在或无权访问，请刷新导入历史。',
        importResultMeta: '导入时间：{time}　导入人：{user}',
        importResultSnapshot: '导入当时的结果', importResultExisting: '现有统计',
        importResultCurrent: '当前待确认：{pending}条。下方保留导入当时的结果，后续处理不会改写原提示。',
        importResultLegacy: '该记录未保存导入时的完整结果，以下仅显示现有统计，无法还原当时的提示详情。',
        importResultRolledBack: '这次导入已撤销，以下保留导入当时的结果供核对。',
        importResultNoIssues: '本次导入没有提示或待确认问题。',
        importProgressUnavailable: '导入进度模块未加载，请更新并重启后端后刷新页面。',
        importConnectionLost: '进度连接中断，导入可能仍在继续。请刷新导入历史核对结果，避免重复提交。',
        galleryTitle: '产品图册', galleryKeyword: '商品名称 / SKU',
        galleryPlaceholder: '输入商品名称或 SKU', gallerySearch: '查询', galleryRefresh: '刷新', galleryClear: '清空',
        gallerySearchHint: '输入名称或 SKU 查找商品；可点选候选按其 SKU 查询，完整 SKU 匹配优先显示。',
        galleryLoading: '正在加载产品…', galleryEmpty: '暂无产品',
        galleryNoMatches: '没有匹配的产品，请修改名称、SKU 或清空搜索。',
        galleryLoadFailed: '图册加载失败，请重试：', galleryDownload: '下载图片',
        galleryStock: '库存{count}件',
        salesExport: '导出销售对账表', salesExportLoading: '正在生成原始结算对账及关联拆分明细，请稍候…',
        salesStoreFilter: '店铺', salesAllStores: '全部店铺', salesStoreFilterFailed: '店铺列表加载失败，请重试。',
        salesImportExport: '导出本次对账',
        salesImportExportNotFound: '导入记录不存在或无权访问，请刷新导入历史。',
        salesImportExportRolledBack: '该次导入已撤销，无法导出对账表，请刷新导入历史。',
        salesSearch: '商品名称 / SKU / 订单号', salesSearchPlaceholder: '输入名称、SKU 或订单号',
        salesExportReady: '对账表已导出：第一张为原始结算行，第二张为拆分明细，可通过关联编号追查。',
        salesExportFailed: '销售记录导出失败，请稍后重试。',
        salesExportEmpty: '没有符合条件的销售记录可导出。',
        salesExportTooLarge: '单次最多导出{limit}条记录，请缩小月份或商品范围。',
        salesExportUnavailable: '当前服务尚未加载销售导出接口，请更新并重启后端后刷新页面。',
        salesExportInvalidFile: '服务器未返回有效的Excel文件，请稍后重试。',
        salesExportStoreMismatch: '服务器返回的文件店铺范围无法确认，已停止下载。请刷新页面后重试。',
        salesExportPolicyMismatch: '无法确认导出文件采用销售当月跌价公式，已停止下载。请更新并重启后端后刷新页面，再重新导出；无需重新导入销售。',
        salesCostTotal: '订单总成本（元，本行）', salesCostPurchase: '采购成本（元）',
        salesCostHead: '头程成本（元）', salesCostLast: '尾程成本（元）', salesCostOther: '其他入库成本（元）',
        salesCostImpairment: '出库商品跌价（元，参考）', salesCostPending: '待核对',
        salesCostUnavailable: '销售明细模块尚未加载，请更新并重启后端后刷新页面。',
        salesPendingLoadFailed: '待确认记录加载失败，请重试。',
        salesManualEntry: '手工结算补录',
        financialExport: '导出财务附件', financialExportGenerating: '正在生成…',
        financialExportFilename: '财务附件报表_{date}.xlsx',
        financialExportDateRequired: '请选择报告截止日',
        financialExportReady: '财务附件已生成，已开始下载。',
        financialExportFailed: '财务附件导出失败，请稍后重试。',
        financialExportInvalidFile: '服务器未返回有效的财务附件，请稍后重试。',
        financialExportSessionExpired: '登录已过期，请重新登录后导出。',
        profitLossLedger: '使用明细',
        profitLossSummaryShow: '查看各店铺损益汇总', profitLossSummaryLoading: '正在加载各店铺汇总…',
        profitLossSummaryField: '项目', profitLossSummaryTotal: '合计', profitLossSummaryRatio: '占比',
        profitLossUnassigned: '待分配跌价',
        profitLossUnassignedNotice: '本月有 {count} 个批次跌价待分配。各店跌价金额按已归属部分列示，可计算的相关利润为暂算。',
        profitLossUnassignedDetails: '查看待分配批次明细',
        profitLossUnassignedBatchNo: '批次号', profitLossUnassignedSku: 'SKU',
        profitLossUnassignedAccrual: '待分配计提（元）', profitLossUnassignedWriteoff: '待分配转销（元）',
        profitLossAmountPending: '待核对',
        profitLossSummaryFailed: '各店铺损益汇总加载失败，请重试。',
        profitLossYtd: '本年累计', profitLossReserved: '暂未接入',
        profitLossPolicy: '金额为人民币；外币按各核算月月末或之前最近可用汇率换算，本年累计逐月累加。代发成本按实际履约订单去重，每单8 MXN；人工费用按人民币录入。人员薪资汇总本期工资（含归入本期的提成/绩效）、次月发起的个税和当月发起的社保公积金公司部分。薪资和平摊人事财务费留空取OA，填写本店本月合计后覆盖OA。平摊费用按费用所属月份填写，管理费用合计自动计算。',
        profitLossManualNetProfitPolicy: '营业外收入、营业外支出及所得税费用默认手工录入。净利润＝营业利润＋营业外收入－营业外支出－所得税费用。',
        profitLossLegacyNetProfitPolicy: '本版净利润按营业利润列示。',
        profitLossSalaryHelp: '工资按本月工资＋上月提成/绩效核对，已包含的提成计一次。个税归发起月的上月，社保公积金取发起当月的公司部分。手填本月三项合计会覆盖 OA，填 0 也生效。清空并保存可恢复 OA 取数。',
        profitLossSalaryBase: 'OA 工资（含提成/绩效）',
        profitLossSalaryTax: 'OA 个税',
        profitLossSalaryFund: 'OA 社保＋公积金（公司部分）',
        profitLossSalaryOaTotal: 'OA 三项合计',
        profitLossSalaryDefault: '本月报表取值（OA）',
        profitLossSalaryManual: '本月报表取值（人工覆盖）',
        profitLossSalaryLedger: '本月报表取值（费用台账）',
        profitLossSalaryYtd: '报表累计（按各月实际取值）',
        profitLossSharedAdminHelp: '填写本店在费用所属月份应承担的总额。留空使用OA当前值，填写后覆盖OA，不再叠加；填0也会覆盖，清空并保存恢复OA取数。',
        profitLossManualHelp: '人工填写',
        profitLossInvalidAmount: '请输入有效金额。需要清空时，请删除输入框中的内容。',
        profitLossOtherDirectCostHelp: '对账可查看销售明细「其他直接成本」列。涉及历史跨店结算关联时，请核对原始结算的店铺归属及金额。',
        profitLossYtdHelp: '当年1月至核算月各月金额累计；不使用本月值或本月汇率代替全年。',
        productProfitProduct: '商品编码 / 名称', productProfitQuantity: '本月出库数量',
        productProfitHelp: '名称保留；按本地商品编码逐行汇总，组合销售沿用已保存的组件分摊。无商品关联的调整单独列示；不完整金额显示待核对。',
        productProfitLoading: '正在加载…', productProfitEmpty: '当前核算期间无商品数据',
        productProfitUnavailable: '商品汇总接口尚未更新，请重启后端并刷新页面。',
        profitLossRatePending: '月末汇率待核对',
        profitLossExchangeDetails: '查看汇率明细',
        reportFxTitle: '调整本店本月汇率',
        reportFxScope: '保存后用于本店本月销售台账、销售导出、损益、产品线和财务导出，跨月分别取率；未结束月份的手动汇率标记为暂估。',
        reportFxCurrency: '换算币种', reportFxRate: '手动汇率（1 原币兑人民币）',
        reportFxNote: '调整说明（选填）', reportFxEffective: '当前采用：',
        reportFxReference: '自动参考：', reportFxRefreshReference: '查看自动参考',
        reportFxReferenceLoading: '正在获取参考汇率，不影响手动保存…',
        reportFxReferenceMissing: '暂无参考值，可单独获取；不影响已保存的手动汇率。',
        reportFxAuto: '自动', reportFxManual: '手动', reportFxProvisional: '暂估', reportFxManualProvisional: '手动（暂估）',
        reportFxInvalid: '请输入大于0且最多8位小数的汇率。',
        reportFxSave: '保存并重算', reportFxRestore: '恢复自动',
        reportFxSaving: '正在保存汇率…', reportFxSaved: '汇率已保存，正在重算报表；其他未保存输入已保留。',
        reportFxSaveFailed: '汇率保存失败，请重试。',
        reportFxRefreshFailed: '汇率已保存，但报表重算失败，当前金额待刷新；未保存的费用输入仍保留。',
        profitLossLastSaved: '上次保存 {time}',
        profitLossPeriodCurrent: '本月', profitLossPeriodPrevious: '上月', profitLossPeriodYtd: '本年累计',
        profitLossPeriodSeparator: '、',
        profitLossAccrualPolicy: '本表按内部管理口径扣减本期存货跌价计提。销售转销明细可在「07-存货跌价准备明细表」核对。',
        profitLossNetImpairmentPolicy: '本表采用内部管理口径。存货跌价净影响＝本期计提－本期销售转销。销售转销仍参与计算，明细可在「07-存货跌价准备明细表」核对。营业成本按各成本科目合计，净影响可为负数。',
        profitLossLegacyImpairmentPolicy: '本页采用旧列报口径。销售转销抵减营业成本，存货跌价列示本期计提。销售转销明细可在「07-存货跌价准备明细表」核对。',
        profitLossBackendUpdate: '当前后端报表口径未识别，请更新并重启后端后再核对或保存。本页暂展示返回结果，不能作为新口径金额。',
        salesRatePolicy: 'MXN 列仅汇总比索原币。人民币金额与财务报表共用各店各月汇率（手动优先，否则月末）。销售毛利不含代发费及跌价转销等报表调整。',
        salesRateBackendUpdate: '当前接口未确认使用店铺月度报表汇率，相关换算金额暂不展示。请更新并重启后端服务后刷新页面；已导入的记录仍会保留，无需重新导入Excel。',
        salesRateUnavailable: '后端待更新',
        salesRateProvisional: '条记录使用本月暂估汇率',
        salesMonthlyRevenueMxn: '净商品收入（MXN）',
        salesOtherDirectCost: '其他直接成本',
        salesCostHelp: '原币核对列展示来源整行金额、币种和报表核算汇率，便于对照Excel；组合各组件重复展示来源金额，不合计。人民币交易金额按已保存组件份额及各店各月报表汇率换算，手动优先，否则取月末汇率；当前月手动值标记暂估。销售毛利不含损益表中的代发费和跌价转销等调整。导入后按实际FIFO出库批次自动拆分采购、头程、尾程和其他入库成本，四项合计为本行订单总成本；组合商品同一订单号各行相加为整单成本。展示按分舍入，尾差按科目金额由大到小分配。出库商品跌价单列，不加到订单成本或重复扣减毛利；店铺损益仍按批次归属分摊，本列不代表销售店铺承担额。横向滚动可查看全部成本列。',
        batchEdit: '编辑',
        batchSearchLabel: '商品名称 / SKU / 批次号', batchSearchPlaceholder: '输入商品名称、SKU 或批次号',
        batchSearchSubmit: '搜索', batchSearchClear: '清空',
        batchSearchHint: '输入名称或SKU查看商品候选；点击或上下键后回车可精确查询该商品批次。不选候选时，按名称、SKU或批次号搜索。',
        batchImpairmentStores: '跌价归属店铺（必选）', batchImpairmentDefault: '待分配',
        batchImpairmentLegacy: '未手工分配（兼容历史归属）', batchImpairmentEdit: '修改归属',
        batchImpairmentLegacyAssigned: '沿用原归属', batchImpairmentUnlinked: '未关联店铺',
        batchImpairmentEqualSplit: '均分',
        batchImpairmentUnavailable: '归属管理组件尚未加载，请刷新页面后重试。',
        batchImpairmentHelp: '至少选择一家店铺，可多选；按剩余库存的跌价金额均分，不限制销售。编辑时可选择归属生效范围，旧月度版本保留。',
        batchImpairmentEmpty: '尚未选择，请至少选择一家店铺。',
        batchImpairmentRequired: '请至少选择一家跌价归属店铺后再保存。',
        batchImpairmentMode: '归属生效范围',
        batchImpairmentFromArrival: '从入库日开始（历史更正）',
        batchImpairmentFromChange: '从修改日开始（北京时间）',
        batchImpairmentArrivalHelp: '重算该批次全部历史期间的归属，替换已有归属历史；已保存的月度版本保留。',
        batchImpairmentChangeHelp: '修改前费用保留原归属；修改日开始前的剩余准备转入新店铺，单列转入、转出，不重复计入费用。当天再次修改合并为当日最终归属。',
        batchImpairmentOldServer: '当前服务尚不支持按修改日生效，仅可从入库日更正。',
        batchImpairmentHistory: '已有生效记录：',
        provisionTransferIn: '本月准备转入(元)', provisionTransferOut: '本月准备转出(元)',
        provisionEquation: '期初准备 + 本月计提总额 − 本月销售转销 + 准备转入 − 准备转出 − 盘点调整净转出准备 = 期末准备。账面价值 = 现存库存成本金额 − 期末累计跌价准备。盘点调整的准备金额见批次比较说明。入库当天0天，销售当天先计提再转销。',
        batchImpairmentLoading: '正在加载归属店铺…', batchImpairmentFailed: '归属店铺加载失败，请刷新批次列表后重试。',
        batchImpairmentInactive: '（已停用）',
        batchImpairmentInvalid: '请选择存在且启用的跌价归属店铺。',
        storeHasImpairmentBatches: '店铺被当前或历史跌价归属引用，不能删除；可停用店铺。',
        batchImpairmentSelected: '已选{count}家店铺，跌价金额均分',
        batchDeleteRetired: '旧版直接删除已停用，请刷新页面后使用“删除”入口并填写作废原因。',
        batchForceDelete: '删除', batchVoidConfirm: '作废批次', batchVoidReason: '作废原因',
        batchVoided: '已作废', batchVoidedOnly: '查看已作废批次',
        batchOriginalRemaining: '原剩余',
        batchVoidWarning: '该批次已有 {sold} 件出库。作废后剩余库存不再参与销售及当前核算；原销售、成本明细和旧月度版本保留，受影响成本与利润待核对。请填写原因。',
        batchVoidSaved: '批次已作废。关联销售保留，成本与利润待核对。',
        batchVoidRefreshFailed: '批次已作废，但列表刷新失败，请点击刷新。',
        batchVoidProfitPending: '批次已作废，利润待核对',
        batchVoidMonthlyPending: '条销售引用已作废批次，利润待核对',
        batchExportSelectedLoading: '正在生成所选 {count} 条批次的文件，请稍候…',
        batchExportFilteredLoading: '正在生成当前筛选结果的文件，请稍候…',
        batchExportBusy: '已有批次导出正在进行，请等待当前文件生成。',
        batchExportReady: '文件已生成，请检查浏览器下载列表。',
        batchExportServerError: '批次导出失败（服务器返回 {status}），请联系管理员查看服务器日志。',
        batchEditHelp: '管理员和运营可编辑历史批次，已出库批次也可更正；每次保存记录修改日志。已出库批次修改数量或成本需启用成本追溯功能，已出库数量会保留。',
        batchEditRole: '当前账号没有批次编辑权限。',
        batchEditRestatement: '入库数量不能小于已出库数量。数量或成本更正会追加成本差额并追溯原销售月，旧月度版本保留，核对后另存新版；修改单号不会重算库存。',
        batchEditInvalidField: '请检查“{field}”：{reason}',
        batchEditInvalidValue: '填写内容不符合要求。',
        batchEditSaving: '正在保存批次…',
        batchQuantityInconsistent: '批次余量与销售明细不一致，请先核对库存流水。',
        batchQuantityBelowSold: '入库数量不能小于已出库数量（{quantity}）。',
        batchCostControlsRequired: '已出库批次修改数量或成本需要先准备财务结构并启用成本追溯功能；单号等资料仍可修改。',
        batchRestatementModeRequired: '当前页面或调用方未声明成本追溯编辑模式，请更新后重新打开编辑，避免覆盖已确认成本。',
        batchCostOutOfRange: '更正后的金额或成本差额超出字段范围，请核对入库数量和金额。',
        batchEditSaved: '批次已更新。', batchEditRefreshFailed: '批次已更新，但列表刷新失败，请点击刷新。',
        batchEditVersionRequired: '缺少批次编辑版本，请刷新页面后重新打开编辑。',
        batchEditConflict: '批次已被其他操作修改，本次未保存。请先保留填写内容，关闭编辑并刷新列表，核对最新数据后重新编辑。',
        batchLogs: '日志', batchLogTitle: '批次修改日志', batchLogClose: '关闭',
        batchLogLoading: '正在加载日志…', batchLogEmpty: '暂无修改日志',
        batchLogNoChanges: '本次保存未更改字段', batchLogNull: '未填写',
        batchLogField: '字段', batchLogBefore: '修改前', batchLogAfter: '修改后',
        batchLogPrevious: '上一页', batchLogNext: '下一页',
        batchLogFailed: '日志加载失败，请重新打开日志重试。',
        batchLogFields: {quantity: '入库数量', remaining_quantity: '剩余数量', purchase_price: '采购单价',
            total_amount: '采购总金额', unit_cost: '单件成本', dingtalk_order_no: '采购钉钉单号',
            shipping_cost: '头程运费', shipping_cost_no: '头程运费单号', last_mile_cost: '尾程派送费',
            last_mile_cost_no: '尾程派送费单号', other_cost: '其他成本', other_cost_no: '其他成本单号',
            shipping_date: '头程发货时间', arrived_at: '入库时间',
            voided_at: '作废时间（UTC）', voided_by: '作废人ID', void_reason: '作废原因',
            impairment_store_ids: '跌价归属店铺ID', impairment_store_names: '跌价归属店铺',
            impairment_store_history: '归属生效历史'},
    }};
    const text = key => (messages[document.documentElement.lang] || messages['zh-CN'])[key];
    // 只替换模板中的占位符；业务文本中的 $ 和花括号按原文保留，不再次解析。
    const formatText = (key, values = {}) => text(key).replace(/\{([^{}]+)\}/g,
        (placeholder, name) => Object.prototype.hasOwnProperty.call(values, name) ? String(values[name]) : placeholder);
    const translateProvisionLabels = () => document.querySelectorAll?.('[data-provision-text]')?.forEach(node => {
        node.textContent = text(node.dataset.provisionText);
    });
    translateProvisionLabels();
    document.querySelectorAll?.('[data-sales-export-text]')?.forEach(node => {
        node.textContent = text(node.dataset.salesExportText);
    });
    document.querySelectorAll?.('[data-sales-search-placeholder]')?.forEach(node => {
        node.placeholder = text(node.dataset.salesSearchPlaceholder);
    });
    document.querySelectorAll?.('[data-sales-cost-text]')?.forEach(node => {
        node.textContent = text(node.dataset.salesCostText);
    });
    document.querySelectorAll?.('[data-profit-loss-text]')?.forEach(node => {
        node.textContent = text(node.dataset.profitLossText);
    });
    document.querySelectorAll?.('[data-operation-nav]')?.forEach(node => {node.textContent=text('operationLogsTitle');});

    // MySQL DateTime/API 是无时区的业务时间；不能经过 Date/UTC 转换。
    const batchDateTimeInput = value => String(value || '').slice(0, 16);
    const batchDateTimeValue = (value, original) => {
        if (!value) return undefined;
        // datetime-local 以分钟编辑，未改日期时保留原秒数/小数秒。
        return original && value === batchDateTimeInput(original) ? original : value;
    };

    let dialog;
    let active = null;
    function finish(value) {
        if (!active) return;
        const pending = active;
        active = null;
        if (dialog.open) dialog.close();
        if (pending.focus?.isConnected) pending.focus.focus();
        pending.resolve(value);
    }
    function initialize() {
        if (dialog) return;
        dialog = document.createElement('dialog');
        dialog.id = 'page-action-dialog';
        dialog.className = 'product-import-dialog page-action-dialog';
        dialog.setAttribute('aria-labelledby', 'page-action-title');
        dialog.setAttribute('aria-describedby', 'page-action-message');
        dialog.innerHTML = `<form novalidate>
            <h3 id="page-action-title"></h3><p id="page-action-message"></p>
            <label id="page-action-reason-label" for="page-action-reason"><span></span>
                <textarea id="page-action-reason" rows="3" maxlength="1000"></textarea>
            </label><p id="page-action-error" role="alert" hidden></p>
            <div class="page-action-buttons"><button type="button" class="btn btn-secondary" data-cancel></button>
                <button type="submit" class="btn btn-danger" data-confirm></button></div>
        </form>`;
        document.body.appendChild(dialog);
        dialog.querySelector('[data-cancel]').onclick = () => finish(null);
        dialog.querySelector('form').onsubmit = event => {
            event.preventDefault();
            if (!active) return;
            const reason = dialog.querySelector('textarea');
            const value = reason.value.trim();
            if (active.reason && (!value || value.length > 1000)) {
                const error = dialog.querySelector('[role="alert"]');
                error.textContent = text(value ? 'longReason' : 'requiredReason');
                error.hidden = false;
                reason.focus();
                return;
            }
            finish(active.reason ? value : true);
        };
        dialog.addEventListener('cancel', event => { event.preventDefault(); finish(null); });
        dialog.addEventListener('close', () => { if (!dialog.open) finish(null); });
    }
    function request({title, message = '', reason = false, confirmLabel, reasonLabel}) {
        // 连点或另一个操作不会替换正在确认的目标。
        if (active) return Promise.resolve(null);
        initialize();
        dialog.querySelector('h3').textContent = title;
        dialog.querySelector('#page-action-message').textContent = message;
        dialog.querySelector('label').hidden = !reason;
        dialog.querySelector('label span').textContent = reasonLabel || text('reason');
        const input = dialog.querySelector('textarea');
        input.value = '';
        input.required = reason;
        dialog.querySelector('[role="alert"]').hidden = true;
        const cancel = dialog.querySelector('[data-cancel]');
        cancel.textContent = text('cancel');
        dialog.querySelector('[data-confirm]').textContent = confirmLabel || text('confirm');
        return new Promise(resolve => {
            active = {resolve, reason, focus: document.activeElement};
            try {
                dialog.showModal();
                (reason ? input : cancel).focus();
            } catch (error) {
                active = null;
                throw error;
            }
        });
    }
    let logDialog, logTarget = null, logPage = 1, logTotal = 0, logSerial = 0, logFocus;
    const logNode = selector => logDialog.querySelector(selector);
    const logEscape = value => String(value).replaceAll('&', '&amp;').replaceAll('<', '&lt;')
        .replaceAll('>', '&gt;').replaceAll('"', '&quot;').replaceAll("'", '&#39;');
    const historyLabel = history => history.map(rule => `${rule.effective_date}：${rule.store_names?.join(' / ') || text('batchImpairmentDefault')}`).join('；');
    const logValue = (value, key) => logEscape(value == null ? text('batchLogNull')
        : key === 'impairment_store_history' && Array.isArray(value) ? historyLabel(value) : value);
    function closeBatchLogs() {
        logSerial++; logTarget = null;
        if (logDialog?.open) logDialog.close();
        if (logDialog) {
            logNode('[data-log-entries]').innerHTML = '';
            logNode('[data-log-status]').textContent = '';
            logNode('#batch-log-title').textContent = '';
            logNode('[data-log-page]').textContent = '';
        }
        if (logFocus?.isConnected) logFocus.focus();
    }
    function initializeBatchLogs() {
        if (logDialog) return;
        logDialog = document.createElement('dialog');
        logDialog.id = 'batch-log-dialog';
        logDialog.className = 'product-import-dialog batch-log-dialog';
        logDialog.setAttribute('aria-labelledby', 'batch-log-title');
        logDialog.innerHTML = `<div class="product-import-heading"><h3 id="batch-log-title"></h3>
            <button type="button" class="btn btn-secondary" data-log-close></button></div>
            <p data-log-status role="status"></p><div data-log-entries></div>
            <div class="page-action-buttons"><button type="button" class="btn btn-secondary" data-log-previous></button>
            <span data-log-page></span><button type="button" class="btn btn-secondary" data-log-next></button></div>`;
        document.body.appendChild(logDialog);
        logNode('[data-log-close]').onclick = closeBatchLogs;
        logNode('[data-log-previous]').onclick = () => loadBatchLogs(logPage - 1);
        logNode('[data-log-next]').onclick = () => loadBatchLogs(logPage + 1);
        logDialog.addEventListener('cancel', event => { event.preventDefault(); closeBatchLogs(); });
    }
    async function loadBatchLogs(page) {
        if(typeof isAdmin!=='function'||!isAdmin()){closeBatchLogs();return;}
        const serial = ++logSerial, target = logTarget;
        logNode('[data-log-status]').textContent = text('batchLogLoading');
        logNode('[data-log-entries]').innerHTML = '';
        logNode('[data-log-page]').textContent = '';
        logNode('[data-log-previous]').disabled = true;
        logNode('[data-log-next]').disabled = true;
        try {
            const result = await api('GET', `/batches/${target}/logs?page=${page}&page_size=20`, null,
                {cache:'no-store',isCurrent: () => isAdmin() && serial === logSerial && target === logTarget && logDialog.open});
            if (!isAdmin() || serial !== logSerial || target !== logTarget || !logDialog.open) return;
            logPage = result.page; logTotal = result.total;
            const fields = text('batchLogFields');
            logNode('[data-log-entries]').innerHTML = result.items.map(row => {
                const before = row.before_values, after = row.after_values;
                const changed = Object.keys({...before, ...after}).filter(key => JSON.stringify(before[key]) !== JSON.stringify(after[key]));
                const time = new Date(row.created_at).toLocaleString(document.documentElement.lang || 'zh-CN');
                return `<article class="batch-change-log-entry"><p><strong>${logEscape(row.actor_username)} (#${row.actor_id})</strong> · ${logEscape(time)}</p>
                    ${changed.length ? `<div class="table-scroll"><table><thead><tr><th>${text('batchLogField')}</th><th>${text('batchLogBefore')}</th><th>${text('batchLogAfter')}</th></tr></thead>
                    <tbody>${changed.map(key => `<tr><td>${logEscape(fields[key] || key)}</td><td>${logValue(before[key], key)}</td><td>${logValue(after[key], key)}</td></tr>`).join('')}</tbody></table></div>` : `<p>${text('batchLogNoChanges')}</p>`}</article>`;
            }).join('');
            logNode('[data-log-status]').textContent = result.items.length ? '' : text('batchLogEmpty');
            logNode('[data-log-page]').textContent = `${logPage} / ${Math.max(1, Math.ceil(logTotal / result.page_size))}`;
            logNode('[data-log-previous]').disabled = logPage <= 1;
            logNode('[data-log-next]').disabled = logPage * result.page_size >= logTotal;
        } catch (error) {
            if (!isAdmin() || serial !== logSerial || target !== logTarget || !logDialog.open) return;
            logNode('[data-log-status]').textContent = `${text('batchLogFailed')} ${error.message}`;
        }
    }
    async function batchLogs(id, batchNo) {
        if(typeof isAdmin!=='function'||!isAdmin()){closeBatchLogs();return;}
        initializeBatchLogs();
        if (!logDialog.open) logFocus = document.activeElement;
        logTarget = id;
        logNode('#batch-log-title').textContent = `${text('batchLogTitle')} · ${batchNo}`;
        for (const [selector, key] of [['close', 'batchLogClose'], ['previous', 'batchLogPrevious'], ['next', 'batchLogNext']]) {
            logNode(`[data-log-${selector}]`).textContent = text(key);
        }
        if (!logDialog.open) logDialog.showModal();
        logNode('[data-log-close]').focus();
        return loadBatchLogs(1);
    }
    let allocationStores = null, allocationSerial = 0;
    const allocationSelections = {b: [], eb: []};
    const allocationNames = {b: [], eb: []};
    let allocationMode = 'from_arrival', allocationHistory = [], allocationHistorySupported = false;
    function allocationModeHelp() {
        return text(!allocationHistorySupported ? 'batchImpairmentOldServer' : allocationMode === 'from_change_date'
            ? 'batchImpairmentChangeHelp' : 'batchImpairmentArrivalHelp');
    }
    function renderAllocationStores(prefix, selected = allocationSelections[prefix], names = allocationNames[prefix]) {
        const root = document.getElementById(`${prefix}-impairment-stores`);
        if (!root) return;
        allocationSelections[prefix] = [...selected];
        allocationNames[prefix] = [...names];
        const ids = new Set(selected.map(Number));
        const options = [...(allocationStores || [])];
        selected.forEach((id, index) => {
            if (!options.some(store => store.id === id)) options.push({id, name: names[index] || String(id), is_active: false});
        });
        root.innerHTML = `<fieldset style="border:1px solid var(--line);border-radius:8px;padding:12px">
            <legend>${escapeHtml(text('batchImpairmentStores'))}</legend>
            <p class="cost-detail" data-help-tip data-help-anchor="legend">${escapeHtml(text('batchImpairmentHelp'))}</p>
            <div style="display:flex;flex-wrap:wrap;gap:12px;max-height:140px;overflow:auto">${options.map(store =>
                `<label style="display:flex;gap:6px;align-items:center;max-width:100%;overflow-wrap:anywhere"><input type="checkbox" value="${Number(store.id)}" ${ids.has(store.id) ? 'checked' : ''}
                    ${allocationStores === null || !store.is_active && !ids.has(store.id) ? 'disabled' : ''}>${escapeHtml(store.name)}${store.is_active ? '' : escapeHtml(text('batchImpairmentInactive'))}</label>`).join('')}</div>
            <small>${escapeHtml(allocationStores === null ? text('batchImpairmentLoading') : selected.length
                ? text('batchImpairmentSelected').replace('{count}', selected.length) : text('batchImpairmentEmpty'))}</small>
            <p data-allocation-error class="msg msg-err" role="alert" hidden></p>
            ${prefix === 'eb' ? `<fieldset style="margin-top:12px;border:1px solid var(--line);border-radius:8px;padding:12px">
                <legend>${escapeHtml(text('batchImpairmentMode'))}</legend>
                <div style="display:flex;flex-wrap:wrap;gap:16px">${[['from_change_date', 'batchImpairmentFromChange'], ['from_arrival', 'batchImpairmentFromArrival']].map(([mode, label]) =>
                    `<label><input type="radio" name="impairment-change-mode" value="${mode}" ${allocationMode === mode ? 'checked' : ''} ${mode === 'from_change_date' && !allocationHistorySupported ? 'disabled' : ''}> ${escapeHtml(text(label))}</label>`).join('')}</div>
                <p data-allocation-mode-help class="cost-detail" data-help-tip data-help-anchor="legend">${escapeHtml(allocationModeHelp())}</p>
                ${allocationHistory.length ? `<small>${escapeHtml(text('batchImpairmentHistory') + historyLabel(allocationHistory))}</small>` : ''}
            </fieldset>` : ''}</fieldset>`;
        root.onchange = () => {
            allocationSelections[prefix] = [...root.querySelectorAll('input[type="checkbox"]:checked')].map(input => Number(input.value));
            root.querySelector('small').textContent = allocationSelections[prefix].length
                ? text('batchImpairmentSelected').replace('{count}', allocationSelections[prefix].length) : text('batchImpairmentEmpty');
            if (allocationSelections[prefix].length) root.querySelector('[data-allocation-error]').hidden = true;
            if (prefix === 'eb') {
                allocationMode = root.querySelector('input[type="radio"]:checked').value;
                root.querySelector('[data-allocation-mode-help]').textContent = allocationModeHelp();
            }
        };
    }
    async function loadAllocationStores() {
        const serial = ++allocationSerial, userId = CURRENT_USER_ID;
        allocationStores = null;
        translateProvisionLabels();
        renderAllocationStores('b');
        try {
            const response = await fetch('/finance-masters/stores', {credentials: 'same-origin', headers: authHeaders()});
            if (serial !== allocationSerial || CURRENT_USER_ID !== userId) return;
            if (response.status === 401) {handleSessionExpired(); return;}
            const data = await response.json();
            if (serial !== allocationSerial || CURRENT_USER_ID !== userId) return;
            if (!response.ok) throw new Error(text('batchImpairmentFailed'));
            allocationStores = data;
            renderAllocationStores('b');
            if (document.getElementById('edit-batch-modal')?.style.display !== 'none') renderAllocationStores('eb');
        } catch (error) {
            if (serial !== allocationSerial || CURRENT_USER_ID !== userId) return;
            const root = document.getElementById('b-impairment-stores');
            if (root) root.textContent = text('batchImpairmentFailed');
        }
    }
    const batchStores = {
        load: loadAllocationStores,
        edit: batch => {
            allocationHistorySupported = Array.isArray(batch.impairment_store_history);
            allocationHistory = batch.impairment_store_history || [];
            allocationMode = allocationHistorySupported ? 'from_change_date' : 'from_arrival';
            renderAllocationStores('eb', batch.impairment_store_ids || [], batch.impairment_store_names || []);
        },
        readMode: () => allocationMode,
        read: prefix => {
            if (allocationStores === null) throw new Error(text('batchImpairmentFailed'));
            if (!allocationSelections[prefix].length) {
                const root = document.getElementById(`${prefix}-impairment-stores`);
                const error = root?.querySelector('[data-allocation-error]');
                if (error) {error.textContent = text('batchImpairmentRequired'); error.hidden = false;}
                root?.querySelector('input[type="checkbox"]:not(:disabled)')?.focus();
                throw new Error(text('batchImpairmentRequired'));
            }
            return [...allocationSelections[prefix]];
        },
        label: batch => batch.impairment_store_names?.join(' / ') || text(batch.impairment_store_history?.some(rule => rule.is_explicit)
            ? 'batchImpairmentDefault' : 'batchImpairmentLegacy'),
        effectiveLabel: ({status, store_names: stores}) => {
            if (!stores.length) return text(status === 'unassigned' ? 'batchImpairmentDefault' : 'batchImpairmentUnlinked');
            let label = stores.join(' / ');
            if (status === 'legacy') label += `（${text('batchImpairmentLegacyAssigned')}）`;
            if (stores.length > 1) label += `（${text('batchImpairmentEqualSplit')}）`;
            return label;
        },
        reset: () => {allocationSerial++; allocationStores = null; allocationSelections.b = []; allocationSelections.eb = [];
            allocationNames.b = []; allocationNames.eb = [];
            allocationMode = 'from_arrival'; allocationHistory = []; allocationHistorySupported = false;},
    };
    window.PageInteractions = {
        batchStores,
        text,
        formatText,
        batchDateTimeInput, batchDateTimeValue,
        reason: options => request({...options, reason: true}),
        confirmSalesRollback: () => request({title: text('rollbackTitle'), message: text('rollbackMessage')}),
        batchLogs,
        cancel: () => { window.HelpTips?.close(); finish(null); closeBatchLogs(); batchStores.reset(); },
    };
})();

/* 明确标记的说明渐进增强为问号浮层；状态、校验及业务警示继续原位显示。 */
(() => {
    'use strict';
    if (typeof MutationObserver === 'undefined' || !document.body ||
        typeof document.createElement('span').showPopover !== 'function') return;
    const entries = new Map();
    let active = null, sequence = 0, frame = 0, hideTimer;
    const label = () => window.PageInteractions.text('helpTip');
    const visible = node => node.isConnected && node.getClientRects().length > 0 &&
        !node.closest('[hidden], [inert]') && getComputedStyle(node).visibility !== 'hidden';
    function close() {
        clearTimeout(hideTimer);
        if (!active) return;
        const entry = active; active = null; entry.pinned = false;
        entry.overButton = entry.overSource = false;
        if (entry.source.matches(':popover-open')) entry.source.hidePopover();
        entry.button.setAttribute('aria-expanded', 'false');
        if (entry.placeholder) {
            if (entry.placeholder.isConnected) entry.placeholder.replaceWith(entry.source);
            else entry.source.remove();
            entry.placeholder = null;
        }
    }
    function position() {
        if (!active) return;
        const {source, button} = active;
        if (!source.isConnected || !visible(button) || button.disabled) {close(); return;}
        const anchor = button.getBoundingClientRect();
        const width = document.documentElement.clientWidth, height = window.innerHeight;
        if (anchor.bottom < 0 || anchor.top > height) {close(); return;}
        const box = source.getBoundingClientRect(), gap = 8, edge = 12;
        const below = height - anchor.bottom - gap - edge, above = anchor.top - gap - edge;
        const top = box.height <= below || below >= above ? anchor.bottom + gap : anchor.top - gap - box.height;
        const left = `${Math.max(edge, Math.min(anchor.left, width - box.width - edge))}px`;
        const y = `${Math.max(edge, Math.min(top, height - box.height - edge))}px`;
        if (source.style.left !== left) source.style.left = left;
        if (source.style.top !== y) source.style.top = y;
    }
    function show(entry) {
        clearTimeout(hideTimer);
        if (!entry.source.isConnected || !visible(entry.button) || entry.button.disabled) return;
        if (active !== entry) close();
        active = entry;
        // 关闭的details不会渲染其后代，即使进入顶层；展示时临时放到该折叠区旁。
        const closed = entry.source.closest('details:not([open])');
        if (closed && !entry.placeholder) {
            entry.placeholder = document.createComment('help-tip-position');
            entry.source.before(entry.placeholder); closed.after(entry.source);
        }
        if (!entry.source.matches(':popover-open')) entry.source.showPopover();
        entry.button.setAttribute('aria-expanded', 'true');
        position();
    }
    function later(entry) {
        clearTimeout(hideTimer);
        hideTimer = setTimeout(() => {
            if (active === entry && !entry.pinned && !entry.overButton && !entry.overSource &&
                document.activeElement !== entry.button) close();
        }, 180);
    }
    function enhance() {
        frame = 0;
        for (const [source, entry] of entries) {
            if (!source.isConnected) {
                if (active === entry) close();
                entry.button.remove(); entries.delete(source);
            }
        }
        document.querySelectorAll('[data-help-tip]').forEach(source => {
            // 动态错误/权限缺失可明确切回行内；不根据文字、字号或颜色猜测。
            const eligible = !!source.textContent.trim() && !source.hidden &&
                !source.hasAttribute('data-help-inline') && !source.matches('[role="alert"], [role="status"]');
            let entry = entries.get(source);
            if (!eligible) {
                if (entry) {
                    if (active === entry) close();
                    if (!entry.button.hidden) entry.button.hidden = true;
                    if (source.classList.contains('help-tip-source')) source.classList.remove('help-tip-source');
                    if (source.hasAttribute('popover')) source.removeAttribute('popover');
                    if (source.getAttribute('role') === 'tooltip') {
                        if (entry.originalRole === null) source.removeAttribute('role');
                        else source.setAttribute('role', entry.originalRole);
                    }
                }
                return;
            }
            if (!entry) {
                const button = document.createElement('button');
                button.type = 'button'; button.className = 'help-tip-trigger'; button.textContent = '?';
                if (!source.id) source.id = `help-tip-${++sequence}`;
                button.setAttribute('aria-describedby', source.id);
                button.setAttribute('aria-expanded', 'false');
                entry = {source, button, originalRole: source.getAttribute('role'), pinned: false, overButton: false, overSource: false};
                entries.set(source, entry);
                button.addEventListener('mouseenter', () => {entry.overButton = true; show(entry);});
                button.addEventListener('mouseleave', () => {entry.overButton = false; later(entry);});
                button.addEventListener('focus', () => show(entry));
                button.addEventListener('blur', () => later(entry));
                button.addEventListener('click', event => {
                    event.preventDefault(); event.stopPropagation();
                    if (active === entry && entry.pinned) close();
                    else {show(entry); entry.pinned = true;}
                });
                source.addEventListener('mouseenter', () => {entry.overSource = true; clearTimeout(hideTimer);});
                source.addEventListener('mouseleave', () => {entry.overSource = false; later(entry);});
            }
            const selector = source.dataset.helpAnchor;
            const anchor = entry.placeholder ? entry.button.parentElement : selector &&
                (source.parentElement.querySelector(selector) || document.querySelector(selector));
            if (anchor) {
                if (entry.button.parentElement !== anchor) anchor.appendChild(entry.button);
            } else if (entry.button.nextElementSibling !== source) source.before(entry.button);
            const context = anchor ? [...anchor.childNodes].filter(node => node !== entry.button).map(node => node.textContent).join('').trim() : '';
            const accessibleLabel = context ? `${context} · ${label()}` : label();
            if (entry.button.getAttribute('aria-label') !== accessibleLabel) entry.button.setAttribute('aria-label', accessibleLabel);
            if (entry.button.hidden) entry.button.hidden = false;
            if (source.getAttribute('popover') !== 'manual') source.setAttribute('popover', 'manual');
            if (source.getAttribute('role') !== 'tooltip') source.setAttribute('role', 'tooltip');
            if (!source.classList.contains('help-tip-source')) source.classList.add('help-tip-source');
        });
        position();
    }
    const schedule = () => {if (!frame) frame = requestAnimationFrame(enhance);};
    new MutationObserver(schedule).observe(document.body, {subtree: true, childList: true, characterData: true,
        attributes: true, attributeFilter: ['data-help-inline', 'hidden', 'open', 'class', 'style', 'disabled', 'role']});
    document.addEventListener('pointerdown', event => {
        if (active && !active.source.contains(event.target) && !active.button.contains(event.target)) close();
    }, true);
    document.addEventListener('focusin', event => {
        if (active && !active.source.contains(event.target) && active.button !== event.target) close();
    });
    document.addEventListener('keydown', event => {
        if (event.key === 'Escape' && active) {event.preventDefault(); event.stopPropagation(); close();}
    }, true);
    document.addEventListener('close', event => {
        if (active && event.target.contains(active.button)) close();
    }, true);
    window.addEventListener('resize', position);
    document.addEventListener('scroll', position, true);
    window.HelpTips = {close, refresh: schedule, setInline: (source, inline) => {
        source.toggleAttribute('data-help-inline', inline); schedule();
    }};
    enhance();
})();
