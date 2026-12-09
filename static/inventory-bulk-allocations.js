/* 批次列表批量设置跌价归属。两份首页共用预览、提交和结果反馈。 */
(() => {
    'use strict';
    const messages = {'zh-CN': {
        title:'批量分配归属', selected:'已选 {count} 批', entry:'批量分配归属（{count} 批）',
        stores:'目标店铺', storeHint:'可选择多家店铺，按现有规则均分跌价准备。', mode:'生效方式',
        from_change_date:'从今天起生效', from_arrival:'从入库日起更正',
        changeHelp:'按上海自然日生效，更早期间保留原归属。', arrivalHelp:'按各批次的入库日生效，历史查询按新归属重算。',
        batch:'批次号', original:'原归属', destination:'新归属', day:'生效日', status:'处理结果',
        ready:'可分配', saved:'已保存', unchanged:'无需变更', conflict:'未保存',
        batch_missing:'批次已不存在', batch_voided:'批次已作废', batch_impairment_changed:'归属或到货日期已变化，请重新核对',
        result:'已保存 {saved} 批 · 无需变更 {unchanged} 批 · 未保存 {conflict} 批',
        preview:'预览归属', remaining:'预览未保存批次', confirm:'确认分配',
        close:'关闭', reload:'刷新列表', reconcile:'查询本次回执', retry:'重试原提交',
        pendingEntry:'查看批量归属回执', reloadFailed:'结果已保存，列表刷新失败。',
        unknown:'保存结果待核对，请查询本次回执。', notYetFound:'暂未查到回执，可继续查询或重试原提交。',
        loading:'正在读取…', saving:'正在保存…',
        required:'请选择至少一家店铺。', unavailable:'批量归属数据读取失败，请刷新后重试。',
    }};
    const t = (key, args = {}) => Object.entries(args).reduce((value, [name, item]) =>
        value.replaceAll(`{${name}}`, String(item)), (messages[document.documentElement.lang] || messages['zh-CN'])[key] || key);
    const h = value => escapeHtml(String(value ?? ''));
    const control = (ctx, key) => ctx.dialog.querySelector(`[data-bia="${key}"]`);
    const label = stores => stores ? window.PageInteractions.batchStores.effectiveLabel(stores) : '—';
    let active = null, pending = null, pendingLoadedFor = null;
    const isCurrent = ctx => active === ctx && ctx.userId === CURRENT_USER_ID;
    const request = (ctx, method, path, body) => api(method, path, body, {
        isCurrent: () => isCurrent(ctx), cache:method === 'GET' ? 'no-store' : undefined,
    });
    const unavailable = row => row.code === 'batch_missing' || row.code === 'batch_voided';
    const pendingKey = userId => `inventory-bulk-impairment:${userId}`;

    function hasPending() {
        const userId = CURRENT_USER_ID;
        if (!userId) return false;
        if (pendingLoadedFor !== userId) {
            pendingLoadedFor = userId;
            pending = null;
            try {
                const saved = JSON.parse(sessionStorage.getItem(pendingKey(userId)));
                if (saved?.userId === userId && saved.body?.request_key && Array.isArray(saved.plan?.items)
                    && Array.isArray(saved.ids) && Array.isArray(saved.stores)) pending = saved;
            } catch {
                // 浏览器禁用会话存储时，仍可在当前页面查询回执。
            }
        }
        return pending?.userId === userId;
    }

    function setPending(attempt) {
        const userId = attempt?.userId || CURRENT_USER_ID;
        pending = attempt;
        pendingLoadedFor = userId;
        if (!userId) return;
        try {
            if (attempt) sessionStorage.setItem(pendingKey(userId), JSON.stringify(attempt));
            else sessionStorage.removeItem(pendingKey(userId));
        } catch {
            // 内存中的请求仍保留到当前页面结束。
        }
    }

    function newRequestKey() {
        return Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, '0')).join('');
    }

    function updateButton(count, canWrite) {
        const button = document.getElementById('batch-bulk-impairment-button');
        if (!button) return;
        button.hidden = !canWrite;
        button.disabled = !count && !hasPending();
        button.textContent = hasPending() ? t('pendingEntry') : count ? t('entry', {count}) : t('title');
    }
    function close() {
        const ctx = active;
        active = null;
        if (ctx) { ctx.dialog.close(); ctx.dialog.remove(); }
        if (ctx && hasPending()) updateButton(ctx.ids.length, isOperator());
    }
    function reset() {
        setPending(null);
        close();
    }
    function sync(ctx) {
        const waiting = hasPending();
        control(ctx, 'inputs').disabled = !ctx.loaded || ctx.busy || waiting;
        control(ctx, 'preview').disabled = !ctx.loaded || ctx.busy || !ctx.ids.length || waiting;
        control(ctx, 'preview').textContent = t(ctx.hasResult ? 'remaining' : 'preview');
        control(ctx, 'confirm').hidden = !ctx.plan?.preview_token;
        control(ctx, 'confirm').disabled = ctx.busy || !ctx.plan?.items.some(row => row.status !== 'conflict');
        control(ctx, 'close').disabled = ctx.busy;
        control(ctx, 'reload').hidden = !ctx.refreshPending && !waiting;
        control(ctx, 'reload').disabled = ctx.busy;
        control(ctx, 'reload').textContent = t(waiting ? 'reconcile' : 'reload');
        control(ctx, 'retry').hidden = !waiting || !ctx.receiptMissing;
        control(ctx, 'retry').disabled = ctx.busy;
        control(ctx, 'count').textContent = t('selected', {count:ctx.ids.length});
    }
    const setStatus = (ctx, message) => { control(ctx, 'message').textContent = message; };
    async function run(ctx, work, onError = error => setStatus(ctx, error.message || t('unavailable'))) {
        if (!isCurrent(ctx) || ctx.busy) return;
        ctx.busy = true; sync(ctx);
        try { await work(); }
        catch (error) { if (isCurrent(ctx)) onError(error); }
        finally { if (isCurrent(ctx)) { ctx.busy = false; sync(ctx); } }
    }
    function render(ctx, rows, storeNames) {
        const destination = storeNames.length ? label({status:'assigned', store_names:storeNames}) : '—';
        control(ctx, 'rows').innerHTML = rows.map(row => `<tr data-bia-batch="${Number(row.batch_id)}">
            <td>${h(row.batch_no || `#${row.batch_id}`)}</td><td>${h(label(row.original))}</td><td>${h(destination)}</td>
            <td>${h(row.effective_date || '—')}</td><td>${h(row.code ? t(row.code) : t(row.status))}</td></tr>`).join('');
        control(ctx, 'table').hidden = false;
    }
    function removeUnavailable(ctx, rows) {
        const excluded = new Set(rows.filter(unavailable).map(row => row.batch_id));
        if (!ctx.ids.some(id => excluded.has(id))) return;
        ctx.ids = ctx.ids.filter(id => !excluded.has(id));
        ctx.onRemaining(ctx.ids, excluded);
    }
    function loadChoices(ctx, mode, selectedIds = []) {
        control(ctx, 'store-options').innerHTML = ctx.stores.map(store =>
            `<label class="allocation-store-option"><input type="checkbox" name="bulk-store" value="${Number(store.id)}" ${selectedIds.includes(store.id) ? 'checked' : ''}><span>${h(store.name)}</span></label>`).join('');
        control(ctx, 'mode').value = mode;
        control(ctx, 'mode-help').textContent = t(mode === 'from_arrival' ? 'arrivalHelp' : 'changeHelp');
        ctx.loaded = true;
    }
    async function load(ctx) {
        setStatus(ctx, t('loading'));
        const [stores, draft] = await Promise.all([
            request(ctx, 'GET', '/finance-masters/stores'),
            request(ctx, 'POST', '/batches/impairment-stores/bulk-preview', {batch_ids:ctx.ids}),
        ]);
        if (!isCurrent(ctx)) return;
        ctx.stores = stores.filter(store => store.is_active);
        loadChoices(ctx, draft.impairment_change_mode);
        removeUnavailable(ctx, draft.items);
        render(ctx, draft.items, []);
        setStatus(ctx, '');
    }
    async function preview(ctx) {
        const ids = [...control(ctx, 'store-options').querySelectorAll('input:checked')].map(input => Number(input.value));
        if (!ids.length) { setStatus(ctx, t('required')); return; }
        ctx.plan = null;
        const body = {batch_ids:ctx.ids, impairment_store_ids:ids, impairment_change_mode:control(ctx, 'mode').value};
        setStatus(ctx, t('loading'));
        const plan = await request(ctx, 'POST', '/batches/impairment-stores/bulk-preview', body);
        if (!isCurrent(ctx)) return;
        ctx.plan = {...plan, impairment_store_ids:ids};
        removeUnavailable(ctx, plan.items);
        render(ctx, plan.items, plan.store_names);
        setStatus(ctx, '');
    }
    function save(ctx) {
        const plan = ctx.plan;
        if (!plan?.preview_token || hasPending()) return;
        const body = {request_key:newRequestKey(), versions:plan.versions, impairment_store_ids:plan.impairment_store_ids,
            impairment_change_mode:plan.impairment_change_mode, preview_token:plan.preview_token};
        setPending({userId:ctx.userId, plan, body, stores:ctx.stores, ids:ctx.ids});
        ctx.plan = null;
        return submit(ctx, pending);
    }
    async function submit(ctx, attempt) {
        ctx.receiptMissing = false;
        setStatus(ctx, t('saving'));
        const result = await request(ctx, 'POST', '/batches/impairment-stores/bulk', attempt.body);
        if (!isCurrent(ctx)) return;
        await acceptReceipt(ctx, attempt, result);
    }
    async function acceptReceipt(ctx, attempt, result) {
        const plan = attempt.plan;
        const items = new Map(result.items.map(row => [row.batch_id, row]));
        const counts = {saved:0, unchanged:0, conflict:0};
        if (items.size !== plan.items.length || plan.items.some(row => !Object.hasOwn(counts, items.get(row.batch_id)?.status))) {
            throw new Error(t('unavailable'));
        }
        for (const row of items.values()) counts[row.status]++;
        setPending(null);
        ctx.receiptMissing = false;
        ctx.ids = [...items.values()].filter(row => row.status === 'conflict' && !unavailable(row)).map(row => row.batch_id);
        ctx.onRemaining(ctx.ids, [...items.keys()]);
        ctx.hasResult = true;
        render(ctx, plan.items.map(row => ({...row, ...items.get(row.batch_id)})), plan.store_names);
        ctx.summary = t('result', counts);
        setStatus(ctx, ctx.summary);
        ctx.refreshPending = true;
        await refresh(ctx);
    }
    async function refresh(ctx) {
        try {
            await ctx.reload();
            if (!isCurrent(ctx)) return;
            ctx.refreshPending = false;
            setStatus(ctx, ctx.summary);
        } catch {
            if (isCurrent(ctx)) setStatus(ctx, `${ctx.summary}。${t('reloadFailed')}`);
        }
    }
    async function reconcile(ctx) {
        const attempt = pending;
        ctx.receiptMissing = false;
        setStatus(ctx, t('loading'));
        let result;
        try {
            const key = encodeURIComponent(attempt.body.request_key);
            result = await request(ctx, 'GET', `/batches/impairment-stores/bulk-receipts/${key}`);
        } catch (error) {
            if (!isCurrent(ctx)) return;
            if (error.status !== 404) throw error;
            ctx.receiptMissing = true;
            setStatus(ctx, t('notYetFound'));
            return;
        }
        if (isCurrent(ctx)) await acceptReceipt(ctx, attempt, result);
    }
    function saveFailed(ctx, error) {
        if (![400, 409, 422].includes(error.status)) {
            setStatus(ctx, error.status && error.status < 500 ? error.message : t('unknown'));
            return;
        }
        setPending(null);
        ctx.receiptMissing = false;
        ctx.onRemaining(ctx.ids, []);
        setStatus(ctx, error.message);
    }
    function open(ids, onRemaining, reload) {
        if ((!ids.length && !hasPending()) || !isOperator()) return;
        close();
        const dialog = document.createElement('dialog');
        dialog.id = 'batch-bulk-impairment-dialog';
        dialog.className = 'product-import-dialog inventory-detail allocation-dialog';
        dialog.setAttribute('aria-labelledby', 'batch-bulk-impairment-title');
        dialog.innerHTML = `<div class="inventory-heading allocation-heading"><div><h3 id="batch-bulk-impairment-title">${h(t('title'))}</h3><p data-bia="count"></p></div>
            <button class="btn btn-secondary" type="button" data-bia="close">${h(t('close'))}</button></div>
            <fieldset data-bia="inputs" disabled><div class="allocation-editor-grid">
                <div class="allocation-fieldset"><h4>${h(t('stores'))}</h4><p class="allocation-field-hint">${h(t('storeHint'))}</p><div class="allocation-store-options" data-bia="store-options"></div></div>
                <div class="allocation-fieldset"><label for="batch-bulk-impairment-mode">${h(t('mode'))}</label>
                    <select id="batch-bulk-impairment-mode" data-bia="mode" aria-describedby="batch-bulk-impairment-mode-help">${['from_change_date','from_arrival'].map(mode => `<option value="${mode}">${h(t(mode))}</option>`).join('')}</select>
                    <p id="batch-bulk-impairment-mode-help" class="allocation-field-hint" data-bia="mode-help"></p></div></div></fieldset>
            <div class="table-scroll allocation-batches" data-bia="table" hidden><table><thead><tr>${['batch','original','destination','day','status'].map(key => `<th scope="col">${h(t(key))}</th>`).join('')}</tr></thead><tbody data-bia="rows"></tbody></table></div>
            <div class="allocation-actions"><p data-bia="message" role="status" aria-live="polite"></p><div>
                <button class="btn btn-secondary" type="button" data-bia="reload" hidden>${h(t('reload'))}</button>
                <button class="btn btn-secondary" type="button" data-bia="retry" hidden>${h(t('retry'))}</button>
                <button class="btn btn-secondary" type="button" data-bia="preview">${h(t('preview'))}</button>
                <button class="btn btn-primary" type="button" data-bia="confirm" hidden>${h(t('confirm'))}</button></div></div>`;
        const ctx = {dialog, ids, onRemaining, reload, userId:CURRENT_USER_ID, busy:false, loaded:false, plan:null,
            hasResult:false, refreshPending:false, receiptMissing:false};
        active = ctx;
        dialog.addEventListener('cancel', event => { event.preventDefault(); if (!ctx.busy) close(); });
        control(ctx, 'inputs').addEventListener('change', () => {
            ctx.plan = null;
            if (!ctx.hasResult) control(ctx, 'table').hidden = true;
            control(ctx, 'mode-help').textContent = t(control(ctx, 'mode').value === 'from_arrival' ? 'arrivalHelp' : 'changeHelp');
            sync(ctx);
        });
        control(ctx, 'close').onclick = close;
        control(ctx, 'preview').onclick = () => run(ctx, () => preview(ctx));
        control(ctx, 'confirm').onclick = () => run(ctx, () => save(ctx), error => saveFailed(ctx, error));
        control(ctx, 'reload').onclick = () => run(ctx, () => hasPending() ? reconcile(ctx) : refresh(ctx));
        control(ctx, 'retry').onclick = () => {
            if (hasPending() && ctx.receiptMissing) run(ctx, () => submit(ctx, pending), error => saveFailed(ctx, error));
        };
        document.body.append(dialog);
        dialog.showModal();
        if (hasPending()) {
            const {plan, stores, ids:pendingIds} = pending;
            ctx.ids = pendingIds;
            ctx.stores = stores;
            loadChoices(ctx, plan.impairment_change_mode, plan.impairment_store_ids);
            render(ctx, plan.items, plan.store_names);
            setStatus(ctx, t('unknown'));
            sync(ctx);
            return;
        }
        return run(ctx, () => load(ctx));
    }
    window.InventoryBulkAllocations = {open, reset, updateButton, hasPending};
})();
