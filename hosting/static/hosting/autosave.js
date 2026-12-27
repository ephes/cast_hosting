/* Wagtail 8.1 saves a new page by itself while somebody writes. Whoever clicks "Publish" or "Save draft" before that
   is done would create the page a second time and only get the error that its slug is taken, again and again.
   So the click waits for the answer: from then on the form belongs to the page that is there. */
(() => {
  let saving = false;
  let waiting = null;

  document.addEventListener('w-autosave:save', (event) => {
    saving = !event.defaultPrevented;
  });

  document.addEventListener(
    'submit',
    (event) => {
      if (!saving || !event.target.matches('[data-edit-form]')) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      waiting = { form: event.target, button: event.submitter };
    },
    true,
  );

  const goOn = () => {
    saving = false;
    if (!waiting) return;
    const { form, button } = waiting;
    waiting = null;
    // The button shows that it works by being disabled, and a disabled one would not say whether to publish.
    if (button) button.disabled = false;
    form.requestSubmit(button);
  };
  document.addEventListener('w-autosave:success', goOn);
  document.addEventListener('w-autosave:error', goOn);
})();
