// The side menu slides over the page on a small screen. While it is open the page behind
// cannot be reached, Escape closes it, and focus goes back to the button that opened it.
(function () {
  var toggle = document.getElementById('sidebar-drawer');
  if (!toggle) return;
  var menu = document.getElementById('sidebar');
  var opener = document.querySelector('[data-menu-open]');
  var closer = document.querySelector('[data-menu-close]');
  var behind = document.querySelectorAll('.drawer-content, a[href="#main"]');

  // The menu stays hidden for part of its slide, and a hidden button cannot take focus.
  function focusInside() {
    closer.focus();
    if (toggle.checked && !menu.contains(document.activeElement)) setTimeout(focusInside, 50);
  }

  function show(open) {
    toggle.checked = open;
    behind.forEach(function (part) { part.inert = open; });
    opener.setAttribute('aria-expanded', open);
    if (open) {
      menu.setAttribute('role', 'dialog');
      menu.setAttribute('aria-modal', 'true');
      menu.setAttribute('aria-label', 'Menu');
      focusInside();
    } else {
      ['role', 'aria-modal', 'aria-label'].forEach(function (name) { menu.removeAttribute(name); });
      opener.focus();
    }
  }

  opener.addEventListener('click', function () { show(true); });
  closer.addEventListener('click', function () { show(false); });
  // A tap on the dimmed page is a label for the checkbox.
  toggle.addEventListener('change', function () { show(toggle.checked); });
  document.addEventListener('keydown', function (event) {
    if (event.key === 'Escape' && toggle.checked && !document.querySelector('dialog[open]')) show(false);
  });
  // Wide enough for the menu to sit beside the page.
  matchMedia('(width >= 64rem)').addEventListener('change', function (event) {
    if (event.matches && toggle.checked) show(false);
  });
})();
