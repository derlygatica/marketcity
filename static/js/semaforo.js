(function () {
    const POLL_INTERVAL_MS = 5 * 60 * 1000; // 5 minutos (300.000 ms)

    function parseHHMMToTodayDate(hhmm) {
        if (!hhmm || !/^\d{2}:\d{2}$/.test(hhmm)) return null;
        const [h, m] = hhmm.split(':').map(Number);
        const now = new Date();
        return new Date(now.getFullYear(), now.getMonth(), now.getDate(), h, m, 0, 0);
    }

    function applyBadgeUI(container, state, closesAt, opensNext) {
        const badge = container.querySelector('[data-semaforo-badge]');
        const subtext = container.querySelector('[data-semaforo-subtext]');
        if (!badge) return;

        badge.classList.remove(
            'bg-emerald-500', 'bg-emerald-100', 'text-emerald-800', 'text-white',
            'bg-amber-500', 'bg-amber-100', 'text-amber-900',
            'bg-sky-600', 'bg-sky-100', 'text-sky-800',
            'bg-rose-600', 'bg-slate-200', 'text-slate-700'
        );

        if (state === 'open') {
            badge.classList.add('bg-emerald-500', 'text-white');
            badge.textContent = '🟢 Abierto Ahora';
            if (subtext) subtext.textContent = closesAt ? `Cierra a las ${closesAt}` : 'Atendiendo ahora';
        } else if (state === 'closing_soon') {
            badge.classList.add('bg-amber-500', 'text-white');
            badge.textContent = '🟡 Cierra Pronto';
            if (subtext) subtext.textContent = closesAt ? `Cierra a las ${closesAt}` : 'Últimos minutos';
        } else if (state === 'opening_soon') {
            badge.classList.add('bg-sky-600', 'text-white');
            badge.textContent = '🔵 Abre Pronto';
            if (subtext) subtext.textContent = opensNext ? `Abre ${opensNext}` : 'Próximo a abrir';
        } else {
            badge.classList.add('bg-rose-600', 'text-white');
            badge.textContent = '🔴 Cerrado';
            if (subtext) subtext.textContent = opensNext ? `Abre ${opensNext}` : 'Cerrado por ahora';
        }
    }

    // Evaluación 100% local sin red para locales establecidos (data-dynamic="0")
    function evaluateStaticScheduleLocally(container) {
        const currentState = container.dataset.state || 'closed';
        const closesAtStr = container.dataset.closesAt || '';
        const opensAtStr = container.dataset.opensAt || '';
        const opensNext = container.dataset.opensNext || '';
        const now = new Date();

        if (currentState === 'open' || currentState === 'closing_soon') {
            const closeDt = parseHHMMToTodayDate(closesAtStr);
            if (closeDt) {
                const diffMins = (closeDt - now) / 60000;
                if (diffMins <= 0) {
                    container.dataset.state = 'closed';
                    applyBadgeUI(container, 'closed', '', opensNext);
                } else if (diffMins <= 40 && currentState !== 'closing_soon') {
                    container.dataset.state = 'closing_soon';
                    applyBadgeUI(container, 'closing_soon', closesAtStr, opensNext);
                }
            }
        } else if (currentState === 'closed' || currentState === 'opening_soon') {
            const openDt = parseHHMMToTodayDate(opensAtStr);
            if (openDt) {
                const diffMins = (openDt - now) / 60000;
                if (diffMins <= 0) {
                    container.dataset.state = 'open';
                    applyBadgeUI(container, 'open', closesAtStr, '');
                } else if (diffMins <= 45 && currentState !== 'opening_soon') {
                    container.dataset.state = 'opening_soon';
                    applyBadgeUI(container, 'opening_soon', closesAtStr, opensNext);
                }
            }
        }
    }

    // Consulta al backend cada 5 minutos exclusivamente para locales dinámicos (data-dynamic="1")
    async function fetchDynamicStatus(container) {
        if (document.hidden) return;
        const apiUrl = container.dataset.statusUrl;
        if (!apiUrl) return;

        try {
            const sep = apiUrl.includes('?') ? '&' : '?';
            const res = await fetch(`${apiUrl}${sep}_=${Date.now()}`, {
                cache: 'no-store',
                headers: { 'Accept': 'application/json' }
            });
            if (!res.ok) return;
            const data = await res.json();
            if (!data || !data.state || data.state === 'error') return;

            container.dataset.state = data.state;
            container.dataset.closesAt = data.closes_at || '';
            container.dataset.opensAt = data.opens_at || '';
            container.dataset.opensNext = data.opens_next || '';
            applyBadgeUI(container, data.state, data.closes_at, data.opens_next);
        } catch (_) {
            // Silencioso ante cortes momentáneos de red móvil
        }
    }

    document.addEventListener('DOMContentLoaded', function () {
        const nodes = document.querySelectorAll('[data-semaforo-widget]');
        if (!nodes.length) return;

        const dynamicNodes = [];
        const staticNodes = [];

        nodes.forEach((node) => {
            if (node.dataset.dynamic === '1') {
                dynamicNodes.push(node);
            } else {
                staticNodes.push(node);
            }
        });

        // Locales establecidos: evaluación local en navegador sin consumir servidor
        if (staticNodes.length > 0) {
            setInterval(() => {
                staticNodes.forEach(evaluateStaticScheduleLocally);
            }, 60 * 1000);
        }

        // Locales dinámicos: sondeo controlado cada 5 minutos
        if (dynamicNodes.length > 0) {
            setInterval(() => {
                dynamicNodes.forEach(fetchDynamicStatus);
            }, POLL_INTERVAL_MS);

            document.addEventListener('visibilitychange', () => {
                if (!document.hidden) {
                    dynamicNodes.forEach(fetchDynamicStatus);
                }
            });
        }
    });
})();