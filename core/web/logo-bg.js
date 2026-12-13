'use strict';
/*
 * Bandori logo wallpaper.
 * 12 logos, each 200px wide with its aspect ratio kept, laid along a 45° row
 * (bottom-left → top-right) with a 150px gap. Each copy of the row sits 300px
 * lower and starts one logo further along the cycle. The sheet is generated to
 * cover the viewport and rebuilt on resize.
 *
 * Every logo is absolutely positioned and placed by its own transform, so no
 * flex/grid track can squeeze the row on wide screens.
 */
(function () {
  const TOTAL = 12, LOGO_W = 200, GAP = 150, ROW_STEP = 300;
  const PITCH = LOGO_W + GAP;
  const COS45 = Math.SQRT1_2;
  const host = document.getElementById('logo-bg');
  if (!host) return;
  const wrap = host.querySelector('.wrap');
  let pending = null;

  function build() {
    const width = window.innerWidth;
    const height = window.innerHeight;
    /* A row follows y = T - (x + LOGO_W); T spans both viewport corners. */
    const rows = Math.ceil((width + height) / ROW_STEP) + 2;
    const cols = Math.ceil((width + LOGO_W) * Math.SQRT2 / PITCH) + 2;
    const frag = document.createDocumentFragment();
    for (let r = 0; r < rows; r++) {
      const start = (r % TOTAL) + 1;
      const top = LOGO_W + r * ROW_STEP;
      for (let c = 0; c < cols; c++) {
        const img = document.createElement('img');
        img.src = '/static/assets/logos/' + (((start - 1 + c) % TOTAL) + 1) + '.png';
        img.alt = '';
        img.decoding = 'async';
        const u = c * PITCH + LOGO_W / 2;
        const x = -LOGO_W + u * COS45;
        const y = top - u * COS45;
        img.style.transform =
          'translate(' + x.toFixed(2) + 'px,' + y.toFixed(2) + 'px) rotate(-45deg) translate(-50%,-50%)';
        frag.appendChild(img);
      }
    }
    wrap.replaceChildren(frag);
  }

  function schedule() {
    if (pending) cancelAnimationFrame(pending);
    pending = requestAnimationFrame(function () { pending = null; build(); });
  }

  build();
  window.addEventListener('resize', schedule);
})();
