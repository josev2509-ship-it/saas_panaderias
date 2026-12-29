(() => {
  const body = document.body;
  const panel = document.getElementById("app-sidebar");
  const toggle = document.querySelector(".ds-menu-toggle");
  const close = panel?.querySelector(".ds-sidebar-close");
  const overlay = document.querySelector(".ds-sidebar-overlay");
  const mobile = window.matchMedia("(max-width:768px)");
  if (panel && toggle && close) {
    const background = [...body.children].filter(node =>
      node !== panel && node !== overlay && !node.matches("script,style,link,[inert]"));
    const setNav = (open, focus = true) => {
      const modal = open && mobile.matches;
      body.classList.toggle("ds-nav-open", open);
      toggle.setAttribute("aria-expanded", String(open));
      toggle.setAttribute("aria-label", open ? "Cerrar menú" : "Abrir menú");
      panel.inert = !open;
      panel.setAttribute("role", modal ? "dialog" : "navigation");
      if (modal) panel.setAttribute("aria-modal", "true");
      else panel.removeAttribute("aria-modal");
      background.forEach(node => node.inert = modal);
      if (focus) (open ? close : toggle).focus({preventScroll:true});
    };
    setNav(false, false);
    toggle.addEventListener("click", () => setNav(panel.inert));
    close.addEventListener("click", () => setNav(false));
    overlay?.addEventListener("click", () => setNav(false));
    mobile.addEventListener("change", () => setNav(false, panel.contains(document.activeElement)));
    window.addEventListener("pageshow", event => {
      if (event.persisted) setNav(false, panel.contains(document.activeElement));
    });
    panel.addEventListener("keydown", event => {
      if (!mobile.matches || event.key !== "Tab") return;
      const items = [...panel.querySelectorAll("button, a[href], summary, input, [tabindex]")]
        .filter(item => item.tabIndex >= 0 && item.getClientRects().length && !item.disabled);
      const first = items[0], last = items.at(-1);
      if (document.activeElement === (event.shiftKey ? first : last)) {
        event.preventDefault();
        (event.shiftKey ? last : first).focus();
      }
    });
    // Aguardar validaciones de salida. No interceptar descargas ni otras pestañas.
    panel.addEventListener("click", event => {
      const link = event.target.closest("a[href]");
      if (!link || link.hasAttribute("download") || (link.target && link.target !== "_self")
          || event.button || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
      const url = new URL(link.href);
      if (url.origin !== location.origin) return;
      setTimeout(() => {
        if (event.defaultPrevented) return;
        setNav(false, false);
        const anchor = url.hash && document.getElementById(url.hash.slice(1));
        (anchor || document.getElementById("contenido-principal"))?.focus({preventScroll:true});
      }, 0);
    });
  }
  document.addEventListener("keydown", event => {
    if (event.key !== "Escape" || event.defaultPrevented) return;
    if (panel && !panel.inert) {
      close.click();
      return;
    }
    document.querySelectorAll(".ds-modal:not([hidden])").forEach(x => x.hidden = true);
  });
  const links = [...document.querySelectorAll(".app-menu a")];
  const current = links.find(link => link.pathname === location.pathname) ||
    links.filter(link => link.pathname !== "/" && location.pathname.startsWith(link.pathname))
      .sort((a, b) => b.pathname.length - a.pathname.length)[0];
  current?.setAttribute("aria-current", current.pathname === location.pathname ? "page" : "location");
  document.querySelectorAll(".ds-nav-group").forEach((group, index) => {
    const key = `sastre-nav-${group.dataset.group || index}`;
    const hasActive = Boolean(group.querySelector('[aria-current]'));
    try { group.open = hasActive || localStorage.getItem(key) === "open"; }
    catch { group.open = hasActive; }
    group.addEventListener("toggle", () => {
      try { localStorage.setItem(key, group.open ? "open" : "closed"); } catch { /* almacenamiento opcional */ }
    });
  });
  document.querySelector("[data-menu-search]")?.addEventListener("input", event => {
    const query = event.target.value.trim().toLocaleLowerCase("es");
    document.querySelectorAll(".app-menu a").forEach(link => link.hidden = Boolean(query) && !link.textContent.toLocaleLowerCase("es").includes(query));
    document.querySelectorAll(".ds-nav-group").forEach(group => { const visible = Boolean(group.querySelector("a:not([hidden])")); group.hidden = Boolean(query) && !visible; if (query && visible) group.open = true; });
  });
  document.querySelector(".ds-global-search input")?.addEventListener("keydown", event => {
    if (event.key === "Enter" && event.target.value.trim().length >= 2) {
      event.preventDefault();
      window.location.assign(`/core/buscar/?q=${encodeURIComponent(event.target.value.trim())}`);
    }
  });
  if (!document.querySelector("[data-piloto-consulta]")) {
    const favoriteButton = document.createElement("button");
    favoriteButton.type = "button"; favoriteButton.className = "ds-favorite-fab";
    favoriteButton.title = "Agregar o quitar esta pantalla de favoritos";
    favoriteButton.setAttribute("aria-label", favoriteButton.title); favoriteButton.textContent = "☆ Favorito";
    document.querySelector(".ds-main")?.prepend(favoriteButton);
    favoriteButton.addEventListener("click", async () => {
      const csrf = document.cookie.split("; ").find(x => x.startsWith("csrftoken="))?.split("=")[1];
      const data = new URLSearchParams({url: location.pathname, etiqueta: document.title, tipo: "pantalla"});
      const response = await fetch("/core/favoritos/toggle/", {method:"POST", headers:{"X-CSRFToken":csrf || "", "X-Requested-With":"XMLHttpRequest"}, body:data});
      if (!response.ok) return;
      const state = await response.json(); favoriteButton.textContent = state.favorite ? "★ Favorito" : "☆ Favorito";
      favoriteButton.setAttribute("aria-pressed", String(state.favorite));
    });
  }
  const uxScope = [document.querySelector(".ds-user")?.dataset.userId, document.querySelector(".ds-company")?.dataset.companyId, location.pathname].join("|");
  document.querySelectorAll("table").forEach((table, tableIndex) => {
    table.classList.add("ds-enterprise-table"); table.parentElement?.classList.add("ds-enterprise-table-wrap");
    table.querySelectorAll("th").forEach(th => { th.tabIndex = 0; th.setAttribute("scope", "col"); });
    if (table.dataset.enterpriseControls === "off") return;
    if (!table.tHead || table.dataset.enterpriseReady) return; table.dataset.enterpriseReady = "true";
    const toolbar = document.createElement("div"); toolbar.className = "ds-table-toolbar"; toolbar.setAttribute("role", "toolbar");
    const search = document.createElement("input"); search.type = "search"; search.placeholder = "Buscar en la tabla"; search.setAttribute("aria-label", "Buscar en la tabla");
    search.addEventListener("input", () => table.querySelectorAll("tbody tr").forEach(row => row.hidden = !row.textContent.toLocaleLowerCase("es").includes(search.value.toLocaleLowerCase("es"))));
    const key = `sastre-private-views|${uxScope}|${tableIndex}`;
    const readViews = () => { try { return JSON.parse(localStorage.getItem(key)) || {views:[], defaultId:null}; } catch { return {views:[], defaultId:null}; } };
    const writeViews = state => localStorage.setItem(key, JSON.stringify(state));
    const selector = document.createElement("select"); selector.setAttribute("aria-label", "Vistas guardadas privadas");
    const renderViews = selected => { const state=readViews(); selector.replaceChildren(new Option("Vistas privadas", ""), ...state.views.map(view => new Option(`${view.id===state.defaultId ? "★ " : ""}${view.name}`, view.id))); selector.value=selected || ""; };
    selector.addEventListener("change", () => { const view=readViews().views.find(item => item.id===selector.value); if(view){search.value=view.query;search.dispatchEvent(new Event("input"));} });
    const save = document.createElement("button"); save.type="button"; save.className="ds-btn ds-btn--secondary ds-btn--sm"; save.textContent="Guardar vista";
    save.addEventListener("click", () => { const name=window.prompt("Nombre de la vista privada"); if(!name?.trim()) return; const state=readViews(); const id=String(Date.now()); state.views.push({id,name:name.trim(),query:search.value}); writeViews(state); renderViews(id); });
    const rename = document.createElement("button"); rename.type="button"; rename.className="ds-btn ds-btn--tertiary ds-btn--sm"; rename.textContent="Renombrar"; rename.addEventListener("click",()=>{const state=readViews(),view=state.views.find(item=>item.id===selector.value);if(!view)return;const name=window.prompt("Nuevo nombre",view.name);if(!name?.trim())return;view.name=name.trim();writeViews(state);renderViews(view.id);});
    const makeDefault = document.createElement("button"); makeDefault.type="button"; makeDefault.className="ds-btn ds-btn--tertiary ds-btn--sm"; makeDefault.textContent="Predeterminada"; makeDefault.addEventListener("click",()=>{if(!selector.value)return;const state=readViews();state.defaultId=selector.value;writeViews(state);renderViews(selector.value);});
    const remove = document.createElement("button"); remove.type="button"; remove.className="ds-btn ds-btn--tertiary ds-btn--sm"; remove.textContent="Eliminar vista"; remove.addEventListener("click",()=>{if(!selector.value)return;const state=readViews();state.views=state.views.filter(item=>item.id!==selector.value);if(state.defaultId===selector.value)state.defaultId=null;writeViews(state);renderViews();});
    const clear = document.createElement("button"); clear.type="button"; clear.className="ds-btn ds-btn--tertiary ds-btn--sm"; clear.textContent="Limpiar filtro"; clear.addEventListener("click",()=>{search.value="";search.dispatchEvent(new Event("input"));selector.value="";});
    renderViews(); const initial=readViews(); if(initial.defaultId){selector.value=initial.defaultId;selector.dispatchEvent(new Event("change"));}
    toolbar.append(search, selector, save, rename, makeDefault, remove, clear); table.parentElement?.before(toolbar);
  });
  document.querySelectorAll("form").forEach(form => { form.classList.add("ds-enterprise-form"); form.querySelectorAll("[required]").forEach(field => { const label = form.querySelector(`label[for="${field.id}"]`); if(label && !label.querySelector(".ds-required")){const mark=document.createElement("span");mark.className="ds-required";mark.textContent=" *";mark.setAttribute("aria-hidden","true");label.append(mark);} }); });
  document.querySelectorAll(".ds-messages .ds-alert").forEach(message => { message.classList.add("ds-toast"); message.setAttribute("role", message.classList.contains("ds-alert--danger") ? "alert" : "status"); });
  document.querySelectorAll("[data-ds-menu]").forEach(trigger => {
    const panel = document.getElementById(trigger.getAttribute("aria-controls"));
    trigger.addEventListener("click", () => { panel.hidden = !panel.hidden; trigger.setAttribute("aria-expanded", String(!panel.hidden)); });
  });
  document.querySelectorAll("[data-ds-modal-open]").forEach(trigger => trigger.addEventListener("click", () => {
    const modal = document.getElementById(trigger.dataset.dsModalOpen); modal.hidden = false; modal.querySelector("button,input,select,textarea,a")?.focus();
  }));
  document.querySelectorAll("[data-ds-modal-close]").forEach(trigger => trigger.addEventListener("click", () => trigger.closest(".ds-modal").hidden = true));
  document.querySelectorAll("form[data-ds-protect-submit], form[onsubmit*='confirm']").forEach(form => form.addEventListener("submit", () => {
    form.querySelectorAll("button[type=submit]").forEach(button => { button.disabled = true; button.setAttribute("aria-busy", "true"); button.dataset.originalText = button.textContent; button.textContent = "Procesando…"; });
  }));
})();
