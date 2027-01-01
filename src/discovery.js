(() => {
  const byId = id => document.getElementById(id);
  const form = byId("discovery"), matches = byId("matches");
  const stop = byId("stop-search"), next = byId("next-page"), status = byId("search-status");
  let generation = 0, token, lastQuery;
  async function post(data) {
    const response = await fetch("/control", {
      method: "POST", redirect: "error", body: data, headers: {Accept: "application/json"}, cache: "no-store"
    });
    if (!response.ok) throw new Error("search");
    return response.json();
  }
  function message(action, id) {
    return new URLSearchParams({action, id, csrf: form.elements.csrf.value});
  }
  function cancel() {
    generation++;
    if (token) post(message("stop_search", token)).catch(() => {});
    token = null;
    stop.hidden = true;
    status.textContent = "Búsqueda cancelada.";
  }
  function show(html) {
    // Autoescaped server template. Only the authenticated panel supplies markup.
    const fragment = document.createElement("template");
    fragment.innerHTML = html;
    const libraryChoice = byId("library-choice");
    for (const selection of fragment.content.querySelectorAll(".selection")) {
      if (!libraryChoice) {
        selection.remove();
        continue;
      }
      const button = selection.querySelector("button");
      button.before(libraryChoice.content.cloneNode(true));
      if (button.dataset.op === "acquire") {
        button.before(byId("dispatch-choice").content.cloneNode(true));
      }
    }
    if (!libraryChoice) fragment.content.querySelectorAll(".save-wish").forEach(button => button.remove());
    matches.replaceChildren(fragment.content);
  }
  async function search(data, cursor = 0) {
    cancel();
    const current = generation;
    lastQuery = data;
    matches.replaceChildren();
    next.disabled = true;
    next.hidden = true;
    stop.hidden = false;
    status.textContent = "Buscando libros…";
    data.set("action","discover");
    data.set("cursor",cursor);
    try {
      const start = await post(data);
      if (current !== generation) {
        post(message("stop_search", start.id)).catch(() => {});
        return;
      }
      token = start.id;
      while (current === generation) {
        const result = await post(message("poll",token));
        if (current !== generation) return;
        if (result.cancelled) return cancel();
        // Keep a reader's device and library selections while slow sources finish.
        const selected = [...matches.querySelectorAll(".selection")].map(f => new FormData(f));
        show(result.html);
        for (const selection of matches.querySelectorAll(".selection")) {
          const values = selected.find(d => d.get("result_id") === selection.elements.result_id.value);
          if (!values) continue;
          if (selection.elements.library_id) selection.elements.library_id.value = values.get("library_id");
          for (const box of selection.querySelectorAll("input[type=checkbox]")) {
            box.checked = values.getAll(box.name).includes(box.value);
          }
        }
        if (result.done) {
          token = null;
          status.textContent = "";
          next.hidden = result.next_cursor == null;
          next.disabled = false;
          next.onclick = () => search(lastQuery, result.next_cursor);
          break;
        }
        await new Promise(resolve => setTimeout(resolve, 1100));
      }
    } catch {
      if (current === generation) status.textContent = "No se pudo completar la búsqueda. Revisa los filtros y vuelve a intentarlo.";
    } finally {
      if (current === generation) stop.hidden = true;
    }
  }
  form.addEventListener("submit", event => {
    if (event.submitter?.value !== "catalog") return;
    event.preventDefault();
    return search(new URLSearchParams(new FormData(form)));
  });
  stop.addEventListener("click",cancel);
  matches.addEventListener("click", event => {
    const save = event.target.closest(".save-wish");
    const wish = byId("wish");
    if (!save || !wish) return;
    const {title, isbn, lang, source, external} = save.dataset;
    wish.reset();
    wish.elements.query.value = title;
    wish.elements.isbn.value = isbn;
    if (lang) wish.elements.languages.value = lang;
    const boxes = [...wish.querySelectorAll("input[name=providers]")];
    const found = boxes.some(box => box.value === source);
    if (found) for (const box of boxes) box.checked = box.value === source;
    wish.elements.external_id.value = found ? external : "";
    byId("wishes").open = true;
    byId("wish-editor").open = true;
    wish.elements.query.focus();
  });
})();
