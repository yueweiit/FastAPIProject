/* 库存盘点调整、逐批预览、历史查询与反向冲销。 */
(() => {
    'use strict';
    const messages = {'zh-CN': {
        confirm: '确认调整', reverse: '确认冲销', reverseAction: '冲销此单', history: '调整记录', detail: '调整详情',
        back: '返回记录', close: '关闭', preview: '预览调整', previous: '上一页', next: '下一页',
        loss: '盘亏', gain: '盘盈', reversal: '冲销', reversed: '已冲销', posted: '已调整',
        count: '实盘数量', before: '调整前账面', after: '调整后账面', change: '变动数量', batch: '批次',
        batchBefore: '批次调整前', batchAfter: '批次调整后', batchAvailable: '批次可用数量', take: '扣减数量',
        unitCost: '入账单价（元）', costChange: '库存成本变动（元）', costReference: '成本依据',
        provision: '调整转出准备（元）', ownership: '跌价归属', unassigned: '待分配', newBatch: '新增盘盈批次',
        reason: '调整原因', reversalReason: '冲销原因', documents: '已核对盘点前的入库和销售单据，相关出入库已入账。',
        pickBatch: '按实际批次指定盘亏数量', fifo: '按 FIFO 建议扣库。已知实物批次时，可指定扣减数量。',
        storesNote: '选择盘盈批次的跌价归属店铺。留空时记录为待分配。',
        number: '调整单号', type: '类型', recorded: '生效时间（北京时间）', actor: '确认人',
        view: '查看详情', empty: '该商品暂无调整记录。', page: '第 {page} 页，共 {total} 笔',
        original: '原调整单', reversalNumber: '冲销单', saved: '调整已记录，库存已更新。',
        loading: '正在读取…', saving: '正在保存…', verifyPreview: '录入条件有变化，请重新预览。',
        selectAmount: '请输入大于等于零的入账单价及成本依据。',
        error: '操作失败',
    }};
    const t = (key, args = {}) => Object.entries(args).reduce((value, [name, replacement]) =>
        value.replaceAll(`{${name}}`, () => String(replacement)),
        (messages[document.documentElement.lang] || messages['zh-CN'])[key] || key);
    const h = value => escapeHtml(String(value ?? ''));
    const number = (value, digits = 0) => value == null ? '—' : Number(value).toLocaleString(
        document.documentElement.lang || 'zh-CN', {minimumFractionDigits: digits, maximumFractionDigits: digits});
    const root = () => document.getElementById('ia-adjustments');
    const node = id => document.getElementById(`iad-${id}`);
    const button = (action, label, extra = '') => `<button type="button" class="btn btn-secondary" data-iad-action="${action}" ${extra}>${h(t(label))}</button>`;
    const post = body => ({method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
    let state = null;

    function reset() {
        state = null;
        if (node('dialog')?.open) node('dialog').close();
        root()?.replaceChildren();
    }

    function start(row, request, onChanged, title, canReverse) {
        reset();
        state = {row, request, onChanged, canReverse, page: 1, busy: false, plan: null, inputs: null, manual: false};
        root().innerHTML = `<dialog class="product-import-dialog inventory-detail allocation-dialog" id="iad-dialog" aria-labelledby="iad-title">
            <div class="inventory-heading allocation-heading"><div><h3 id="iad-title">${h(t(title))}</h3><p>${h(row.sku)} · ${h(row.name)}</p></div>${button('close','close')}</div>
            <div id="iad-body"></div><p id="iad-status" class="inventory-status" role="status" aria-live="polite"></p></dialog>`;
        const dialog = node('dialog');
        dialog.addEventListener('cancel', event => {
            event.preventDefault();
            if (!state.busy) reset();
        });
        dialog.addEventListener('input', event => {
            if (event.target.closest('#iad-inputs')) {
                if (event.target.matches('[data-iad-batch]')) state.manual = true;
                state.plan = null;
                node('preview-body').replaceChildren();
                node('status').textContent = t('verifyPreview');
            }
            syncConfirm();
        });
        dialog.addEventListener('click', click);
        dialog.showModal();
    }

    function syncConfirm() {
        const submit = node('confirm');
        if (submit) submit.disabled = state.busy || !state.plan || !node('reason').value.trim()
            || (node('docs') != null && !node('docs').checked);
    }

    async function run(progress, task) {
        const current = state;
        if (!current || current.busy) return;
        current.busy = true;
        const controls = [...node('dialog').querySelectorAll('button,input,textarea')].map(control => [control, control.disabled]);
        controls.forEach(([control]) => {control.disabled = true;});
        node('status').textContent = t(progress);
        try {
            await task(current);
        } catch (error) {
            if (state === current) node('status').textContent = `${t('error')} · ${error.message}`;
        } finally {
            if (state === current) {
                current.busy = false;
                controls.forEach(([control, disabled]) => {control.disabled = disabled;});
                syncConfirm();
            }
        }
    }

    function planTable(plan, recorded = false) {
        const keys = ['batch','batchBefore','change','batchAfter','unitCost','ownership'];
        if (recorded) keys.push('provision');
        const rows = plan.lines.map(line => `<tr><td>${h(line.batch_no || t('newBatch'))}</td>
            <td>${h(number(line.before_quantity))}</td><td>${h(number(line.quantity_delta))}</td><td>${h(number(line.after_quantity))}</td>
            <td>${h(number(line.unit_cost, 4))}</td><td>${h(line.store_names.join(' / ') || t('unassigned'))}</td>
            ${recorded ? `<td>${h(number(line.provision_transfer, 2))}</td>` : ''}</tr>`).join('');
        return `<p>${h(t('before'))} <strong>${h(number(plan.before_quantity))}</strong> → ${h(t('after'))} <strong>${h(number(plan.after_quantity))}</strong>
            · ${h(t('change'))} ${h(number(plan.quantity_delta))}${recorded ? '' : ` · ${h(t('costChange'))} ${h(number(plan.cost_delta, 2))}`}</p>
            <div class="table-scroll allocation-batches"><table><thead><tr>${keys.map(key => `<th>${h(t(key))}</th>`).join('')}</tr></thead><tbody>${rows}</tbody></table></div>`;
    }

    function confirmFields(reversal) {
        return `<label class="form-group">${h(t(reversal ? 'reversalReason' : 'reason'))}<textarea id="iad-reason" maxlength="1000" required></textarea></label>
            ${reversal ? '' : `<label><input type="checkbox" id="iad-docs"> ${h(t('documents'))}</label>`}
            <div class="allocation-actions"><div>${reversal ? button('back','back') : button('preview','preview')}
            <button type="button" class="btn btn-primary" id="iad-confirm" data-iad-action="post" disabled>${h(t(reversal ? 'reverse' : 'confirm'))}</button></div></div>`;
    }

    async function openCount(row, request, onChanged, canReverse) {
        start(row, request, onChanged, 'confirm', canReverse);
        const gain = row.count.difference > 0;
        node('body').innerHTML = `<p>${h(t(gain ? 'gain' : 'loss'))} · ${h(t('before'))} ${h(number(row.count.system_quantity))} · ${h(t('count'))} ${h(number(row.count.actual_quantity))}</p>
            <div id="iad-inputs">${gain ? `<label class="form-group">${h(t('unitCost'))}<input id="iad-cost" type="number" min="0" step="0.0001" required></label>
                <label class="form-group">${h(t('costReference'))}<input id="iad-cost-reference" maxlength="1000" required></label>
                <fieldset class="allocation-fieldset"><legend>${h(t('ownership'))}</legend><p class="inventory-note">${h(t('storesNote'))}</p><div class="allocation-store-options" id="iad-stores"></div></fieldset>`
                : `<p class="inventory-note">${h(t('fifo'))}</p><details id="iad-manual" hidden><summary>${h(t('pickBatch'))}</summary><div class="table-scroll allocation-batches"><table>
                <thead><tr><th>${h(t('batch'))}</th><th>${h(t('batchAvailable'))}</th><th>${h(t('take'))}</th></tr></thead><tbody id="iad-options"></tbody></table></div></details>`}</div>
            <div id="iad-preview-body"></div>${confirmFields(false)}`;
        if (gain) {
            await run('loading', async current => {
                const stores = await current.request('/finance-masters/stores');
                if (!stores || state !== current) return;
                node('stores').innerHTML = stores.filter(store => store.is_active).map(store =>
                    `<label class="allocation-store-option"><input type="checkbox" name="store" value="${Number(store.id)}"><span>${h(store.name)}</span></label>`).join('');
                node('status').textContent = '';
            });
        } else {
            await previewCount();
        }
    }

    function countInputs(current) {
        if (current.row.count.difference > 0) {
            const cost = node('cost');
            const costReference = node('cost-reference').value.trim();
            if (!cost.checkValidity() || !costReference) throw new Error(t('selectAmount'));
            return {unit_cost: cost.value, cost_reference: costReference,
                impairment_store_ids: [...node('stores').querySelectorAll('input:checked')].map(input => Number(input.value))};
        }
        if (!current.manual) return {};
        const selected = [...node('options').querySelectorAll('input')].map(input =>
            ({batch_id: Number(input.dataset.iadBatch), quantity: Number(input.value)})).filter(item => item.quantity !== 0);
        return {loss_allocations: selected};
    }

    async function previewCount() {
        let payload;
        try {
            payload = countInputs(state);
        } catch (error) {
            node('status').textContent = error.message;
            return;
        }
        await run('loading', async current => {
            const plan = await current.request(`/inventory/stock-counts/${current.row.count.id}/adjustment-preview`, post(payload));
            if (!plan || state !== current) return;
            current.inputs = payload;
            current.plan = plan;
            node('preview-body').innerHTML = planTable(plan);
            if (plan.eligible_batches) {
                const selected = new Map(plan.lines.map(line => [line.batch_id, -line.quantity_delta]));
                node('options').innerHTML = plan.eligible_batches.map(batch => `<tr><td>${h(batch.batch_no)}</td><td>${h(number(batch.remaining_quantity))}</td>
                    <td><input type="number" min="0" max="${Number(batch.remaining_quantity)}" step="1" data-iad-batch="${Number(batch.batch_id)}"
                    aria-label="${h(`${batch.batch_no} ${t('take')}`)}" value="${selected.get(batch.batch_id) || 0}"></td></tr>`).join('');
                node('manual').hidden = false;
            }
            node('status').textContent = '';
        });
    }

    function renderDocument(document) {
        const reference = id => state.canReverse ? button('view', `PD-${id}`, `data-iad-id="${Number(id)}"`) : h(`PD-${id}`);
        node('title').textContent = t('detail');
        node('body').innerHTML = `<p><strong>${h(document.number)} · ${h(t(document.kind))}</strong>
            · ${h(t(document.reversal_id ? 'reversed' : 'posted'))} · ${h(document.occurred_at.replace('T', ' '))} · ${h(document.actor_name)}</p>
            ${document.reversal_of_id ? `<p>${h(t('original'))} ${reference(document.reversal_of_id)}</p>` : ''}
            ${document.reversal_id ? `<p>${h(t('reversalNumber'))} ${reference(document.reversal_id)}</p>` : ''}
            <p>${h(t(document.reversal_of_id ? 'reversalReason' : 'reason'))} · ${h(document.reason)}</p>
            ${document.cost_reference ? `<p>${h(t('costReference'))} · ${h(document.cost_reference)}</p>` : ''}
            ${planTable(document, true)}<div class="allocation-actions"><div>${button('back','back')}
            ${state.canReverse && !document.reversal_id && !document.reversal_of_id
                ? button('reverse','reverseAction', `data-iad-id="${Number(document.id)}"`) : ''}</div></div>`;
    }

    async function openHistory(row, request, onChanged, canReverse) {
        start(row, request, onChanged, 'history', canReverse);
        await loadHistory();
    }

    async function loadHistory() {
        await run('loading', async current => {
            const page = await current.request(`/inventory/stock-adjustments?${new URLSearchParams({product_id: current.row.product_id, page: current.page})}`);
            if (!page || state !== current) return;
            current.page = page.page;
            node('title').textContent = t('history');
            const columns = ['number','type','recorded','before','change','after','actor','view'];
            const rows = page.items.map(item => `<tr><td>${h(item.number)}</td><td>${h(t(item.kind))}${item.reversal_id ? ` · ${h(t('reversed'))}` : ''}</td>
                <td>${h(item.occurred_at.replace('T', ' '))}</td><td>${h(number(item.before_quantity))}</td><td>${h(number(item.quantity_delta))}</td>
                <td>${h(number(item.after_quantity))}</td><td>${h(item.actor_name)}</td><td>${button('view','view', `data-iad-id="${Number(item.id)}"`)}</td></tr>`).join('');
            node('body').innerHTML = rows ? `<div class="table-scroll allocation-batches"><table><thead><tr>${columns.map(key => `<th>${h(t(key))}</th>`).join('')}</tr></thead><tbody>${rows}</tbody></table></div>
                <div class="inventory-footer"><span>${h(t('page', page))}</span><div>${button('previous','previous', page.page <= 1 ? 'disabled' : '')}
                ${button('next','next', page.page * page.page_size >= page.total ? 'disabled' : '')}</div></div>` : `<p>${h(t('empty'))}</p>`;
            node('status').textContent = '';
        });
    }

    async function click(event) {
        const target = event.target.closest('button[data-iad-action]');
        if (!target || state?.busy) return;
        const action = target.dataset.iadAction;
        const id = Number(target.dataset.iadId);
        if (action === 'close') reset();
        else if (action === 'preview') await previewCount();
        else if (action === 'back' || action === 'previous' || action === 'next') {
            state.page += action === 'previous' ? -1 : action === 'next' ? 1 : 0;
            await loadHistory();
        } else if (action === 'view') {
            await run('loading', async current => {
                const detail = await current.request(`/inventory/stock-adjustments/${id}`);
                if (!detail || state !== current) return;
                renderDocument(detail);
                node('status').textContent = '';
            });
        } else if (action === 'reverse' && state.canReverse) {
            await run('loading', async current => {
                const plan = await current.request(`/inventory/stock-adjustments/${id}/reverse-preview`, {method: 'POST'});
                if (!plan || state !== current) return;
                current.plan = plan;
                current.reversalId = id;
                node('title').textContent = t('reverse');
                node('body').innerHTML = `<p>${h(t('original'))} PD-${id}</p>${planTable(plan)}${confirmFields(true)}`;
                node('status').textContent = '';
            });
        } else if (action === 'post') {
            if (!state.plan || !node('reason')?.value.trim() || (node('docs') && !node('docs').checked)) return;
            await run('saving', async current => {
                const basics = {preview_version: current.plan.preview_version, reason: node('reason').value.trim()};
                const payload = current.reversalId ? basics : {...current.inputs, ...basics, documents_checked: true};
                const path = current.reversalId ? `/inventory/stock-adjustments/${current.reversalId}/reverse`
                    : `/inventory/stock-counts/${current.row.count.id}/adjustments`;
                const result = await current.request(path, post(payload));
                if (!result || state !== current) return;
                renderDocument(result);
                node('status').textContent = t('saved');
                await current.onChanged();
            });
        }
    }

    window.InventoryAdjustments = {openCount, openHistory, reset};
})();
