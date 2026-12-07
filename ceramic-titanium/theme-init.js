(function () {
  var root = document.documentElement;
  var mode = '';
  var theme = '';
  var accent = '';
  try {
    var raw = localStorage.getItem('zapretxmel_ceramic_titanium_v1');
    if (raw) {
      var p = JSON.parse(raw);
      if (p.shellStyle === 'ceramic' || p.shellStyle === 'titanium') theme = p.shellStyle;
      if (p.colorMode === 'dark' || p.colorMode === 'light') mode = p.colorMode;
      if (Number.isInteger(p.accent) && p.accent >= 0 && p.accent <= 5) accent = String(p.accent);
    }
  } catch (e) {}
  if (!mode) {
    mode = window.matchMedia && window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark';
  }
  if (theme) root.setAttribute('data-theme', theme);
  root.setAttribute('data-mode', mode);
  if (accent) root.setAttribute('data-accent', accent);
})();
