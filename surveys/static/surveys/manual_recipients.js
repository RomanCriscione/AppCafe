(() => {
    const result = document.getElementById("manual-batch-result");
    if (result) {
        try {
            sessionStorage.removeItem(`gota-survey-recipients-${result.dataset.actor}`);
        } catch {
            // The result remains usable without browser storage.
        }
        return;
    }
    const form = document.getElementById("recipient-form");
    if (!form) return;
    const boxes = Array.from(form.querySelectorAll("input[data-recipient]"));
    const count = document.getElementById("selection-count");
    const list = document.getElementById("selection-list");
    const key = `gota-survey-recipients-${form.dataset.actor}`;
    let stored = [];
    try {
        stored = JSON.parse(sessionStorage.getItem(key)) || [];
    } catch {
        // The form still works without browser storage.
    }
    const selected = new Map();
    if (Array.isArray(stored)) {
        for (const pair of stored.slice(0, 5)) {
            if (Array.isArray(pair) && /^\d{1,19}$/.test(pair[0]) && typeof pair[1] === "string") {
                selected.set(pair[0], pair[1]);
            }
        }
    }

    function render() {
        count.textContent = `${selected.size} de 5 seleccionados`;
        for (const box of boxes) box.checked = selected.has(box.value);
        list.replaceChildren();
        for (const [id, name] of selected) {
            const item = document.createElement("li");
            item.append(`${name} `);
            const remove = document.createElement("button");
            remove.type = "button";
            remove.textContent = "Quitar";
            remove.setAttribute("aria-label", `Quitar a ${name}`);
            remove.addEventListener("click", () => {
                selected.delete(id);
                render();
            });
            item.append(remove);
            list.append(item);
        }
        try {
            sessionStorage.setItem(key, JSON.stringify([...selected]));
        } catch {
            // Selection on the current page remains available.
        }
    }

    for (const box of boxes) {
        box.addEventListener("change", () => {
            if (box.checked && selected.size >= 5 && !selected.has(box.value)) {
                box.checked = false;
                count.textContent = "El límite es de cinco. Quitá un usuario para seleccionar otro.";
                return;
            }
            if (box.checked) selected.set(box.value, box.dataset.recipient);
            else selected.delete(box.value);
            render();
        });
    }
    form.addEventListener("submit", (event) => {
        if (!selected.size) {
            event.preventDefault();
            count.textContent = "Seleccioná al menos un usuario.";
            return;
        }
        for (const box of boxes) box.removeAttribute("name");
        for (const id of selected.keys()) {
            const field = document.createElement("input");
            field.type = "hidden";
            field.name = "users";
            field.value = id;
            form.append(field);
        }
    });
    render();
})();
