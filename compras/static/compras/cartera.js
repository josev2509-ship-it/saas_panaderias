(() => {
  const root = document.querySelector('[data-cartera]');
  if (!root) return;
  for (const a of root.querySelectorAll('.p8-nav a')) {
    if (a.pathname === location.pathname) a.setAttribute('aria-current', 'page');
  }
  const output = root.querySelector('[data-total]');
  if (output) {
    const form = output.closest('form');
    const number = suffix => Number(form.elements.namedItem(suffix)?.value || 0);
    const preview = () => {
      let total = 0;
      for (const line of form.querySelectorAll('[data-compra-linea]')) {
        if (line.querySelector('[name$="-DELETE"]').checked) continue;
        total += Number(line.querySelector('[name$="-cantidad"]').value) *
                 Number(line.querySelector('[name$="-precio"]').value);
      }
      total += number('impuesto') + number('cargos') - number('retenciones') -
               number('descuentos') - number('anticipos_aplicados');
      output.textContent = Number.isFinite(total) ? total.toLocaleString('es-DO', {
        minimumFractionDigits: 2, maximumFractionDigits: 2
      }) : 'Revise las líneas';
    };
    form.addEventListener('input', preview);
    preview();
  }
  for (const form of root.querySelectorAll('form[data-confirmar]')) {
    form.addEventListener('submit', () => {
      form.querySelectorAll('button[type="submit"],button:not([type])').forEach(btn => btn.disabled = true);
    });
  }
  window.addEventListener('pageshow', () => {
    root.querySelectorAll('form[data-confirmar] button').forEach(btn => btn.disabled = false);
  });
})();
