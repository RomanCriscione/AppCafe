(() => {
    const controls = document.getElementById("manual-delivery");
    if (!controls) return;
    const csrf = controls.querySelector("[name=csrfmiddlewaretoken]").value;
    const start = document.getElementById("send-pending");
    const progress = document.getElementById("delivery-progress");
    const buttons = Array.from(document.querySelectorAll("[data-delivery-url]"));
    const rows = new Map(Array.from(document.querySelectorAll("[data-selection]"), row => [row.dataset.selection, row]));
    const totals = document.querySelectorAll("[data-total]");
    let busy = false;

    function updateControls() {
        start.disabled = busy || !buttons.some(button => button.dataset.action === "pending");
        for (const button of buttons) {
            button.disabled = busy;
            button.hidden = !["retry", "recover"].includes(button.dataset.action);
            button.textContent = button.dataset.action === "recover" ? "Registrar interrupción" : "Reintentar";
        }
    }

    function render(data) {
        for (const item of data.rows) {
            const row = rows.get(String(item.id));
            row.querySelector("[data-state]").textContent = item.status;
            row.querySelector("[data-reason]").textContent = item.reason;
            const button = row.querySelector("[data-delivery-url]");
            if (button) {
                button.dataset.action = item.action;
                button.dataset.version = item.version;
            }
        }
        for (const total of totals) total.textContent = data.totals[total.dataset.total];
    }

    async function process(selected) {
        if (busy) return;
        const queue = selected.map(button => ({ url: button.dataset.deliveryUrl, version: button.dataset.version }));
        busy = true;
        updateControls();
        try {
            for (const [index, item] of queue.entries()) {
                progress.textContent = `Procesando ${index + 1} de ${queue.length}…`;
                const response = await fetch(item.url, {
                    method: "POST",
                    body: new URLSearchParams({ version: item.version }),
                    headers: { "X-CSRFToken": csrf, "Accept": "application/json" },
                    signal: AbortSignal.timeout(20000),
                });
                const data = await response.json();
                progress.textContent = data.message;
                if (!response.ok) break;
                render(data);
                if (!["processed", "skipped"].includes(data.result)) break;
            }
        } catch {
            progress.textContent = "Se perdió la confirmación de la solicitud. Actualizá el resultado antes de continuar.";
            for (const button of buttons) button.dataset.action = "";
        } finally {
            busy = false;
            updateControls();
        }
    }

    start.addEventListener("click", () => process(buttons.filter(button => button.dataset.action === "pending")));
    for (const button of buttons) button.addEventListener("click", () => process([button]));
    updateControls();
    controls.hidden = false;
})();
