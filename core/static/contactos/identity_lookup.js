(function () {
  "use strict";

  const labels = {
    razon_social: "Razón social",
    nombre_comercial: "Nombre comercial",
    actividad_economica: "Actividad económica",
    telefono: "Teléfono",
    correo: "Correo",
    direccion_fiscal: "Dirección fiscal",
    provincia: "Provincia",
    municipio: "Municipio",
    pais: "País",
    sitio_web: "Sitio web",
    estado_fiscal: "Estado informado por la fuente"
  };

  function normalize(value) {
    return (value || "").trim().replace(/[ -]/g, "").toUpperCase();
  }

  document.querySelectorAll("[data-contact-identity]").forEach(function (root) {
    const idInput = document.getElementById(root.dataset.idInput);
    const typeInput = document.getElementById(root.dataset.typeInput);
    const queryButton = root.querySelector("[data-identity-query]");
    const applyButton = root.querySelector("[data-identity-apply]");
    const statusBox = root.querySelector("[data-identity-status]");
    const preview = root.querySelector("[data-identity-preview]");
    const rows = root.querySelector("[data-identity-rows]");
    const mappingNode = root.querySelector("[data-identity-field-map]");
    const mapping = JSON.parse(mappingNode.textContent || "{}");
    let sequence = 0;
    let controller = null;
    let result = null;
    let initialValues = {};

    function setStatus(message, tone) {
      statusBox.textContent = message;
      statusBox.dataset.tone = tone || "info";
      statusBox.hidden = !message;
    }

    function invalidate(message) {
      sequence += 1;
      if (controller) controller.abort();
      controller = null;
      result = null;
      rows.replaceChildren();
      preview.hidden = true;
      queryButton.disabled = false;
      if (message) setStatus(message, "info");
      else setStatus("", "info");
    }

    idInput.addEventListener("input", function () { invalidate(""); });
    typeInput.addEventListener("change", function () { invalidate(""); });

    queryButton.addEventListener("click", async function () {
      invalidate("");
      const currentSequence = sequence;
      const identification = idInput.value;
      const type = typeInput.value;
      if (!identification.trim() || !type) {
        setStatus("Seleccione el tipo y escriba una identificación.", "error");
        return;
      }
      initialValues = {};
      Object.values(mapping).forEach(function (fieldId) {
        const field = document.getElementById(fieldId);
        if (field) initialValues[fieldId] = field.value;
      });
      const activeController = new AbortController();
      controller = activeController;
      const timer = window.setTimeout(function () { activeController.abort(); }, 6500);
      queryButton.disabled = true;
      setStatus("Consultando la fuente configurada…", "info");
      try {
        const csrf = root.closest("form").querySelector("[name=csrfmiddlewaretoken]").value;
        const response = await fetch(root.dataset.endpoint, {
          method: "POST",
          headers: {"Content-Type": "application/json", "X-CSRFToken": csrf},
          body: JSON.stringify({identificacion: identification, tipo: type}),
          signal: activeController.signal
        });
        const payload = await response.json();
        if (currentSequence !== sequence || (payload.identificacion && (
          normalize(idInput.value) !== payload.identificacion || typeInput.value !== payload.tipo ||
          String(payload.empresa_id) !== root.dataset.companyId
        ))) {
          return;
        }
        if (!response.ok || payload.estado !== "encontrado") {
          setStatus(payload.mensaje || "La consulta no produjo un resultado aplicable.", payload.estado === "no_encontrado" ? "warning" : "error");
          return;
        }
        result = payload;
        rows.replaceChildren();
        Object.keys(payload.datos || {}).forEach(function (key) {
          if (!mapping[key]) return;
          const label = document.createElement("label");
          label.className = "identity-result-row";
          const checkbox = document.createElement("input");
          checkbox.type = "checkbox";
          checkbox.checked = true;
          checkbox.dataset.resultKey = key;
          const text = document.createElement("span");
          const current = initialValues[mapping[key]] || "(vacío)";
          text.textContent = (labels[key] || key) + ": actual «" + current + "»; fuente «" + payload.datos[key] + "»";
          label.append(checkbox, text);
          rows.appendChild(label);
        });
        const updated = payload.fuente_actualizada_en || "no informada";
        setStatus("Resultado encontrado en " + payload.procedencia + ". Consulta: " + payload.consultado_en + "; fuente actualizada: " + updated + ". No es una verificación oficial DGII.", "success");
        preview.hidden = rows.children.length === 0;
      } catch (error) {
        if (currentSequence !== sequence) return;
        if (error.name === "AbortError") {
          setStatus("La consulta agotó el tiempo de espera. Esto no significa que la identificación no exista.", "error");
        } else {
          setStatus("No fue posible consultar la fuente. Los datos escritos se conservaron.", "error");
        }
      } finally {
        window.clearTimeout(timer);
        if (currentSequence === sequence) {
          controller = null;
          queryButton.disabled = false;
        }
      }
    });

    applyButton.addEventListener("click", function () {
      if (!result || normalize(idInput.value) !== result.identificacion || typeInput.value !== result.tipo ||
          String(result.empresa_id) !== root.dataset.companyId) {
        invalidate("El resultado ya no corresponde a la identificación actual. Consulte nuevamente.");
        return;
      }
      const skipped = [];
      rows.querySelectorAll("[data-result-key]:checked").forEach(function (checkbox) {
        const key = checkbox.dataset.resultKey;
        const fieldId = mapping[key];
        const field = document.getElementById(fieldId);
        if (!field) return;
        if (field.value !== initialValues[fieldId]) {
          skipped.push(labels[key] || key);
          return;
        }
        field.value = result.datos[key];
        field.dispatchEvent(new Event("input", {bubbles: true}));
        field.dispatchEvent(new Event("change", {bubbles: true}));
      });
      setStatus(skipped.length ? "Se aplicaron los campos elegidos, excepto los editados manualmente: " + skipped.join(", ") + "." : "Datos elegidos aplicados al formulario. Aún debe guardar el contacto.", skipped.length ? "warning" : "success");
      preview.hidden = true;
    });
  });
})();
