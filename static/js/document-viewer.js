// Open an uploaded receipt in the page's own dialog instead of a new tab. A
// link opts in with data-doc-view="pdf" or "image" and data-doc-name. Without JavaScript, or for any other file, the link
// still works and opens the file on its own.
(function () {
  var dialog = document.getElementById('document-dialog');
  if (!dialog || typeof dialog.showModal !== 'function') return;

  var title = dialog.querySelector('[data-doc-title]');
  var body = dialog.querySelector('[data-doc-body]');

  document.addEventListener('click', function (event) {
    var link = event.target.closest && event.target.closest('a[data-doc-view]');
    // Let a modified click (new tab, new window) do what the browser would.
    if (!link || event.metaKey || event.ctrlKey || event.shiftKey || event.button) return;
    event.preventDefault();

    var viewer;
    if (link.dataset.docView === 'pdf') {
      viewer = document.createElement('iframe');
      viewer.style.cssText = 'width:100%;height:100%;border:0;';
    } else {
      viewer = document.createElement('img');
      viewer.style.cssText = 'max-width:100%;margin:0 auto;display:block;';
    }
    viewer.src = link.href;
    viewer.title = link.dataset.docName || 'Document';
    if (viewer.tagName === 'IMG') viewer.alt = viewer.title;

    title.textContent = link.dataset.docName || 'Document';
    body.replaceChildren(viewer);
    dialog.showModal();
  });

  // Drop the file when it closes, so it stops loading and nothing lingers.
  dialog.addEventListener('close', function () { body.replaceChildren(); });

  // Same outside-click handling as the confirm dialog: the overlay is the
  // dialog itself, and a press that starts inside the box does not count.
  var pressedOverlay = false;
  dialog.addEventListener('pointerdown', function (event) { pressedOverlay = event.target === dialog; });
  dialog.addEventListener('click', function (event) {
    if (pressedOverlay && event.target === dialog) dialog.close();
  });
})();
