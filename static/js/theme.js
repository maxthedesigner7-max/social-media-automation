/* Applies saved display preferences before first paint (loaded in <head>, no defer)
   so a dark-mode or large-text user never sees a flash of the default look. */
(function () {
  var root = document.documentElement;
  root.classList.add('js');
  var KEY = 'sp_prefs';
  var DEFAULTS = {
    theme: 'system', density: 'comfortable', text: 'm', contrast: 'standard',
    motion: 'system', shortcuts: 'on', instant: 'on'
  };

  function read() {
    var saved = {};
    try { saved = JSON.parse(localStorage.getItem(KEY) || '{}') || {}; } catch (e) { saved = {}; }
    var out = {};
    for (var k in DEFAULTS) { out[k] = saved[k] || DEFAULTS[k]; }
    return out;
  }
  function write(prefs) {
    try { localStorage.setItem(KEY, JSON.stringify(prefs)); } catch (e) { /* storage blocked: preferences last for this page only */ }
  }
  function attr(name, value) {
    if (value) { root.setAttribute('data-' + name, value); } else { root.removeAttribute('data-' + name); }
  }
  function apply(p) {
    attr('theme', p.theme === 'light' || p.theme === 'dark' ? p.theme : null);
    attr('density', p.density === 'compact' ? 'compact' : null);
    attr('text', p.text === 'l' || p.text === 'xl' ? p.text : null);
    attr('contrast', p.contrast === 'high' ? 'high' : null);
    attr('motion', p.motion === 'reduce' ? 'reduce' : null);
  }

  window.spPrefs = { read: read, write: write, apply: apply, defaults: DEFAULTS };
  apply(read());
})();
