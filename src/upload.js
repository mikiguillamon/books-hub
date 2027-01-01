// Tickets and browsers without JS keep the single-file form.
(() => {
    if (!window.fetch || !window.crypto?.randomUUID || !window.FormData) return;
    const form = document.getElementById("upload");
    const input = form.elements.file;
    const button = form.querySelector("button");
    const status = document.getElementById("upload-status");
    const results = document.getElementById("upload-results");
    input.multiple = true;
    document.getElementById("batch-hint").hidden = false;

    const post = body => fetch("/control", {
        method: "POST", headers: {Accept: "application/json"},
        credentials: "same-origin", redirect: "error", body
    });
    let batch = 0;
    async function track(id, pending, csrf, total) {
        let ready = 0;
        for (let attempt = 0; attempt < 45 && pending.size; attempt++) {
            await new Promise(resolve => setTimeout(resolve, 4000));
            if (id !== batch) return;
            try {
                const response = await post(new URLSearchParams({
                    action: "progress", csrf, ids: Array.from(pending.keys()).join(",")
                }));
                if (!response.ok) break;
                const updates = await response.json();
                if (id !== batch) return;
                for (const [key, show] of pending) {
                    const {state, error, book_id} = updates[key];
                    if (state === "queued") continue;
                    if (state === "processing" || state === "submitting") {
                        show("Importando…", "pending");
                        continue;
                    }
                    if (state === "ready") {
                        ready++;
                        show("En biblioteca", "ready", book_id);
                    } else if (error === "cwa_duplicate" || error === "duplicate") {
                        show("Posible duplicado. Comprueba la biblioteca.");
                    } else {
                        show("Revisa el resultado en Actividad antes de repetir.");
                    }
                    pending.delete(key);
                }
                status.textContent = `En biblioteca: ${ready} de ${total}. ` +
                    (pending.size ? `Pendientes: ${pending.size}.` : "Proceso terminado.");
            } catch {
                break;
            }
        }
        if (id === batch && pending.size) {
            status.textContent = "Consulta Actividad para ver el resultado. No vuelvas a subir los archivos.";
        }
    }

    form.addEventListener("submit", async event => {
        event.preventDefault();
        if (button.disabled) return;
        const files = Array.from(input.files);
        const id = ++batch;
        if (files.length > 50) {
            status.textContent = "Selecciona un máximo de 50 archivos por lote.";
            return;
        }
        const body = new FormData(form);
        button.disabled = input.disabled = true;
        results.replaceChildren();
        const pending = new Map();
        let stopped = false;
        for (const [index, file] of files.entries()) {
            status.textContent = `Subiendo ${index + 1} de ${files.length}…`;
            const row = document.createElement("li");
            results.append(row);
            function show(message, state = "warning", bookId) {
                row.textContent = file.name + " · " + message;
                row.dataset.state = state;
                if (form.dataset.catalog === "yes" && Number.isSafeInteger(bookId) && bookId > 0) {
                    const link = document.createElement("a");
                    link.href = "/book/" + bookId;
                    link.textContent = "Abrir libro";
                    row.append(" · ", link);
                }
            }
            if (/\.zip$/i.test(file.name)) {
                show("Selecciona el EPUB original. Una carpeta de Apple Books necesita convertirse en un archivo EPUB.");
                continue;
            }
            if (!file.size || file.size > Number(form.dataset.limit)) {
                show(file.size ? "Supera el límite por archivo. Elige una copia más pequeña." : "El archivo está vacío.");
                continue;
            }
            body.set("file", file);
            body.set("key", crypto.randomUUID());
            try {
                const response = await post(body);
                if (response.status === 413) {
                    show("El archivo supera el límite de subida.");
                    continue;
                }
                if (!response.ok) throw new Error();
                const result = await response.json();
                if (result.state === "queued" && result.job_id) {
                    pending.set(result.job_id, show);
                    show("En cola", "pending");
                } else if (result.error === "duplicate") {
                    show("Ya se había recibido este archivo.");
                } else if (result.state === "quarantined") {
                    show("En cuarentena. Revisa el formato y la protección del archivo.");
                } else {
                    throw new Error();
                }
            } catch {
                show("No se pudo confirmar la subida. Comprueba Actividad antes de repetirla.");
                stopped = true;
                break;
            }
        }
        input.value = "";
        button.disabled = input.disabled = false;
        if (stopped) {
            status.textContent = "Subida interrumpida. Revisa Actividad antes de continuar.";
            return;
        }
        status.textContent = pending.size ? `En cola para importar: ${pending.size} de ${files.length}.` :
            "No se añadieron libros. Revisa los avisos.";
        await track(id, pending, body.get("csrf"), files.length);
    });
})();
