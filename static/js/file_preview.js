/**
 * Vista previa inmediata al seleccionar imágenes o archivos en cualquier <input type="file">.
 */
(function () {
  if (window.__mcFilePreviewInit) return;
  window.__mcFilePreviewInit = true;

  function formatBytes(bytes) {
    if (!bytes && bytes !== 0) return '';
    if (bytes < 1024) return bytes + ' B';
    if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + ' KB';
    return (bytes / (1024 * 1024)).toFixed(2) + ' MB';
  }

  document.addEventListener('change', function (e) {
    var input = e.target;
    if (!input || input.tagName !== 'INPUT' || input.type !== 'file') return;

    var next = input.nextElementSibling;
    if (next && next.hasAttribute('data-mc-file-preview')) {
      var prevUrl = next.getAttribute('data-object-url');
      if (prevUrl) URL.revokeObjectURL(prevUrl);
      next.remove();
    }

    var file = input.files && input.files[0];
    if (!file) return;

    var box = document.createElement('div');
    box.setAttribute('data-mc-file-preview', '1');
    box.className = 'mt-2 p-2 rounded-xl border border-emerald-200 bg-emerald-50/70 flex items-center gap-3 text-xs';

    if (file.type && file.type.indexOf('image/') === 0) {
      var objUrl = URL.createObjectURL(file);
      box.setAttribute('data-object-url', objUrl);
      var img = document.createElement('img');
      img.src = objUrl;
      img.alt = file.name || 'Vista previa';
      img.className = 'h-16 w-16 rounded-lg object-cover border border-slate-200 bg-white shrink-0 shadow-xs';
      box.appendChild(img);
    }

    var info = document.createElement('div');
    info.className = 'min-w-0 flex-1';

    var title = document.createElement('p');
    title.className = 'font-extrabold text-emerald-900 truncate';
    title.textContent = file.name || 'Archivo seleccionado';

    var meta = document.createElement('p');
    meta.className = 'text-[11px] font-semibold text-emerald-700';
    meta.textContent = 'Listo para guardar (' + formatBytes(file.size) + ')';

    info.appendChild(title);
    info.appendChild(meta);
    box.appendChild(info);

    input.insertAdjacentElement('afterend', box);
  });
})();
