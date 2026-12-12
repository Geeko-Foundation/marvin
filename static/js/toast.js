// In-app notices. Server-rendered Django messages already sit in the stack;
// this hides the ones marked data-autohide, wires up the dismiss buttons, and
// lets scripts add more with marvinToast(level, text).
(function () {
  var stack = document.querySelector('[data-toast-stack]');
  if (!stack) return;

  function dismiss(toast) { toast.remove(); }

  function arm(toast) {
    var closer = toast.querySelector('[data-toast-close]');
    if (closer) closer.addEventListener('click', function () { dismiss(toast); });
    var delay = parseInt(toast.getAttribute('data-autohide'), 10);
    if (delay > 0) setTimeout(function () { dismiss(toast); }, delay);
  }

  stack.querySelectorAll('.alert').forEach(arm);

  // level: info | success | warning | error. Warnings and errors stay until
  // dismissed, because a notice that vanishes cannot be acted on.
  window.marvinToast = function (level, text) {
    var toast = document.createElement('div');
    toast.className = 'alert alert-' + level + ' shadow-lg';
    toast.setAttribute('role', level === 'error' ? 'alert' : 'status');
    if (level === 'info' || level === 'success') toast.setAttribute('data-autohide', '6000');
    var span = document.createElement('span');
    span.textContent = text;            // textContent: never markup
    var close = document.createElement('button');
    close.type = 'button';
    close.className = 'btn btn-ghost btn-xs';
    close.setAttribute('data-toast-close', '');
    close.setAttribute('aria-label', 'Dismiss');
    close.textContent = '✕';
    toast.append(span, close);
    stack.appendChild(toast);
    arm(toast);
    return toast;
  };

  // A server response can ask for one through htmx's HX-Trigger header.
  document.body.addEventListener('marvin-toast', function (event) {
    window.marvinToast(event.detail.level, event.detail.text);
  });
})();
