(() => {
  const menu = document.querySelector('header .page-switch');
  const toggle = menu.querySelector('summary');
  const nav = document.createElement('nav');
  nav.setAttribute('aria-label', toggle.textContent);

  for (const [href, label] of [
    ['/', '互动课堂'],
    ['/embodied', '楚灵具身智控台'],
    ['/hardware', '数字孪生调试台'],
    ['/settings', '大模型设置'],
  ]) {
    const link = document.createElement('a');
    link.href = href;
    link.textContent = label;
    if (href === menu.dataset.page) {
      link.setAttribute('aria-current', 'page');
      link.addEventListener('click', event => {
        event.preventDefault();
        menu.open = false;
        toggle.focus();
      });
    }
    nav.append(link);
  }
  menu.append(nav);

  document.addEventListener('click', event => {
    if (!menu.contains(event.target)) menu.open = false;
  });
  menu.addEventListener('focusout', event => {
    if (event.relatedTarget && !menu.contains(event.relatedTarget)) menu.open = false;
  });
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && menu.open) {
      menu.open = false;
      toggle.focus();
    }
  });
})();
