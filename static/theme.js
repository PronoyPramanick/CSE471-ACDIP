(() => {
  const key = 'suraksha-theme';
  const saved = localStorage.getItem(key);
  const preferred = window.matchMedia('(prefers-color-scheme: dark)').matches;
  const setTheme = (theme) => {
    document.documentElement.dataset.theme = theme;
    localStorage.setItem(key, theme);
    const button = document.querySelector('.theme-toggle');
    if (button) {
      button.textContent = theme === 'dark' ? 'Light mode' : 'Dark mode';
      button.setAttribute('aria-pressed', String(theme === 'dark'));
    }
  };
  setTheme(saved || (preferred ? 'dark' : 'light'));

  const hasDashboardLink = Array.from(document.querySelectorAll('a[href]')).some((link) => {
    try { return new URL(link.href, window.location.href).pathname === '/dashboard'; }
    catch { return false; }
  });
  if (!hasDashboardLink) {
    const dashboard = document.createElement('a');
    dashboard.href = '/dashboard';
    dashboard.className = 'dashboard-shortcut';
    dashboard.textContent = 'Dashboard';
    dashboard.setAttribute('aria-label', 'Go to dashboard');
    document.body.append(dashboard);
  }

  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'theme-toggle';
  button.setAttribute('aria-label', 'Toggle dark mode');
  button.addEventListener('click', () => setTheme(
    document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark'
  ));
  document.body.append(button);
  setTheme(document.documentElement.dataset.theme);

  const script = document.currentScript;
  if (script?.dataset.authenticated === 'true') {
    const header = document.querySelector(
      '.feature-dashboard-header, .dashboard-header, nav.top, .person-hero'
    );
    document.querySelectorAll('form[action$="/logout"]').forEach((form) => form.remove());
    document.querySelectorAll('.feature-dashboard-account').forEach((account) => account.remove());
    document.querySelectorAll('.dashboard-account').forEach((account) => {
      account.querySelectorAll('span').forEach((span) => span.remove());
      if (!account.children.length) account.remove();
    });
    const account = document.createElement('div');
    account.className = `global-account-bar${header ? ' is-inline' : ''}`;
    const identity = document.createElement('strong');
    const role = script.dataset.accountRole || 'Citizen';
    identity.textContent = `SURAKSHA ${role.charAt(0).toUpperCase()}${role.slice(1)}`;
    const form = document.createElement('form');
    form.method = 'post';
    form.action = script.dataset.logoutUrl || '/logout';
    form.className = 'global-logout-form';
    const logout = document.createElement('button');
    logout.type = 'submit';
    logout.className = 'global-logout-button';
    logout.textContent = 'Log out';
    form.append(logout);
    account.append(identity, form);
    (header || document.body).append(account);
  }
})();
