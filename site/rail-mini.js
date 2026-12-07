(() => {
  if (document.querySelector('.rail')) return;
  const p = location.pathname;
  const forced = document.body.dataset.project || '';
  const active = forced || (p.startsWith('/xsl') ? 'xsl' : 'neb');

  const nebIcon =
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">' +
    '<path d="M12 2.5l8 4.5v9l-8 4.5-8-4.5v-9z"/><path d="M12 2.5v9l8 4.5M12 11.5l-8 4.5"/></svg>';

  const items = [
    ['neb', 'https://argonpool.com/', 'NEB', nebIcon],
    ['xsl', 'https://argonpool.com/xsl/', 'XSL', '℈']
  ];

  const rail = document.createElement('aside');
  rail.className = 'rail';
  rail.setAttribute('aria-label', '项目');
  rail.innerHTML = items.map(([id, href, name, avatar]) =>
    '<a class="proj' + (active === id ? ' on' : '') + '" href="' + href + '" aria-label="' + name + '" title="' + name + '"' +
    (active === id ? ' aria-current="page"' : '') + '>' +
    '<span class="avatar ' + id + '">' + avatar + '</span>' +
    '<span class="tip">' + name + '</span></a>'
  ).join('');

  document.body.prepend(rail);
})();
