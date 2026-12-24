/*
 * Apply the persisted OpenSmith theme before first paint to avoid a flash.
 * Kept as an external file (rather than an inline script) so the production
 * Content-Security-Policy can stay at script-src 'self'.
 */
(function () {
  try {
    var stored = localStorage.getItem('opensmith.theme');
    var root = document.documentElement;
    if (stored === 'light') {
      root.classList.remove('dark');
      root.classList.add('light');
      root.style.colorScheme = 'light';
    } else {
      root.classList.add('dark');
      root.classList.remove('light');
      root.style.colorScheme = 'dark';
    }
  } catch (e) {
    /* localStorage can be unavailable in hardened/private contexts. */
  }
})();
