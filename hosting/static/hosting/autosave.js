/* A click on "Publish" or "Save draft" waits for two things:
   - The text editor hands its text to the form 250 ms after the last key. Whoever saves faster, with the keyboard
     for example, would lose what was typed last, also on the screen, because the page loads again.
   - Wagtail 8.1 saves a new page by itself while somebody writes. A click before that is done would create the page a
     second time and only get the error that its slug is taken, again and again. Afterwards the form belongs to the
     page that is there. */
(() => {
  let saving = false;
  let typing = false;
  let waiting = null;
  let goingOn = false;

  document.addEventListener('w-autosave:save', (event) => {
    saving = !event.defaultPrevented;
  });

  document.addEventListener(
    'submit',
    (event) => {
      if (goingOn || !event.target.matches('[data-edit-form]')) return;
      const first = !waiting;
      if (first) typing = event.target.querySelector('.Draftail-Editor') !== null;
      if (!saving && !typing) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      waiting = { form: event.target, button: event.submitter };
      if (first && typing) {
        setTimeout(() => {
          typing = false;
          goOn();
        }, 300);
      }
    },
    true,
  );

  const goOn = () => {
    if (saving || typing || !waiting) return;
    const { form, button } = waiting;
    waiting = null;
    // The button shows that it works by being disabled, and a disabled one would not say whether to publish.
    const disabled = button?.disabled;
    if (button) button.disabled = false;
    goingOn = true;
    form.requestSubmit(button);
    goingOn = false;
    // The form is on its way: another click must not send it again.
    if (button) button.disabled = disabled;
  };
  const saved = () => {
    saving = false;
    goOn();
  };
  document.addEventListener('w-autosave:success', saved);
  document.addEventListener('w-autosave:error', saved);
})();
