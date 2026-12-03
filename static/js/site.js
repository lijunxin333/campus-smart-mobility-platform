(() => {
    const dialog = document.querySelector('#operation-confirm');
    let confirmation;
    if (dialog) {
        dialog.addEventListener('close', () => {
            const pending = confirmation;
            confirmation = undefined;
            if (!pending || dialog.returnValue !== 'confirm') return;
            pending.form.dataset.confirmed = 'true';
            pending.form.requestSubmit(pending.submitter || undefined);
        });
    }

    document.addEventListener('submit', event => {
        const form = event.target;
        if (event.defaultPrevented || (form.getAttribute('method') || 'get').toLowerCase() !== 'post') return;
        if (form.dataset.busy === 'true') {
            event.preventDefault();
            return;
        }
        if (form.dataset.confirm && form.dataset.confirmed !== 'true') {
            if (dialog?.showModal) {
                event.preventDefault();
                confirmation = { form, submitter: event.submitter };
                dialog.returnValue = '';
                dialog.querySelector('p').textContent = form.dataset.confirm;
                dialog.showModal();
                return;
            }
            if (!window.confirm(form.dataset.confirm)) {
                event.preventDefault();
                return;
            }
        }
        delete form.dataset.confirmed;
        form.dataset.busy = 'true';
        form.setAttribute('aria-busy', 'true');
        if (event.submitter) event.submitter.classList.add('is-loading');
    });

    window.addEventListener('pageshow', () => {
        for (const form of document.querySelectorAll('form[data-busy]')) {
            delete form.dataset.busy;
            form.removeAttribute('aria-busy');
            form.querySelector('.is-loading')?.classList.remove('is-loading');
        }
    });

    for (const region of document.querySelectorAll('[data-page-size]')) {
        const items = [...region.querySelectorAll('[data-page-item]')];
        const size = Number(region.dataset.pageSize);
        const button = region.querySelector('[data-page-more]');
        if (!button || size <= 0 || items.length <= size) continue;
        let visible = size;
        const update = () => {
            items.forEach((item, index) => { item.hidden = index >= visible; });
            button.hidden = visible >= items.length;
        };
        button.addEventListener('click', () => {
            const next = items[visible];
            visible += size;
            update();
            if (button.hidden && next) (next.querySelector('a, button') || next).focus();
        });
        update();
    }
})();

for (const button of document.querySelectorAll('[data-copy-phone]')) {
    const link = button.parentElement.querySelector('[data-phone-number]');
    const feedback = button.parentElement.querySelector('[data-copy-feedback]');
    button.hidden = false;
    button.addEventListener('click', async () => {
        const number = link.textContent.trim();
        try {
            if (!navigator.clipboard) throw new Error('Clipboard unavailable');
            await navigator.clipboard.writeText(number);
            feedback.textContent = '已复制手机号';
        } catch {
            const selection = window.getSelection();
            const range = document.createRange();
            range.selectNodeContents(link);
            selection.removeAllRanges();
            selection.addRange(range);
            if (document.execCommand?.('copy')) {
                selection.removeAllRanges();
                feedback.textContent = '已复制手机号';
            } else {
                feedback.textContent = '已选中手机号，请手动复制';
            }
        }
    });
}
