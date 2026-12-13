/* Shared visual depth and media controls also apply to plugin mount containers. */
(() => {
  const surfaces = '.card,.provider,.bubble,.flow-stage,.flow-channel,.usage-stat,pre,fieldset,aside,.hero';
  function depth() {
    document.querySelectorAll(surfaces).forEach(el => {
      let n = 1;
      for (let parent = el.parentElement; parent; parent = parent.parentElement) {
        if (parent.matches(surfaces)) n++;
      }
      el.style.setProperty('--surface-alpha', String(1 - 0.5 ** n));
    });
  }
  new MutationObserver(depth).observe(document.body, {childList:true,subtree:true});
  depth();
})();
