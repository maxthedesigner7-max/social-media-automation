/* Dashboard behaviour. Everything here is an enhancement: the pages work
   (filters, forms, navigation) without it. No inline handlers anywhere, so
   the Content-Security-Policy can forbid inline script. */
(function () {
  'use strict';

  function $(selector, root) { return (root || document).querySelector(selector); }
  function $$(selector, root) { return Array.prototype.slice.call((root || document).querySelectorAll(selector)); }
  function prefs() { return window.spPrefs ? window.spPrefs.read() : {}; }

  /* ---- the queue: choosing a post opens it in the panel beside the list, without reloading the page. The panel
     comes from the post's own page (same address as the link), so it is exactly what a reload would show; the
     address changes too, so Back, Forward, bookmarks and a reload all land on the same post. If anything goes
     wrong the link is simply followed, and the list keeps its scroll position through the reload. ---- */
  var SCROLL_KEY = 'sp_scroll';
  function rememberPlace() {
    try { sessionStorage.setItem(SCROLL_KEY, JSON.stringify({ path: location.pathname, y: window.scrollY })); }
    catch (e) { /* storage blocked: the page simply opens at the top */ }
  }
  function itemOf(url) {
    try { return new URL(url, location.href).searchParams.get('item'); } catch (e) { return null; }
  }
  function markChosen(id) {
    $$('a.card-link, a.row-link').forEach(function (link) {
      var chosen = itemOf(link.href) === id;
      if (chosen) { link.setAttribute('aria-current', 'true'); } else { link.removeAttribute('aria-current'); }
      var holder = link.closest('.card, tr');
      if (holder) { holder.classList.toggle('is-selected', chosen); }
    });
  }
  var shown = location.href.split('#')[0];
  function openPost(url, fromHistory, keepFocus) {
    var panel = $('aside.inspector');
    if (!panel || !window.fetch || !window.DOMParser || !history.pushState) { return false; }
    panel.setAttribute('aria-busy', 'true');
    fetch(url, { credentials: 'same-origin' })
      .then(function (response) {
        if (!response.ok || response.redirected) { throw new Error('not the queue'); }
        return response.text();
      })
      .then(function (html) {
        var page = new DOMParser().parseFromString(html, 'text/html');
        var fresh = page.querySelector('aside.inspector');
        if (!fresh) { throw new Error('no panel'); }
        var placed = document.importNode(fresh, true);
        $('aside.inspector').replaceWith(placed);
        var notices = page.querySelector('.notices');     /* a message the page had waiting (after an action) */
        if (notices) {
          var old = $('main .notices');
          if (old) { old.replaceWith(document.importNode(notices, true)); }
          else { $('#main').insertBefore(document.importNode(notices, true), $('#main').firstChild); }
        }
        markChosen(placed.getAttribute('data-post'));
        shown = url.split('#')[0];
        if (!fromHistory) {
          history.pushState({ queuePanel: true }, '', url);
        }
        if (!fromHistory && !keepFocus) {
          var heading = $('#inspector-heading', placed);  /* keyboard and screen reader users land on the post */
          if (heading) { heading.setAttribute('tabindex', '-1'); heading.focus({ preventScroll: true }); }
          var top = placed.getBoundingClientRect().top;
          if (top > window.innerHeight * 0.75 || top < 0) { placed.scrollIntoView({ block: 'start' }); }  /* phones */
        }
      })
      .catch(function () { rememberPlace(); location.href = url; });
    return true;
  }
  /* ---- the queue: filtering, sorting, searching, paging and bulk actions refresh the toolbar and the list the
     same way - one fetch of the address a full page load would use, with the toolbar and list swapped in from it.
     The inspector (if shown) is refreshed too, so it never shows a post the new list disagrees with. ---- */
  function swapQueue(url, opts) {
    opts = opts || {};
    var toolbar = $('#queue-toolbar');
    var list = $('#queue-list');
    if (!toolbar || !list || !window.fetch || !window.DOMParser || !history.pushState) { return false; }
    list.setAttribute('aria-busy', 'true');
    fetch(url, opts.body ? { credentials: 'same-origin', method: 'POST', body: opts.body }
                          : { credentials: 'same-origin' })
      .then(function (response) {
        if (!response.ok) { throw new Error('bad response'); }
        return response.text();
      })
      .then(function (html) {
        var page = new DOMParser().parseFromString(html, 'text/html');
        var freshToolbar = page.querySelector('#queue-toolbar');
        var freshList = page.querySelector('#queue-list');
        if (!freshToolbar || !freshList) { throw new Error('not the queue'); }
        $('#queue-toolbar').replaceWith(document.importNode(freshToolbar, true));
        $('#queue-list').replaceWith(document.importNode(freshList, true));
        var freshInspector = page.querySelector('aside.inspector');
        var oldInspector = $('aside.inspector');
        if (freshInspector && oldInspector) { oldInspector.replaceWith(document.importNode(freshInspector, true)); }
        else if (!freshInspector && oldInspector) { oldInspector.remove(); }
        var notices = page.querySelector('.notices');
        var oldNotices = $('main .notices');
        if (notices) {
          if (oldNotices) { oldNotices.replaceWith(document.importNode(notices, true)); }
          else { $('#main').insertBefore(document.importNode(notices, true), $('#main').firstChild); }
        } else if (oldNotices) { oldNotices.remove(); }
        initBulk();
        var landed = (opts.pushUrl || url).split('#')[0];
        shown = landed;
        if (opts.pushUrl !== null) { history.pushState({ queueList: true }, '', opts.pushUrl || url); }
        if (!opts.fromHistory) {
          var target = $('[data-notice]') || $('.result-line');   /* a flash message wins; otherwise say what shows */
          if (target) { target.focus({ preventScroll: false }); }
        }
      })
      .catch(function () { rememberPlace(); location.href = url; });
    return true;
  }
  document.addEventListener('click', function (event) {
    if (event.defaultPrevented || event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) {
      return;
    }
    var link = event.target.closest('a.card-link, a.row-link');
    if (link) {
      event.preventDefault();
      if (!openPost(link.href, false)) { rememberPlace(); location.href = link.href; }
      return;
    }
    var nav = event.target.closest('a.q-nav');
    if (nav) {
      event.preventDefault();
      if (!swapQueue(nav.href, { pushUrl: nav.href })) { rememberPlace(); location.href = nav.href; }
    }
  });
  document.addEventListener('submit', function (event) {
    var form = event.target;
    if (form.matches('[data-queue-filter]')) {
      var query = new URLSearchParams(new FormData(form)).toString();
      var url = form.getAttribute('action') + (query ? '?' + query : '');
      event.preventDefault();
      if (!swapQueue(url, { pushUrl: url })) { form.submit(); }
    } else if (form.matches('[data-bulk]')) {
      if (!$('#queue-toolbar') || !$('#queue-list') || !window.fetch || !window.DOMParser || !history.pushState) {
        return;                                          /* let the browser submit it the plain way */
      }
      event.preventDefault();
      var data = new FormData(form);
      if (event.submitter && event.submitter.name) { data.append(event.submitter.name, event.submitter.value); }
      swapQueue(form.getAttribute('action'), { body: data, pushUrl: null });   /* the address doesn't change */
    }
  });
  window.addEventListener('popstate', function () {
    var here = location.href.split('#')[0];
    if (here === shown) { return; }
    if ($('#queue-list')) { swapQueue(here, { pushUrl: null, fromHistory: true }); }
    else if ($('aside.inspector')) { openPost(here, true); }
  });
  try {
    var saved = JSON.parse(sessionStorage.getItem(SCROLL_KEY) || 'null');
    sessionStorage.removeItem(SCROLL_KEY);
    if (saved && saved.path === location.pathname && saved.y > 0) { window.scrollTo(0, saved.y); }
  } catch (e) { /* nothing saved */ }

  /* ---- notices: read first, dismissible, never time out ---- */
  var firstNotice = $('[data-notice]');
  if (firstNotice) { firstNotice.focus(); }
  document.addEventListener('click', function (event) {
    var button = event.target.closest('[data-dismiss]');
    if (!button) { return; }
    var notice = button.closest('[data-notice]');
    if (notice) {
      notice.remove();
      var main = document.getElementById('main');
      if (main) { main.focus(); }
    }
  });

  /* ---- dialogs (native <dialog>: focus trap + Esc come for free) ---- */
  document.addEventListener('click', function (event) {
    var opener = event.target.closest('[data-open-dialog]');
    if (opener) {
      var dialog = document.getElementById(opener.getAttribute('data-open-dialog'));
      if (dialog && dialog.showModal) { event.preventDefault(); dialog.showModal(); }
      return;
    }
    var closer = event.target.closest('[data-close-dialog]');
    if (closer) {
      var owner = closer.closest('dialog');
      if (owner) { owner.close(); }
      return;
    }
    if (event.target.tagName === 'DIALOG') { event.target.close(); } /* click on the backdrop */
  });
  var autoOpen = $('dialog[data-open-on-load]');
  if (autoOpen && autoOpen.showModal) { autoOpen.showModal(); }

  /* ---- confirmation before consequential actions ---- */
  var confirmDialog = document.getElementById('confirm-dialog');
  document.addEventListener('click', function (event) {
    var button = event.target.closest('[data-confirm]');
    if (!button || !confirmDialog || !confirmDialog.showModal) { return; }
    event.preventDefault();
    $('#confirm-message').textContent = button.getAttribute('data-confirm');
    var ok = $('#confirm-ok');
    ok.textContent = button.getAttribute('data-confirm-label') || 'Confirm';
    confirmDialog._submitter = button;
    confirmDialog.showModal();
  });
  if (confirmDialog) {
    confirmDialog.addEventListener('close', function () {
      var button = confirmDialog._submitter;
      var accepted = confirmDialog.returnValue === 'ok';
      confirmDialog.returnValue = '';
      confirmDialog._submitter = null;
      if (accepted && button) {
        if (button.form) { button.form.requestSubmit(button); } else { button.click(); }
      }
    });
  }

  /* ---- add-post dialog: show only the fields that belong to the chosen type ---- */
  var typeRadios = $$('input[name="type"][data-type-radio]');
  function showType(type) {
    $$('[data-type-group]').forEach(function (group) {
      var on = group.getAttribute('data-type-group').split(' ').indexOf(type) !== -1;
      group.hidden = !on;
      $$('input, textarea, select', group).forEach(function (el) {
        el.disabled = !on;
        if (el.hasAttribute('data-required')) { el.required = on; }
      });
    });
  }
  typeRadios.forEach(function (radio) {
    radio.addEventListener('change', function () { showType(radio.value); });
  });
  var chosen = typeRadios.filter(function (r) { return r.checked; })[0];
  if (chosen) { showType(chosen.value); }

  /* ---- bulk selection. swapQueue (above) calls this again after the list is swapped in: it's fresh DOM, so
     needs its own listeners again - re-running is cheap and always correct, unlike patching old listeners onto it. ---- */
  function initBulk() {
    var bulkBar = $('[data-bulk-bar]');
    if (!bulkBar) { return; }
    var boxes = $$('.card-select');
    var countEl = $('[data-bulk-count]');
    var live = $('[data-bulk-live]');
    var update = function () {
      var n = boxes.filter(function (b) { return b.checked; }).length;
      bulkBar.setAttribute('data-empty', n ? 'false' : 'true');
      countEl.textContent = n ? n + ' selected' : 'Select posts to change several at once';
      if (live) { live.textContent = n ? n + ' selected' : ''; }
    };
    boxes.forEach(function (b) { b.addEventListener('change', update); });
    var all = $('[data-select-all]');
    if (all) {
      all.addEventListener('click', function () {
        var everyChecked = boxes.every(function (b) { return b.checked; });
        boxes.forEach(function (b) { b.checked = !everyChecked; });
        update();
      });
    }
    update();
  }
  initBulk();

  /* ---- schedule page: select all / none in the list ---- */
  $$('[data-check-all]').forEach(function (button) {
    button.addEventListener('click', function () {
      var boxes = $$('input[type="checkbox"][name="ids"]', button.closest('form'));
      var everyChecked = boxes.every(function (b) { return b.checked; });
      boxes.forEach(function (b) { b.checked = !everyChecked; });
    });
  });

  /* ---- character counters (Instagram allows 2,200) ---- */
  function textOf(id) { var el = document.getElementById(id); return el ? el.value : ''; }
  $$('[data-counter-for]').forEach(function (counter) {
    var field = document.getElementById(counter.getAttribute('data-counter-for'));
    var max = parseInt(counter.getAttribute('data-max'), 10);
    if (!field) { return; }
    var refresh = function () {
      var n = field.value.length;
      counter.textContent = n.toLocaleString() + ' / ' + max.toLocaleString() + (n > max ? ' - over the limit' : '');
      counter.setAttribute('data-over', n > max ? 'true' : 'false');
    };
    field.addEventListener('input', refresh);
    refresh();
  });
  var total = $('[data-caption-total]');
  if (total) {
    var ids = total.getAttribute('data-caption-total').split(' ');
    var max = parseInt(total.getAttribute('data-max'), 10);
    var refreshTotal = function () {
      var tags = textOf(ids[2]).split(',').map(function (t) { return t.trim().replace(/^#/, ''); })
        .filter(Boolean).map(function (t) { return '#' + t; }).join(' ');
      var text = [textOf(ids[0]), textOf(ids[1]), tags].filter(Boolean).join('\n\n');
      total.textContent = 'Full post text: ' + text.length.toLocaleString() + ' / ' + max.toLocaleString() +
        ' characters' + (text.length > max ? ' - Instagram will shorten it (Facebook keeps all of it)' : '');
      total.setAttribute('data-over', text.length > max ? 'true' : 'false');
    };
    ids.forEach(function (id) {
      var el = document.getElementById(id);
      if (el) { el.addEventListener('input', refreshTotal); }
    });
    refreshTotal();
  }

  /* ---- copy to clipboard ---- */
  document.addEventListener('click', function (event) {
    var button = event.target.closest('[data-copy]');
    if (!button) { return; }
    var source = document.getElementById(button.getAttribute('data-copy'));
    var status = $('[data-copy-status]');
    if (!source || !navigator.clipboard) { return; }
    var text = source.value !== undefined && source.tagName !== 'DIV' ? source.value : source.textContent;
    navigator.clipboard.writeText(text).then(
      function () { if (status) { status.textContent = 'Copied to clipboard'; } },
      function () { if (status) { status.textContent = 'Could not copy'; } }
    );
  });

  /* ---- copy a poster as an image, to paste straight into a WhatsApp chat ---- */
  document.addEventListener('click', function (event) {
    var button = event.target.closest('[data-copy-image]');
    if (!button) { return; }
    var status = $('[data-copy-status]');
    var say = function (text) { if (status) { status.textContent = text; } };
    if (!navigator.clipboard || !navigator.clipboard.write || typeof ClipboardItem === 'undefined') {
      say('This browser cannot copy images. Use Download instead.');
      return;
    }
    fetch(button.getAttribute('data-copy-image'), { credentials: 'same-origin' })
      .then(function (response) {
        if (!response.ok) { throw new Error('poster not found'); }
        return response.blob();
      })
      .then(function (blob) { return navigator.clipboard.write([new ClipboardItem({ 'image/png': blob })]); })
      .then(
        function () { say('Poster copied. Paste it into WhatsApp with Cmd or Ctrl + V.'); },
        function () { say('Could not copy the image. Use Download instead.'); }
      );
  });

  /* ---- WhatsApp link: keep the QR code fresh, and reload once the connection state changes ---- */
  var linkPanel = $('[data-wa-live]');
  if (linkPanel) {
    var shownState = linkPanel.getAttribute('data-state');
    var checks = 0;
    var check = function () {
      fetch(linkPanel.getAttribute('data-wa-live'), { credentials: 'same-origin', headers: { Accept: 'application/json' } })
        .then(function (response) { return response.ok ? response.json() : Promise.reject(new Error('status')); })
        .then(function (status) {
          if (status.state !== shownState) { window.location.reload(); return; }
          var qr = $('[data-wa-qr]', linkPanel);
          if (qr && status.qr) { qr.src = status.qr; }
          if (++checks < 90) { window.setTimeout(check, 3000); }
        })
        .catch(function () { if (++checks < 90) { window.setTimeout(check, 6000); } });
    };
    window.setTimeout(check, 3000);
  }

  /* ---- keyboard shortcuts (single keys; can be switched off in Settings). "?" lists them all. ---- */
  var keysDialog = $('[data-keys-dialog]');
  if (keysDialog && prefs().shortcuts === 'off') { $('[data-keys-off]', keysDialog).hidden = false; }
  var goWaiting = false;
  var goTimer = null;
  function stepPost(delta) {
    /* The Queue opens the post beside the list (focus stays on the card, so j j j keeps going); other lists move. */
    var posts = $$('a.card-link, a.row-link');
    var opens = posts.length > 0;
    if (!opens) { posts = $$('a.search-title, a.plan-post, .pchip > a, a.lead-link'); }
    if (!posts.length) { return; }
    var here = posts.indexOf(document.activeElement);
    if (here < 0) { here = posts.findIndex(function (a) { return a.getAttribute('aria-current') === 'true'; }); }
    var next = posts[here < 0 ? (delta > 0 ? 0 : posts.length - 1) : Math.min(posts.length - 1, Math.max(0, here + delta))];
    next.focus();
    if (opens && next.getAttribute('aria-current') !== 'true' && !openPost(next.href, false, true)) {
      location.href = next.href;
    }
  }
  document.addEventListener('keydown', function (event) {
    if (prefs().shortcuts === 'off' || event.ctrlKey || event.metaKey || event.altKey) { return; }
    if (event.target.closest && event.target.closest('input, textarea, select, [contenteditable], dialog[open]')) { return; }
    if (goWaiting) {                                     /* "g" then a letter: go to that tab */
      goWaiting = false;
      var row = keysDialog && /^[a-z]$/.test(event.key) && $('[data-go="' + event.key + '"]', keysDialog);
      if (row) { event.preventDefault(); location.href = row.getAttribute('data-href'); }
      return;
    }
    if (event.key === '?' && keysDialog) {
      event.preventDefault();
      keysDialog.showModal();
    } else if (event.key === '/') {
      var search = $('[data-search]') || $('[data-header-search]');
      if (search) { event.preventDefault(); search.focus(); }
    } else if (event.key === 'n') {
      var add = $('[data-open-dialog="add-dialog"]');
      if (add) { event.preventDefault(); add.click(); }
    } else if (event.key === 'j' || event.key === 'k') {
      event.preventDefault();
      stepPost(event.key === 'j' ? 1 : -1);
    } else if (event.key === 'g') {
      goWaiting = true;
      window.clearTimeout(goTimer);
      goTimer = window.setTimeout(function () { goWaiting = false; }, 1500);
    }
  });

  /* ---- design page: apply layout/colour/font picks immediately (announced beside the controls) ---- */
  var instantForm = $('[data-instant-form]');
  if (instantForm) {
    $$('input[data-instant]', instantForm).forEach(function (radio) {
      radio.addEventListener('change', function () {
        if (prefs().instant !== 'off') { instantForm.requestSubmit($('[data-update-button]', instantForm)); }
      });
    });
  }

  /* ---- design page picker: the pictures follow the choices, and "Surprise me" tries a ready-made look ---- */
  var lookBase = $('[data-look-base]');
  if (instantForm && lookBase) {
    var chosen = function (name) {
      var input = $('input[name="' + name + '"]:checked', instantForm) || $('input[type="hidden"][name="' + name + '"]', instantForm);
      return input ? input.value : '';
    };
    var redraw = function () {                        /* only needed when a pick doesn't redraw the page itself */
      if (prefs().instant !== 'off') { return; }
      $$('img[data-look-kind]', lookBase).forEach(function (img) {
        var now = { template: chosen('template'), theme: chosen('theme'), font: chosen('font') };
        now[img.getAttribute('data-look-kind')] = img.getAttribute('data-look-value');
        img.src = lookBase.getAttribute('data-look-base').replace('__t__', now.template).replace('__h__', now.theme)
          .replace('__f__', now.font);
      });
    };
    $$('input[type="radio"]', lookBase).forEach(function (radio) { radio.addEventListener('change', redraw); });
    var surprise = $('[data-surprise]', lookBase);
    if (surprise) {
      surprise.hidden = false;
      surprise.addEventListener('click', function () {
        var others = $$('[data-look-pick]:not(.is-current)', lookBase);
        if (others.length) { others[Math.floor(Math.random() * others.length)].click(); }
      });
    }
  }

  /* ---- sign-in page: show or hide the password, and a Caps Lock warning; the preview's form does nothing ---- */
  $$('[data-toggle-password]').forEach(function (button) {
    var input = document.getElementById(button.getAttribute('data-toggle-password'));
    if (!input) { return; }
    button.addEventListener('click', function () {
      var reveal = input.type === 'password';
      input.type = reveal ? 'text' : 'password';
      button.textContent = reveal ? 'Hide' : 'Show';
      button.setAttribute('aria-label', reveal ? 'Hide password' : 'Show password');
    });
    var caps = $('[data-caps]', input.closest('.field') || document);
    if (caps) {
      var check = function (event) {
        if (event.getModifierState) { caps.hidden = !event.getModifierState('CapsLock'); }
      };
      input.addEventListener('keydown', check);
      input.addEventListener('keyup', check);
      input.addEventListener('blur', function () { caps.hidden = true; });
    }
  });
  $$('[data-preview-form]').forEach(function (form) {
    form.addEventListener('submit', function (event) { event.preventDefault(); });
  });

  /* ---- header: one-click light/dark switch ---- */
  var themeToggle = $('[data-toggle-theme]');
  if (themeToggle && window.spPrefs) {
    var effectiveTheme = function () {
      var chosen = window.spPrefs.read().theme;
      if (chosen === 'light' || chosen === 'dark') { return chosen; }
      return window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
    };
    var paintToggle = function () {
      var dark = effectiveTheme() === 'dark';
      themeToggle.setAttribute('aria-label', dark ? 'Switch to light theme' : 'Switch to dark theme');
      themeToggle.querySelector('use').setAttribute('href', dark ? '#i-sun' : '#i-moon');
    };
    themeToggle.addEventListener('click', function () {
      var current = window.spPrefs.read();
      current.theme = effectiveTheme() === 'dark' ? 'light' : 'dark';
      window.spPrefs.write(current);
      window.spPrefs.apply(current);
      paintToggle();
    });
    paintToggle();
  }

  /* ---- settings: preferences apply as you choose them ---- */
  var prefInputs = $$('[data-pref]');
  if (prefInputs.length && window.spPrefs) {
    var status = $('[data-pref-status]');
    var sync = function () {
      var current = window.spPrefs.read();
      prefInputs.forEach(function (input) { input.checked = input.value === current[input.getAttribute('data-pref')]; });
    };
    sync();
    prefInputs.forEach(function (input) {
      input.addEventListener('change', function () {
        var current = window.spPrefs.read();
        current[input.getAttribute('data-pref')] = input.value;
        window.spPrefs.write(current);
        window.spPrefs.apply(current);
        if (status) { status.textContent = 'Preference saved'; }
      });
    });
    var reset = $('[data-reset-prefs]');
    if (reset) {
      reset.addEventListener('click', function () {
        window.spPrefs.write(window.spPrefs.defaults);
        window.spPrefs.apply(window.spPrefs.defaults);
        sync();
        if (status) { status.textContent = 'Preferences reset to defaults'; }
      });
    }
  }

  /* ---- slow actions: the button says it's working, a note says what is happening, a second click is ignored ---- */
  var busyStatus = $('[data-busy-status]');
  var busyToast = $('[data-busy-toast]');
  document.addEventListener('click', function (event) {
    if (event.target.closest('button.is-busy')) { event.preventDefault(); event.stopImmediatePropagation(); }
  }, true);
  document.addEventListener('submit', function (event) {
    var form = event.target;
    if (event.defaultPrevented || (form.getAttribute('method') || '').toLowerCase() !== 'post') { return; }
    /* Already on its way: don't send it twice. The poster editor may re-send with newer picks; the last one wins. */
    if (form.hasAttribute('data-submitting') && !form.hasAttribute('data-instant-form')) { event.preventDefault(); return; }
    form.setAttribute('data-submitting', '');
    var button = event.submitter;
    if (!button || !button.hasAttribute('data-busy')) { return; }
    var note = button.getAttribute('data-busy-note') || button.getAttribute('data-busy');
    if (!button.classList.contains('is-busy')) {
      /* The button keeps its name and value (a disabled one would drop them from the form); only its face changes. */
      button.setAttribute('data-idle-html', button.innerHTML);
      button.innerHTML = '<svg class="icon" aria-hidden="true" focusable="false"><use href="#i-loader"></use></svg>';
      button.appendChild(document.createTextNode(button.getAttribute('data-busy')));
      button.setAttribute('aria-disabled', 'true');
      button.classList.add('is-busy');
    }
    form.setAttribute('aria-busy', 'true');
    if (busyStatus) { busyStatus.textContent = note; }
    if (busyToast) { $('span', busyToast).textContent = note; busyToast.hidden = false; }
  });
  window.addEventListener('pageshow', function (event) {
    if (!event.persisted) { return; }      /* back to a page the browser kept: it is not working on anything now */
    $$('form[data-submitting]').forEach(function (form) {
      form.removeAttribute('data-submitting');
      form.removeAttribute('aria-busy');
    });
    $$('button.is-busy').forEach(function (button) {
      button.innerHTML = button.getAttribute('data-idle-html');
      button.removeAttribute('aria-disabled');
      button.classList.remove('is-busy');
    });
    if (busyStatus) { busyStatus.textContent = ''; }
    if (busyToast) { busyToast.hidden = true; }
  });

  /* ---- background jobs (web/job_pages.py): a slow button starts a job and the page comes straight back. Each job
     still going has a note at the top of the page (or, on its own page, a panel with its log), kept up to date here.
     Once it is done the page reloads, to show the result and what changed - unless that would lose something: text
     being typed, an open dialog, or a page that came from a form (reloading it would send the form again). Then the
     note says it is done and the person refreshes when ready. ---- */
  var editing = false;
  document.addEventListener('input', function (event) {
    if (event.target.closest && event.target.closest('form')) { editing = true; }
  });
  function canReload() {
    if (editing || document.body.hasAttribute('data-from-post') || $('dialog[open]')) { return false; }
    var active = document.activeElement;
    return !(active && active.matches &&
             active.matches('input:not([type="hidden"]):not([type="checkbox"]):not([type="radio"]), textarea, select, [contenteditable]'));
  }
  function iconEl(name) {
    var svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('class', 'icon');
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
    var use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
    use.setAttribute('href', '#i-' + name);
    svg.appendChild(use);
    return svg;
  }
  function watchJob(box) {
    var url = box.getAttribute('data-job');
    var onItsPage = box.getAttribute('data-job-follow') === '0';
    var since = parseInt(box.getAttribute('data-job-since') || '0', 10);
    var log = $('[data-job-log]', box);
    var state = $('[data-job-state]', box);
    var began = Date.now();
    var failures = 0;
    var label = '';
    var ask = function (query) {
      return fetch(url + query, { credentials: 'same-origin', headers: { Accept: 'application/json' } });
    };
    /* In a note the job's name is already there in bold; on its own page the sentence names it. */
    var say = function (text) {
      var full = onItsPage ? (label || 'This job') + ' ' + text + '.' : text;
      if (state && state.textContent !== full) { state.textContent = full; }
    };
    var finish = function (status) {
      var leave = status.redirect && !onItsPage ? status.redirect : null;
      if (canReload()) {
        if (leave) { location.href = leave; } else { location.reload(); }
        return;
      }
      /* Shown here instead of after a reload, so it needn't come back as a message on the next page. */
      ask('?seen=1').catch(function () { /* it will simply show again on the next page */ });
      var error = status.level === 'error';
      var notice = document.createElement('div');
      notice.className = 'notice notice-' + (error ? 'error' : 'success');
      notice.setAttribute('role', error ? 'alert' : 'status');
      notice.setAttribute('tabindex', '-1');
      var body = document.createElement('div');
      body.className = 'notice-body';
      body.textContent = status.message;
      var again = document.createElement('button');
      again.type = 'button';
      again.className = 'btn btn-sm';
      again.textContent = 'Refresh to see the changes';
      again.addEventListener('click', function () {
        /* A page that came from a form can't simply be reloaded: the job's own page has the result. */
        if (leave) { location.href = leave; }
        else if (document.body.hasAttribute('data-from-post')) { location.href = status.url; }
        else { location.reload(); }
      });
      notice.appendChild(iconEl(error ? 'alert' : 'check-circle'));
      notice.appendChild(body);
      notice.appendChild(again);
      box.replaceWith(notice);
    };
    var tick = function () {
      ask('?since=' + since)
        .then(function (response) {
          if (response.status === 404) { throw new Error('gone'); }
          if (!response.ok) { throw new Error('status ' + response.status); }
          return response.json();
        })
        .then(function (status) {
          failures = 0;
          label = status.label;
          if (status.active) { say(status.state_text); }
          var last = $('[data-job-last]', box);
          if (last && status.last) { last.textContent = status.last; }
          var took = $('[data-job-took]', box);
          if (took && status.took) { took.textContent = status.took; }
          if (log && status.lines.length) {
            var atEnd = log.scrollTop + log.clientHeight >= log.scrollHeight - 8;
            log.appendChild(document.createTextNode((log.textContent ? '\n' : '') + status.lines.join('\n')));
            if (atEnd) { log.scrollTop = log.scrollHeight; }
          }
          since = status.total;
          if (!status.active) { finish(status); return; }
          var age = Date.now() - began;                       /* check often at first, then less */
          window.setTimeout(tick, age < 20000 ? 1000 : age < 120000 ? 2000 : 5000);
        })
        .catch(function (error) {
          if (error && error.message === 'gone') {             /* no longer on record: the page will drop it */
            if (canReload()) { location.reload(); } else { say('is no longer on record: refresh the page'); }
            return;
          }
          failures += 1;
          if (failures >= 5) { say("can't be checked: the dashboard isn't answering. Refresh the page to try again"); return; }
          window.setTimeout(tick, Math.min(15000, 2000 * failures));
        });
    };
    window.setTimeout(tick, 1000);
  }
  $$('[data-job]').forEach(watchJob);

  /* ---- post preview: fold a long caption where the feed does, behind a "See more" that works ---- */
  $$('[data-fold]').forEach(function (box) {
    var rest = $$('[data-more-rest]', box);
    var at = $('[data-more-at]', box);
    if (!rest.length || !at) { return; }
    rest.forEach(function (el) { el.hidden = true; });
    var dots = document.createElement('span');
    dots.textContent = '\u2026 ';
    var more = document.createElement('button');
    more.type = 'button';
    more.className = 'pv-more';
    more.textContent = box.getAttribute('data-fold');
    more.setAttribute('aria-expanded', 'false');
    var inside = $('[data-more-rest]', at);          /* the fold falls inside this line: the button goes before */
    at.insertBefore(dots, inside);
    at.insertBefore(more, inside);
    more.addEventListener('click', function () {
      rest.forEach(function (el) { el.hidden = false; });
      dots.remove();
      more.remove();
      rest[0].setAttribute('tabindex', '-1');           /* carry on reading where the text was cut */
      rest[0].focus();
    });
  });

  /* ---- move a post to another day (Calendar, Home): drag it onto the day, or use its Move button, which opens a
     small dialog for the day and time (keyboard, screen reader, phone). Dropping keeps the post's time of day. ---- */
  var moveDialog = $('[data-move-dialog]');
  if (moveDialog) {
    var moveForm = $('[data-move-form]', moveDialog);
    var moveBack = $('[data-move-back]', moveDialog);
    var dragged = null;
    var urlFor = function (attr, id) { return moveDialog.getAttribute(attr).replace('__ID__', encodeURIComponent(id)); };
    var prepare = function (post, day, time, via) {
      moveForm.action = urlFor('data-move-url', post.getAttribute('data-move-id'));
      $('#move-date', moveForm).value = day;
      $('#move-time', moveForm).value = time;
      $('[data-move-via]', moveForm).value = via;
    };
    document.addEventListener('click', function (event) {
      var button = event.target.closest('[data-move-open]');
      var post = button && button.closest('[data-move-id]');
      if (!post) { return; }
      prepare(post, post.getAttribute('data-move-date'), post.getAttribute('data-move-time'), 'dialog');
      $('[data-move-post]', moveDialog).textContent = post.getAttribute('data-move-title');
      moveBack.hidden = post.getAttribute('data-move-own') !== '1';
      moveBack.setAttribute('formaction', urlFor('data-back-url', post.getAttribute('data-move-id')));
      moveDialog.showModal();
      $('#move-date', moveForm).focus();
    });
    $$('[draggable="true"][data-move-id]').forEach(function (post) {
      post.addEventListener('dragstart', function (event) {
        dragged = post;
        post.classList.add('is-dragging');
        event.dataTransfer.effectAllowed = 'move';
        event.dataTransfer.setData('text/plain', post.getAttribute('data-move-title'));
      });
      post.addEventListener('dragend', function () {
        post.classList.remove('is-dragging');
        dragged = null;
        $$('.is-drop-target').forEach(function (day) { day.classList.remove('is-drop-target'); });
      });
    });
    $$('[data-drop-date]').forEach(function (day) {
      day.addEventListener('dragover', function (event) {
        if (!dragged) { return; }
        event.preventDefault();
        event.dataTransfer.dropEffect = 'move';
        day.classList.add('is-drop-target');
      });
      day.addEventListener('dragleave', function (event) {
        if (!day.contains(event.relatedTarget)) { day.classList.remove('is-drop-target'); }
      });
      day.addEventListener('drop', function (event) {
        event.preventDefault();
        day.classList.remove('is-drop-target');
        var post = dragged;
        if (!post || day.getAttribute('data-drop-date') === post.getAttribute('data-move-date')) { return; }
        prepare(post, day.getAttribute('data-drop-date'), post.getAttribute('data-move-time'), 'drag');
        moveForm.requestSubmit($('[data-move-submit]', moveForm));
      });
    });
  }

  /* ---- quick replies (a lead's page, the Facebook inbox): pick a reply and a language, change anything, then open
     it in WhatsApp with the text ready or copy it. Choosing another reply or language replaces the text. ---- */
  $$('[data-replies]').forEach(function (box) {
    var text = $('[data-reply-text]', box);
    var open = $('[data-reply-open]', box);
    var log = $('[data-reply-log-text]', box);
    var phone = (box.getAttribute('data-phone') || '').replace(/\D/g, '');
    var sync = function () {
      if (open) { open.href = 'https://wa.me/' + phone + (text.value ? '?text=' + encodeURIComponent(text.value) : ''); }
      if (log) { log.value = ('Sent on WhatsApp:\n' + text.value).slice(0, 1000); }
    };
    var fill = function () {
      var language = ($('[data-reply-lang]:checked', box) || {}).value || 'en';
      var chosen = $('[data-reply-pick]:checked', box);
      if (!chosen) { return; }
      text.value = chosen.getAttribute('data-' + language);
      if (language === 'ar') { text.setAttribute('lang', 'ar'); } else { text.removeAttribute('lang'); }
      sync();
    };
    $$('[data-reply-lang], [data-reply-pick]', box).forEach(function (input) { input.addEventListener('change', fill); });
    text.addEventListener('input', sync);
    sync();
  });

  /* ---- tab rows that don't fit (phones): show the current tab, and fade an edge while more tabs are past it ---- */
  $$('.ptabs, .psub').forEach(function (nav) {
    function edge() {
      nav.classList.toggle('more-left', nav.scrollLeft > 2);
      nav.classList.toggle('more-right', nav.scrollLeft + nav.clientWidth < nav.scrollWidth - 2);
    }
    var current = $('[aria-current]', nav);
    if (current) {
      var over = current.getBoundingClientRect().right - nav.getBoundingClientRect().right;
      if (over > 0) { nav.scrollLeft += over + 24; }
    }
    edge();
    nav.addEventListener('scroll', edge, { passive: true });
    window.addEventListener('resize', edge);
  });
})();
