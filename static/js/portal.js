(function () {
  var shell = document.querySelector('.ap-shell');
  var toggle = document.querySelector('.ap-nav-toggle');
  if (!shell || !toggle) return;

  function setOpen(open) {
    shell.classList.toggle('nav-open', open);
    toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
    toggle.setAttribute('aria-label', open ? 'Close menu' : 'Open menu');
  }

  toggle.addEventListener('click', function () {
    setOpen(!shell.classList.contains('nav-open'));
  });

  document.querySelectorAll('.ap-nav a').forEach(function (link) {
    link.addEventListener('click', function () { setOpen(false); });
  });

  var account = document.querySelector('.ap-account');
  var accountBtn = account && account.querySelector('.ap-account-btn');
  function setAccount(open) {
    if (!account) return;
    account.classList.toggle('is-open', open);
    accountBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
  }
  if (accountBtn) {
    accountBtn.addEventListener('click', function (e) {
      e.stopPropagation();
      setAccount(!account.classList.contains('is-open'));
    });
    document.addEventListener('click', function (e) {
      if (!account.contains(e.target)) setAccount(false);
    });
  }

  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape') { setOpen(false); setAccount(false); }
  });

  window.addEventListener('resize', function () {
    if (window.matchMedia('(min-width: 1101px)').matches) setOpen(false);
  });
})();
