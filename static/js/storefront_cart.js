/* All browsing/cart changes stay on this device until final confirmation. */
(() => {
    'use strict';
    const element = document.getElementById('local-cart-config');
    if (!element) return;
    const config = JSON.parse(element.textContent);
    const catalogue = new Map((config.products || []).map(p => [p.id, p]));
    let items = [];
    let storageOK = true;
    function read() {
        try {
            const saved = localStorage.getItem(config.key);
            const rows = saved === null ? (config.initialItems || []).map(row => ({...catalogue.get(row.id), ...row})) : JSON.parse(saved);
            if (!Array.isArray(rows)) throw new Error('invalid cart');
            const seen = new Set();
            items = rows.filter(row => row && typeof row.id === 'string' && !seen.has(row.id) &&
                Number.isSafeInteger(row.quantity) && row.quantity > 0 && seen.add(row.id))
                .map(row => ({...row, ...catalogue.get(row.id)}));
        } catch (_) {
            storageOK = false;
            message('تعذّر قراءة السلة المحفوظة. فعّل التخزين المحلي بالمتصفح ثم أعد تحميل الصفحة.');
        }
    }
    function message(text) {
        document.querySelectorAll('#local-cart-message, [data-local-cart-message]').forEach(box => {
            box.textContent = text; box.hidden = !text;
        });
    }
    let errorDialog;
    function showError(text) {
        message(text);
        if (!errorDialog) {
            errorDialog = document.createElement('dialog');
            errorDialog.id = 'local-cart-error-dialog';
            errorDialog.dir = 'rtl';
            errorDialog.setAttribute('role', 'alertdialog');
            errorDialog.setAttribute('aria-labelledby', 'local-cart-error-title');
            errorDialog.setAttribute('aria-describedby', 'local-cart-error-text');
            const title = node('h2', 'تعذّر متابعة الطلب');
            title.id = 'local-cart-error-title';
            const body = node('p');
            body.id = 'local-cart-error-text';
            const close = button('مراجعة السلة', 'إغلاق التنبيه ومراجعة السلة', () => errorDialog.close());
            errorDialog.append(title, body, node('p', 'راجع الكميات في السلة قبل المتابعة.'), close);
            document.body.append(errorDialog);
        }
        errorDialog.querySelector('#local-cart-error-text').textContent = text;
        if (!errorDialog.open) errorDialog.showModal();
        return false;
    }
    const cartRows = () => items.map(row => ({id: row.id, quantity: row.quantity, price: row.price, note: row.note || ''}));
    let checking = false;
    async function validateBeforeNextStep(control) {
        if (checking) return false;
        read();
        if (!items.length || !storageOK || config.paused) {
            return showError(config.paused ? config.pauseMessage : 'السلة فارغة أو تعذّر حفظها. راجع السلة قبل المتابعة.');
        }
        const snapshot = JSON.stringify(cartRows());
        checking = true;
        control.setAttribute('aria-busy', 'true');
        try {
            const response = await fetch(config.validateUrl, {
                method: 'POST', credentials: 'same-origin', cache: 'no-store',
                headers: {'X-CSRFToken': config.csrfToken},
                body: new URLSearchParams({local_cart: snapshot}),
            });
            const result = await response.json();
            if (!response.ok || result.valid !== true) {
                return showError(result.error || 'تعذّر التحقق من توفر الكميات. حاول مجدداً.');
            }
            read();
            if (!storageOK || JSON.stringify(cartRows()) !== snapshot) {
                render();
                return showError('تغيّرت السلة أثناء التحقق. راجع الكميات ثم اضغط المتابعة مجدداً.');
            }
            return true;
        } catch (_) {
            return showError('تعذّر التحقق من توفر الكميات. تحقق من الاتصال ثم حاول مجدداً؛ لم يتم الانتقال للخطوة التالية.');
        } finally {
            checking = false;
            control.removeAttribute('aria-busy');
        }
    }
    function save() {
        try { localStorage.setItem(config.key, JSON.stringify(items)); storageOK = true; }
        catch (_) { storageOK = false; message('تعذّر حفظ السلة على الجهاز. لا تغلق الصفحة؛ فعّل التخزين المحلي قبل متابعة الطلب.'); }
    }
    function money(amount) {
        const rate = Number(config.rate);
        const places = Number.isInteger(config.decimalPlaces) ? Math.max(0, Math.min(6, config.decimalPlaces)) : 2;
        const usd = config.currency === 'USD' ? amount : rate > 0 ? amount / rate : null;
        const syp = config.currency === 'USD' ? rate > 0 ? amount * rate : null : amount;
        const parts = [];
        if (config.displayCurrency !== 'SYP' && usd !== null) parts.push(usd.toLocaleString('en-US', {maximumFractionDigits: config.currency === 'USD' ? places : 2, minimumFractionDigits: 0}) + ' $');
        if (config.displayCurrency !== 'USD' && syp !== null) parts.push(syp.toLocaleString('en-US', {maximumFractionDigits: config.currency === 'SYP' ? places : 0}) + ' ل.س');
        return parts.join(' / ') || amount.toFixed(places) + (config.currency === 'USD' ? ' $' : ' ل.س');
    }
    const total = () => items.reduce((sum, row) => sum + Number(row.price || 0) * row.quantity, 0);
    const hasHiddenPrice = () => items.some(row => row.price == null);
    const totalLabel = () => hasHiddenPrice() ? 'يُحدّد عند تأكيد الطلب' : money(total());
    function node(tag, text, className) {
        const result = document.createElement(tag);
        if (text !== undefined) result.textContent = text;
        if (className) result.className = className;
        return result;
    }
    function button(text, label, action) {
        const result = node('button', text, 'btn btn-outline-primary');
        result.type = 'button'; result.setAttribute('aria-label', label);
        result.addEventListener('click', action);
        return result;
    }
    function quantityControl(row) {
        const control = node('div', undefined, 'local-quantity');
        const input = node('input');
        input.type = 'number'; input.min = '0'; input.step = '1'; input.value = row.quantity;
        input.inputMode = 'numeric'; input.setAttribute('aria-label', 'كمية ' + row.name);
        input.addEventListener('change', () => { change(row.id, Number(input.value)); render(); });
        control.append(button('−', 'نقص كمية ' + row.name, () => change(row.id, row.quantity - 1)), input,
            button('+', 'زيادة كمية ' + row.name, () => change(row.id, row.quantity + 1)));
        return control;
    }
    function change(id, quantity, note) {
        const product = catalogue.get(id) || items.find(row => row.id === id);
        const existing = items.find(row => row.id === id);
        if (!product || !Number.isSafeInteger(quantity) || quantity < 0 || quantity > 2147483647) return;
        if (quantity > (existing ? existing.quantity : 0)) {
            if (config.paused) return message(config.pauseMessage);
            if (!product.sellable) return showError('هذا المنتج غير متاح للشراء عبر المتجر.');
            if (!product.unlimited && quantity > product.available) return showError(
                'الكمية المطلوبة غير متوفرة: ' + product.name + '\nالمطلوب: ' + quantity +
                ' — المتوفر: ' + product.available + '\nلم يتم تغيير كمية السلة؛ الكمية المحفوظة: ' + (existing ? existing.quantity : 0));
        }
        message('');
        if (!quantity) items = items.filter(row => row.id !== id);
        else if (existing) { existing.quantity = quantity; if (note !== undefined) existing.note = note; }
        else items.push({...product, quantity, note: note || ''});
        save(); render();
        return true;
    }
    function render() {
        const count = items.reduce((sum, row) => sum + row.quantity, 0);
        const badge = document.getElementById('cart-count');
        if (badge) { badge.textContent = count; badge.classList.toggle('is-hidden', !count); }
        const bar = document.getElementById('local-cart-bar');
        if (bar) { bar.hidden = !count; bar.textContent = 'السلة (' + count + ') — ' + totalLabel(); }
        document.querySelectorAll('.add-to-cart-form').forEach(form => {
            const id = form.closest('[data-product-id]').dataset.productId;
            const row = items.find(item => item.id === id);
            const controls = form.querySelector('.local-product-quantity');
            controls.replaceChildren();
            if (row) controls.append(quantityControl(row));
            form.querySelector('[type=submit]').hidden = !!row;
        });
        const list = document.getElementById('local-cart-items');
        if (list) {
            const readonly = list.dataset.readonly === 'true';
            list.replaceChildren();
            if (!count) list.append(node('p', 'السلة فارغة.'));
            items.forEach(row => {
                const line = node('div', undefined, 'local-cart-line');
                if (row.image) {
                    const url = new URL(row.image, location.href);
                    if (['http:', 'https:'].includes(url.protocol)) {
                        const image = node('img', undefined, 'local-cart-thumbnail');
                        image.width = 44; image.height = 44;
                        image.src = url.href; image.alt = row.name || ''; image.loading = 'lazy';
                        line.append(image);
                    }
                }
                const info = node('div', undefined, 'local-cart-info');
                info.append(node('strong', row.name || 'منتج غير متاح'));
                if (row.price != null) info.append(node('div', 'سعر الوحدة: ' + money(Number(row.price)), 'local-cart-unit-price'));
                info.append(node('div', row.price == null ? 'السعر غير معروض' : 'المجموع: ' + money(Number(row.price) * row.quantity)));
                line.append(info);
                if (readonly) {
                    line.append(node('span', 'الكمية: ' + row.quantity));
                    if (row.note) line.append(node('p', row.note, 'local-cart-note'));
                    list.append(line);
                    return;
                }
                line.append(quantityControl(row), button('حذف', 'حذف ' + row.name, () => change(row.id, 0)));
                const details = node('details', undefined, 'local-cart-note');
                details.open = !!row.note;
                details.append(node('summary', 'إضافة ملاحظة (لون، قياس..)'));
                const label = node('label', 'ملاحظة المنتج');
                const note = node('textarea', undefined, 'form-control mt-1');
                note.value = row.note || ''; note.maxLength = 2000; note.rows = 2;
                note.setAttribute('aria-label', 'ملاحظة ' + row.name);
                note.addEventListener('input', () => {
                    const current = items.find(item => item.id === row.id);
                    if (current) { current.note = note.value; save(); }
                });
                label.append(note); details.append(label); line.append(details);
                list.append(line);
            });
        }
        document.querySelectorAll('[data-local-total]').forEach(el => { el.textContent = totalLabel(); });
        document.querySelectorAll('[data-local-item-count]').forEach(el => { el.textContent = '(' + items.length + ' أصناف)'; });
        const required = document.getElementById('local-required-amount');
        if (required) required.textContent = hasHiddenPrice() ? 'يُحدّد عند تأكيد الطلب' : money(total() * Number(config.requiredPercent) / 100);
        const checkout = document.getElementById('local-checkout-link');
        if (checkout) { checkout.setAttribute('aria-disabled', String(!count || !storageOK || config.paused)); }
    }
    read();
    if (config.page === 'success') {
        try {
            const snapshotKey = config.key + ':submitted:' + config.token;
            const submitted = JSON.parse(sessionStorage.getItem(snapshotKey) || 'null');
            if (Array.isArray(submitted)) {
                items = items.map(row => {
                    const sent = submitted.find(item => item.id === row.id);
                    return sent ? {...row, quantity: Math.max(0, row.quantity - sent.quantity)} : row;
                }).filter(row => row.quantity > 0);
                save(); sessionStorage.removeItem(snapshotKey);
            }
        } catch (_) { /* Keep a cart if its submission snapshot cannot be read. */ }
        return;
    }
    const dialog = document.getElementById('local-cart-dialog');
    document.querySelectorAll('[data-open-local-cart]').forEach(trigger => trigger.addEventListener('click', event => {
        event.preventDefault(); read(); render(); dialog.showModal();
    }));
    if (dialog) {
        document.getElementById('local-cart-close').addEventListener('click', () => dialog.close());
        dialog.addEventListener('click', event => { if (event.target === dialog) dialog.close(); });
        document.getElementById('local-cart-clear').addEventListener('click', () => {
            items = []; save();
            if (storageOK) dialog.close();
            render();
        });
    }
    document.querySelectorAll('.add-to-cart-form').forEach(form => form.addEventListener('submit', event => {
        event.preventDefault(); change(form.closest('[data-product-id]').dataset.productId, 1);
    }));
    const detail = document.getElementById('local-product-form');
    function populateEditor(form) {
        const existing = items.find(row => row.id === form.dataset.productId);
        form.elements.quantity.value = existing ? existing.quantity : 1;
        form.elements.item_note.value = existing ? existing.note || '' : '';
        form.querySelector('button[type=submit]').textContent = existing ? 'حفظ التعديلات' : 'إضافة إلى السلة';
    }
    function bindEditor(form) {
        populateEditor(form);
        form.addEventListener('submit', event => {
            event.preventDefault();
            const quantity = Number(form.elements.quantity.value);
            if (!Number.isSafeInteger(quantity) || quantity < 1) return message('أدخل كمية صحيحة أكبر من صفر.');
            const changed = change(form.dataset.productId, quantity, form.elements.item_note.value);
            if (changed && storageOK) {
                populateEditor(form);
                if (productDialog && productDialog.contains(form)) productDialog.close();
                message('السلة محفوظة على الجهاز.');
            }
        });
    }
    const productDialog = document.getElementById('local-product-dialog');
    if (detail) bindEditor(detail);
    if (productDialog) {
        document.getElementById('local-product-close').addEventListener('click', () => productDialog.close());
        productDialog.addEventListener('click', event => { if (event.target === productDialog) productDialog.close(); });
        document.querySelectorAll('.product-image-link').forEach(link => link.addEventListener('click', event => {
            const card = link.closest('[data-product-id]');
            const template = card && document.getElementById('local-product-' + card.dataset.productId);
            if (!template || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
            event.preventDefault();
            read(); render(); message('');
            const content = document.getElementById('local-product-content');
            content.replaceChildren(template.content.cloneNode(true));
            const product = catalogue.get(card.dataset.productId);
            const price = content.querySelector('[data-product-price]');
            if (price && product) price.textContent = money(Number(product.price));
            const editor = content.querySelector('[data-product-editor]');
            if (editor) bindEditor(editor);
            content.querySelectorAll('[data-product-image]').forEach(thumbnail => thumbnail.addEventListener('click', () => {
                let image = content.querySelector('[data-product-main-image]');
                if (!image) {
                    image = node('img', undefined, 'local-product-image');
                    image.setAttribute('data-product-main-image', ''); image.alt = product.name;
                    content.querySelector('[data-product-title]').after(image);
                }
                image.src = thumbnail.dataset.productImage;
            }));
            productDialog.showModal();
        }));
    }
    const checkoutLink = document.getElementById('local-checkout-link');
    if (checkoutLink) checkoutLink.addEventListener('click', async event => {
        event.preventDefault();
        if (await validateBeforeNextStep(checkoutLink)) location.assign(checkoutLink.href);
    });
    // Checkout/review read the same local cart; only the final form carries it.
    const confirm = document.getElementById('local-confirm-form');
    function guardForm(form, prepare) {
        let validated = false;
        form.addEventListener('submit', async event => {
            if (validated) { validated = false; return; }
            event.preventDefault();
            if (!await validateBeforeNextStep(form)) return;
            if (prepare && !prepare()) return;
            validated = true;
            form.requestSubmit(event.submitter || undefined);
        });
    }
    if (confirm) guardForm(confirm, () => {
        const rows = cartRows();
        confirm.elements.local_cart.value = JSON.stringify(rows);
        try { sessionStorage.setItem(config.key + ':submitted:' + confirm.elements.checkout_token.value, JSON.stringify(rows)); }
        catch (_) { return showError('تعذّر حفظ بيانات التأكيد على الجهاز. فعّل التخزين ثم حاول مجدداً.'); }
        // Disable after native submission so the clicked button can submit normally.
        setTimeout(() => { confirm.querySelector('button[type=submit], button:not([type])').disabled = true; }, 0);
        return true;
    });
    if (config.page === 'checkout') {
        const form = document.querySelector('form[enctype]');
        guardForm(form);
    }
    const search = document.getElementById('local-catalog-search');
    if (search) {
        const originalOrder = new Map(Array.from(document.querySelectorAll('.product-column')).map((card, index) => [card.dataset.productId, index]));
        if (search.elements.sort) search.elements.sort.value = new URL(location.href).searchParams.get('sort') || '';
        function filter(push) {
            const q = search.elements.q.value.trim().toLocaleLowerCase();
            const category = search.elements.category.value;
            const category2 = search.elements.category2.value;
            const sort = search.elements.sort ? search.elements.sort.value : '';
            let visible = 0;
            document.querySelectorAll('.product-column').forEach(card => {
                const p = catalogue.get(card.dataset.productId);
                const show = p.name.toLocaleLowerCase().includes(q) && (!category || category === p.category) && (!category2 || category2 === p.category2);
                card.hidden = !show; if (show) visible++;
            });
            document.querySelectorAll('.products-grid').forEach(grid => {
                const cards = Array.from(grid.querySelectorAll('.product-column'));
                cards.sort((a, b) => {
                    const first = catalogue.get(a.dataset.productId);
                    const second = catalogue.get(b.dataset.productId);
                    if (sort === 'name') return first.name.localeCompare(second.name, 'ar');
                    if (sort === 'price_asc' || sort === 'price_desc') {
                        if (first.price == null || second.price == null) return (first.price == null) - (second.price == null);
                        return (Number(first.price) - Number(second.price)) * (sort === 'price_asc' ? 1 : -1);
                    }
                    return originalOrder.get(a.dataset.productId) - originalOrder.get(b.dataset.productId);
                });
                cards.forEach(card => grid.append(card));
            });
            document.querySelectorAll('.catalog-category').forEach(section => {
                section.hidden = !section.querySelector('.product-column:not([hidden])');
            });
            const empty = document.getElementById('local-catalog-empty');
            if (empty) empty.hidden = visible > 0;
            if (push) {
                const url = new URL(location.href);
                ['q', 'category', 'category2', 'sort'].filter(name => search.elements[name]).forEach(name => {
                    const value = search.elements[name].value;
                    if (value) url.searchParams.set(name, value); else url.searchParams.delete(name);
                });
                history.pushState(null, '', url);
            }
        }
        search.addEventListener('submit', event => { event.preventDefault(); filter(true); });
        search.addEventListener('input', () => filter(false));
        search.addEventListener('change', () => filter(true));
        window.addEventListener('popstate', () => {
            const params = new URL(location.href).searchParams;
            ['q', 'category', 'category2', 'sort'].filter(name => search.elements[name]).forEach(name => { search.elements[name].value = params.get(name) || ''; });
            filter(false);
        });
        filter(false);
    }
    window.addEventListener('storage', event => { if (event.key === config.key) { read(); render(); } });
    window.addEventListener('pageshow', () => {
        read(); render();
        if (detail) populateEditor(detail);
        if (confirm) confirm.querySelector('button[type=submit], button:not([type])').disabled = false;
    });
    render();
    if (storageOK) save();
    // Enable add buttons only after all cart initialization has succeeded.
    // The form also blocks native submission if this script fails to load.
    document.querySelectorAll('.add-to-cart-form button[type=submit]').forEach(button => {
        button.disabled = false;
    });
})();
