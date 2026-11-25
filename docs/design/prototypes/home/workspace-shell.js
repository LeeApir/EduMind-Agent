const workspaceNavigation = [
  ['home', '学习首页', 'M3 5h8a3 3 0 0 1 3 3v12a3 3 0 0 0-3-3H3zm18 0h-4a3 3 0 0 0-3 3v12a3 3 0 0 1 3-3h4z'],
  ['graph', '图谱与路径', 'M9 7h6m-8 2v6m10-6v6m-8 2h6M5 5h4v4H5zm10 0h4v4h-4zM5 15h4v4H5zm10 0h4v4h-4z'],
  ['profile', '画像与掌握度', 'M22 12a10 10 0 1 0-20 0 10 10 0 0 0 20 0zm-4 0a6 6 0 1 0-12 0 6 6 0 0 0 12 0z'],
  ['records', '学习记录', 'M21 12a9 9 0 1 0-18 0 9 9 0 0 0 18 0zm-9-6v6l3 2'],
  ['catalog', '签核课程目录', 'M5 3h14v18H5zm3 5h8m-8 4h8m-8 4h5'],
  ['legacy', '原学习入口', 'M14 3h7v7m0-7-9 9m8 1v7H4V4h7'],
];
const workspaceSettings = [
  ['settings', '模型设置', 'M4 7h16M4 17h16M8 4v6m8 4v6'],
  ['preferences', '档位与数据去向', 'M4 6h16M4 12h16m-16 6h11M8 4v4m8 2v4m-5 2v4'],
];

function mountWorkspaceSidebar(sidebar, { homeUrl, dynamic }) {
  const brand = '<span class="workspace-brand-mark" aria-hidden="true">启</span><span>启智学伴<small>EduMind</small></span>';
  const navigation = (links, title) => `<nav aria-label="${title === '设置' ? title : '主导航'}">
    <div class="workspace-nav-title">${title}</div>
    <ul class="workspace-navigation">${links.map(([id, label, icon]) => `<li><a data-workspace-page="${id}"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="${icon}"/></svg>${label}</a></li>`).join('')}</ul>
  </nav>`;
  const main = workspaceNavigation.filter(([id]) => id !== 'legacy' || dynamic);
  sidebar.innerHTML = `<a class="workspace-brand">${brand}</a>
    ${navigation(main, '我的学习空间')}
    <div class="workspace-settings">${navigation(workspaceSettings, '设置')}</div>`;

  const preview = new URL('../phase-1.5-learning/index.html?from=home', location.href);
  if (dynamic) preview.searchParams.set('mode', 'dynamic');
  sidebar.querySelector('.workspace-brand').href = homeUrl;
  const links = [...sidebar.querySelectorAll('[data-workspace-page]')];
  for (const link of links) {
    const page = link.dataset.workspacePage;
    preview.hash = page === 'legacy' ? 'home' : page;
    link.href = page === 'home' ? homeUrl : preview.href;
  }
  sidebar.hidden = false;
  return page => {
    for (const link of links) {
      if (link.dataset.workspacePage === page) link.setAttribute('aria-current', 'page');
      else link.removeAttribute('aria-current');
    }
  };
}
