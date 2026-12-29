// Opens the phone's own window for sending something, with WhatsApp and all the others. Few computers have one.
(() => {
  if (window.shareIsReady || !navigator.share) return;
  window.shareIsReady = true;
  document.querySelectorAll("[data-share]").forEach((button) => {
    button.hidden = false;
    button.addEventListener("click", () => {
      navigator.share({ url: button.dataset.share }).catch(() => {}); // closed without sending
    });
  });
})();
