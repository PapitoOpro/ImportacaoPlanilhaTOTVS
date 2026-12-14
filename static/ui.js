/*
 * Movimento da tela de Ferramentas, no padrão do site (site-msti) e do painel (painel-msti).
 * Só visual: nenhuma função da página depende deste arquivo. Sem o Motion (falha no carregamento)
 * ou com movimento reduzido, nada anima e tudo continua funcionando.
 */
(() => {
  'use strict';

  const M = window.Motion;
  const reduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const EASE = [0.22, 1, 0.36, 1];
  const animar = Boolean(M && M.animate) && !reduce;

  // ---------------------------------------------------------------- luz que segue o cursor
  // Passa a posição do cursor para o `[data-pointer]` mais próximo (--spot-x/--spot-y), uma vez por frame.
  if (window.matchMedia('(hover: hover)').matches) {
    let frame = 0;
    let last = null;
    const update = () => {
      frame = 0;
      const alvo = last && last.target instanceof Element ? last.target.closest('[data-pointer]') : null;
      if (!alvo) return;
      const r = alvo.getBoundingClientRect();
      alvo.style.setProperty('--spot-x', `${last.clientX - r.left}px`);
      alvo.style.setProperty('--spot-y', `${last.clientY - r.top}px`);
    };
    document.addEventListener('pointermove', e => {
      last = e;
      if (!frame) frame = requestAnimationFrame(update);
    }, { passive: true });
  }

  if (!animar) return;

  // ---------------------------------------------------------------- troca de tela
  // A tela nova sobe 8 px e aparece (200 ms); seus blocos entram um depois do outro.
  const blocos = view => [...view.children].filter(el => !el.classList.contains('hidden') && el.tagName !== 'SCRIPT');

  function entrar(view) {
    if (!view) return;
    M.animate(view, { opacity: [0, 1], y: [8, 0] }, { duration: 0.2, ease: EASE });
    blocos(view).forEach((el, i) => {
      M.animate(el, { opacity: [0, 1], y: [12, 0] }, { duration: 0.45, ease: EASE, delay: 0.04 + i * 0.06 });
    });
  }

  const visivel = () => document.querySelector('.view:not(.hidden)');
  // O roteamento da página roda antes (o listener dela foi registrado primeiro).
  window.addEventListener('hashchange', () => entrar(visivel()));
  entrar(visivel());

  // ---------------------------------------------------------------- caixas de diálogo
  // Fundo escurece e a caixa sobe levemente ao abrir (avisos, categorias, prévia antes de gerar).
  function abrirCaixa(backdrop) {
    M.animate(backdrop, { opacity: [0, 1] }, { duration: 0.2 });
    const caixa = backdrop.querySelector('.modal') || backdrop.firstElementChild;
    if (caixa) M.animate(caixa, { opacity: [0, 1], y: [10, 0], scale: [0.98, 1] }, { duration: 0.24, ease: EASE });
  }

  // ---------------------------------------------------------------- resultados
  // Ao aparecer, os indicadores e painéis do resultado entram em sequência.
  function mostrarResultado(results) {
    const itens = [...results.querySelectorAll(':scope > .stats > *, :scope > .grid > :not(.hidden)')];
    itens.forEach((el, i) => M.animate(el, { opacity: [0, 1], y: [10, 0] }, { duration: 0.4, ease: EASE, delay: i * 0.05 }));
  }

  const abriu = (el, antes) => antes !== null && antes.split(/\s+/).includes('hidden') && !el.classList.contains('hidden');

  new MutationObserver(mudancas => {
    for (const m of mudancas) {
      if (m.type === 'attributes') {
        const el = m.target;
        if (!abriu(el, m.oldValue)) continue;
        if (el.classList.contains('backdrop')) abrirCaixa(el);
        else if (el.classList.contains('results')) mostrarResultado(el);
      } else {
        m.addedNodes.forEach(n => {
          if (n instanceof HTMLElement && n.classList.contains('backdrop') && !n.classList.contains('hidden')) abrirCaixa(n);
        });
      }
    }
  }).observe(document.body, { subtree: true, childList: true, attributes: true, attributeFilter: ['class'], attributeOldValue: true });

  // O aviso de entrada pode já estar aberto quando este arquivo carrega.
  document.querySelectorAll('.backdrop:not(.hidden)').forEach(abrirCaixa);
})();
