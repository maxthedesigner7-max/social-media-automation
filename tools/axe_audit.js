/* The accessibility audit page (tools/axe_audit.py serves it at /__audit). Each dashboard page is loaded into a
   hidden frame at a given width, put in a theme, and checked by axe-core; the findings are listed at the end.
   Transitions are switched off in the frame first, with the dashboard's own "reduce motion" setting (a <style> added
   here would be refused by the Content-Security-Policy): otherwise a colour caught halfway through changing theme is
   reported as a contrast failure that no one would ever see. */
(function () {
  'use strict';
  var TAGS = ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa', 'best-practice'];
  var VARIANTS = [
    { name: 'desktop, light', width: 1280, attrs: {} },
    { name: 'desktop, dark', width: 1280, attrs: { theme: 'dark' } },
    { name: 'desktop, high contrast', width: 1280, attrs: { contrast: 'high' } },
    { name: 'desktop, dark high contrast', width: 1280, attrs: { theme: 'dark', contrast: 'high' } },
    { name: 'phone, light', width: 375, attrs: {} },
    { name: 'phone, dark', width: 375, attrs: { theme: 'dark' } }
  ];
  var progress = document.getElementById('progress');
  var report = document.getElementById('report');

  function load(page, width) {
    return fetch(page).then(function (r) { return r.text(); }).then(function (html) {
      var frame = document.createElement('iframe');
      frame.style.cssText = 'position:absolute;left:-20000px;top:0;border:0;height:900px;width:' + width + 'px';
      document.body.appendChild(frame);
      return new Promise(function (resolve) {
        frame.onload = function () { resolve(frame); };
        frame.srcdoc = html.replace('<head>', '<head><base href="' + location.origin + page + '">');
      });
    });
  }

  function audit(page, variant) {
    return load(page, variant.width).then(function (frame) {
      var doc = frame.contentDocument;
      doc.documentElement.setAttribute('data-motion', 'reduce');
      Object.keys(variant.attrs).forEach(function (k) { doc.documentElement.setAttribute('data-' + k, variant.attrs[k]); });
      return new Promise(function (resolve) {
        var s = doc.createElement('script');
        s.src = '/__axe.js';
        s.onload = resolve;
        doc.head.appendChild(s);
      }).then(function () {
        return frame.contentWindow.axe.run(doc, { runOnly: { type: 'tag', values: TAGS } });
      }).then(function (result) {
        frame.remove();
        return result;
      });
    });
  }

  function cell(row, text) { var td = document.createElement('td'); td.textContent = text; row.appendChild(td); }

  function show(found, reviews, checked) {
    report.textContent = '';
    var total = Object.keys(reviews).reduce(function (n, k) { return n + reviews[k].count; }, 0);
    var summary = document.createElement('p');
    summary.textContent = checked + ' page checks. ' + (found.length ? found.length + ' problem(s) to fix.' :
      'No problems found.') + ' ' + total + ' item(s) axe could not decide on its own (usually text over a ' +
      'picture, or partly scrolled out of view): look at those by eye.';
    report.appendChild(summary);
    if (total) {
      var more = document.createElement('details');
      var title = document.createElement('summary');
      title.textContent = 'Items to look at by eye';
      more.appendChild(title);
      var list = document.createElement('ul');
      Object.keys(reviews).sort(function (x, y) { return reviews[y].count - reviews[x].count; }).forEach(function (k) {
        var li = document.createElement('li');
        li.textContent = reviews[k].count + ' \u00d7 ' + k + ' (for example ' + reviews[k].example + ')';
        list.appendChild(li);
      });
      more.appendChild(list);
      report.appendChild(more);
    }
    if (!found.length) { return; }
    var table = document.createElement('table');
    var head = table.createTHead().insertRow();
    ['Page', 'Variant', 'Rule', 'Impact', 'Where', 'Why'].forEach(function (h) {
      var th = document.createElement('th'); th.scope = 'col'; th.textContent = h; head.appendChild(th);
    });
    var body = table.createTBody();
    found.forEach(function (f) {
      var row = body.insertRow();
      [f.page, f.variant, f.rule, f.impact, f.where, f.why].forEach(function (t) { cell(row, t); });
    });
    report.appendChild(table);
  }

  fetch('/__audit/pages.json').then(function (r) { return r.json(); }).then(function (pages) {
    var jobs = [];
    VARIANTS.forEach(function (v) { pages.forEach(function (p) { jobs.push({ page: p, variant: v }); }); });
    var found = [];
    var reviews = {};                       /* "rule: element" -> {count, example} */
    var done = 0;
    return jobs.reduce(function (chain, job) {
      return chain.then(function () {
        progress.textContent = 'Checking ' + job.page + ' (' + job.variant.name + '), ' + (++done) + ' of ' +
          jobs.length + '...';
        return audit(job.page, job.variant).then(function (result) {
          result.incomplete.forEach(function (r) {
            r.nodes.forEach(function (node) {
              var key = r.id + ': ' + node.html.replace(/\s+/g, ' ').slice(0, 90);
              reviews[key] = reviews[key] || { count: 0, example: job.page + ', ' + job.variant.name };
              reviews[key].count += 1;
            });
          });
          result.violations.forEach(function (v) {
            v.nodes.forEach(function (node) {
              var detail = node.any.concat(node.all, node.none)[0];
              found.push({ page: job.page, variant: job.variant.name, rule: v.id, impact: v.impact,
                           where: node.target.join(' '), why: detail ? detail.message : v.help });
            });
          });
        });
      });
    }, Promise.resolve()).then(function () {
      progress.textContent = 'Done.';
      show(found, reviews, jobs.length);
    });
  }).catch(function (e) { progress.textContent = 'The audit stopped: ' + e; });
})();
