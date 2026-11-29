(() => {
    const payment = document.getElementById('payment_type');
    if (!payment) return;
    const methods = document.getElementById('transfer-methods');
    const proof = document.getElementById('proofBox');
    const partial = document.getElementById('partialInfoBox');
    function updatePayment() {
        const transfer = ['full', 'partial'].includes(payment.value);
        [methods, proof].forEach(section => {
            section.hidden = !transfer;
            section.disabled = !transfer;
            section.style.display = transfer ? 'block' : 'none';
        });
        partial.style.display = payment.value === 'partial' ? 'block' : 'none';
        const selected = methods.querySelector('input:checked');
        methods.querySelectorAll('.payment-details-box').forEach(box => {
            box.style.display = transfer && selected && box.id === 'details' + selected.value ? 'block' : 'none';
        });
    }
    payment.addEventListener('change', updatePayment);
    methods.addEventListener('change', updatePayment);
    updatePayment();
    document.querySelectorAll('[data-copy-account]').forEach(button => {
        button.addEventListener('click', async () => {
            const account = document.getElementById(button.dataset.copyAccount);
            try {
                await navigator.clipboard.writeText(account.textContent.trim());
                button.textContent = 'تم النسخ';
            } catch (_) {
                button.textContent = 'حدّد الرقم وانسخه';
            }
        });
    });
})();
