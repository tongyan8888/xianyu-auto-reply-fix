// 商品议价设置、账号议价把关与风控规则（对应后端 /bargain 接口）
(function () {
    function headers(json) {
        const h = { 'Authorization': `Bearer ${authToken}` };
        if (json) h['Content-Type'] = 'application/json';
        return h;
    }
    function el(id) { return document.getElementById(id); }
    function lines(text) {
        return String(text || '').split(/\r?\n/).map(s => s.trim()).filter(Boolean);
    }
    function money(v) { return v === null || v === undefined ? '未知' : `${Number(v).toFixed(2).replace(/\.00$/, '')} 元`; }

    window.loadItemBargain = async function (cookieId, itemId) {
        el('editItemFloorPrice').value = '';
        el('editItemMaxRounds').value = '';
        el('editItemFreeShipping').value = '0';
        el('editItemBargainHint').textContent = '';
        try {
            const res = await fetch(`${apiBase}/bargain/items/${encodeURIComponent(cookieId)}/${encodeURIComponent(itemId)}`, { headers: headers() });
            if (!res.ok) return;
            const data = await res.json();
            const s = data.setting || {};
            el('editItemFloorPrice').value = s.floor_price ?? '';
            el('editItemMaxRounds').value = s.max_rounds ?? '';
            el('editItemFreeShipping').value = s.free_shipping ? '1' : '0';
            el('editItemBargainHint').textContent =
                `挂牌价 ${money(data.list_price)}；当前生效底价 ${money(data.effective_floor)}` +
                `（${data.floor_is_custom ? '逐件填写' : '按账号设置推算'}），第 ${data.effective_max_rounds} 次砍价让到底价（前 2 次只诉苦不让价）。底价只给程序把关，不会告诉 AI。`;
        } catch (e) {
            console.error('读取议价设置失败', e);
        }
    };

    window.saveItemBargain = async function (cookieId, itemId) {
        const floor = el('editItemFloorPrice').value.trim();
        const rounds = el('editItemMaxRounds').value.trim();
        const body = {
            floor_price: floor === '' ? null : Number(floor),
            max_rounds: rounds === '' ? null : parseInt(rounds, 10),
            free_shipping: el('editItemFreeShipping').value === '1',
        };
        const res = await fetch(`${apiBase}/bargain/items/${encodeURIComponent(cookieId)}/${encodeURIComponent(itemId)}`, {
            method: 'PUT', headers: headers(true), body: JSON.stringify(body),
        });
        if (!res.ok) throw new Error(await res.text());
    };

    window.loadBargainConfig = async function (accountId) {
        try {
            const res = await fetch(`${apiBase}/bargain/config/${encodeURIComponent(accountId)}`, { headers: headers() });
            if (!res.ok) return;
            const c = (await res.json()).config || {};
            el('bargainGoodsType').value = c.goods_type || 'physical';
            el('bargainRiskEnabled').checked = c.risk_enabled !== false;
            el('bargainHandoffMinutes').value = c.handoff_pause_minutes || 120;
            el('bargainFloorRefusal').value = c.floor_refusal || '';
            el('bargainRefundPhysical').value = c.refund_reply_physical || '';
            el('bargainDiversionKeywords').value = (c.diversion_keywords || []).join('\n');
            el('bargainPromiseKeywords').value = (c.promise_keywords || []).join('\n');
        } catch (e) {
            console.error('读取议价规则失败', e);
        }
    };

    window.saveBargainConfig = async function (accountId) {
        const body = {
            goods_type: el('bargainGoodsType').value,
            risk_enabled: el('bargainRiskEnabled').checked,
            handoff_pause_minutes: parseInt(el('bargainHandoffMinutes').value, 10) || 120,
            floor_refusal: el('bargainFloorRefusal').value.trim() || null,
            refund_reply_physical: el('bargainRefundPhysical').value.trim() || null,
            // 词表留空时不提交，沿用原来的（避免读取失败时误清空）
            diversion_keywords: lines(el('bargainDiversionKeywords').value).length ? lines(el('bargainDiversionKeywords').value) : null,
            promise_keywords: lines(el('bargainPromiseKeywords').value).length ? lines(el('bargainPromiseKeywords').value) : null,
        };
        const res = await fetch(`${apiBase}/bargain/config/${encodeURIComponent(accountId)}`, {
            method: 'PUT', headers: headers(true), body: JSON.stringify(body),
        });
        return res.ok;
    };
})();
