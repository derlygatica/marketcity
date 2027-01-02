(function () {
  function cleanRut(val) {
    return (val || '').replace(/[^0-9kK]/g, '').toUpperCase();
  }

  function calcRutDv(body) {
    let sum = 0;
    let mul = 2;
    for (let i = body.length - 1; i >= 0; i--) {
      sum += parseInt(body[i], 10) * mul;
      mul = mul === 7 ? 2 : mul + 1;
    }
    const rem = 11 - (sum % 11);
    if (rem === 11) return '0';
    if (rem === 10) return 'K';
    return String(rem);
  }

  function formatRut(cleaned) {
    if (cleaned.length < 2) return cleaned;
    const body = cleaned.slice(0, -1);
    const dv = cleaned.slice(-1);
    const formattedBody = body.replace(/\B(?=(\d{3})+(?!\d))/g, '.');
    return `${formattedBody}-${dv}`;
  }

  function isValidRut(cleaned) {
    if (cleaned.length < 8 || cleaned.length > 10) return false;
    const body = cleaned.slice(0, -1);
    const dv = cleaned.slice(-1);
    if (!/^\d+$/.test(body)) return false;
    return calcRutDv(body) === dv;
  }

  function validateRutField(input) {
    if (!input || input.readOnly) return;
    const raw = (input.value || '').trim();
    let hint = input.parentElement && input.parentElement.querySelector('[data-rut-hint]');
    if (!hint && input.parentElement) {
      hint = document.createElement('p');
      hint.setAttribute('data-rut-hint', '1');
      hint.className = 'text-[10px] font-bold mt-0.5';
      input.insertAdjacentElement('afterend', hint);
    }

    if (!raw) {
      input.setCustomValidity('');
      if (hint) hint.textContent = '';
      return;
    }

    const cleaned = cleanRut(raw);
    const formatted = formatRut(cleaned);
    input.value = formatted;
    input.dispatchEvent(new Event('input', { bubbles: true }));

    if (isValidRut(cleaned)) {
      input.setCustomValidity('');
      input.classList.remove('border-rose-400');
      input.classList.add('border-emerald-400');
      if (hint) {
        hint.textContent = '✓ RUT válido';
        hint.className = 'text-[10px] font-bold mt-0.5 text-emerald-700';
      }
    } else {
      input.setCustomValidity('RUT chileno inválido.');
      input.classList.remove('border-emerald-400');
      input.classList.add('border-rose-400');
      if (hint) {
        hint.textContent = '✕ RUT inválido (verifica el dígito verificador)';
        hint.className = 'text-[10px] font-bold mt-0.5 text-rose-600';
      }
    }
  }

  document.addEventListener('blur', function (e) {
    if (e.target && e.target.matches && e.target.matches('[data-rut-validate]')) {
      validateRutField(e.target);
    }
  }, true);
})();
