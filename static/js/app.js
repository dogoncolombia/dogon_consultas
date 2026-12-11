document.addEventListener('DOMContentLoaded', () => {
  for (const form of document.forms) {
    const controls = Array.from(form.elements);
    const confirmations = controls.filter(control => control.type === 'checkbox' && control.required);
    if (confirmations.length === 0) continue;

    const submitButtons = controls.filter(control => control.type === 'submit' && !control.disabled);
    const updateSubmit = () => {
      const blocked = confirmations.some(checkbox => !checkbox.disabled && !checkbox.checked);
      submitButtons.forEach(button => { button.disabled = blocked; });
    };

    confirmations.forEach(checkbox => checkbox.addEventListener('change', updateSubmit));
    form.addEventListener('reset', () => requestAnimationFrame(updateSubmit));
    window.addEventListener('pageshow', updateSubmit);
    updateSubmit();
  }

  document.querySelectorAll('[data-password-toggle]').forEach(button => {
    const field = document.getElementById(button.getAttribute('aria-controls'));
    if (!field) return;
    button.hidden = false;
    button.addEventListener('click', () => {
      const show = field.type === 'password';
      field.type = show ? 'text' : 'password';
      const action = show ? 'Ocultar' : 'Mostrar';
      button.textContent = action;
      button.setAttribute('aria-label', `${action} ${button.dataset.passwordToggle}`);
    });
  });

  document.querySelectorAll('[data-copy-text]').forEach(button => {
    const source = document.getElementById(button.dataset.copyText);
    const feedback = document.getElementById(button.dataset.copyFeedback);
    if (!source || !feedback) return;

    button.hidden = false;
    button.addEventListener('click', async () => {
      let copied;
      try {
        await navigator.clipboard.writeText(source.textContent.trim());
        copied = true;
      } catch {
        const selection = window.getSelection();
        const range = document.createRange();
        range.selectNodeContents(source);
        selection.removeAllRanges();
        selection.addRange(range);
        copied = document.execCommand('copy');
        if (copied) selection.removeAllRanges();
      }
      feedback.textContent = copied ? 'Mensaje copiado correctamente.' : 'Copia el mensaje seleccionado.';
      feedback.classList.add('show');
    });
  });

  const replayChat = document.getElementById('replay-help-chat');
  const chat = document.getElementById('help-chat-demo');
  if (replayChat && chat && typeof Element.prototype.animate === 'function') {
    const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
    replayChat.hidden = false;
    replayChat.addEventListener('click', () => {
      if (reducedMotion.matches) return;
      chat.querySelectorAll('.help-chat-bubble').forEach((message, turn) => {
        message.getAnimations().forEach(animation => animation.cancel());
        message.animate([
          { opacity: 0, transform: 'translateY(8px)' },
          { opacity: 1, transform: 'translateY(0)' },
        ], { duration: 360, delay: turn * 780, easing: 'ease-out', fill: 'backwards' });
      });
    });
  }

  const alerts = document.querySelectorAll('.alert');
  alerts.forEach((alert) => {
    setTimeout(() => {
      const bsAlert = bootstrap.Alert.getOrCreateInstance(alert);
      bsAlert.close();
    }, 5000);
  });

  const draftBody = document.getElementById('pqrsf-draft-body');
  const copyDraft = document.getElementById('pqrsf-copy-draft');
  if (draftBody && copyDraft) {
    const copyStatus = document.getElementById('pqrsf-copy-status');
    copyDraft.classList.remove('d-none');
    copyDraft.addEventListener('click', async () => {
      try {
        await navigator.clipboard.writeText(draftBody.value);
        copyStatus.textContent = 'Mensaje copiado.';
      } catch {
        draftBody.focus();
        draftBody.select();
        copyStatus.textContent = 'Copia el texto seleccionado y pégalo en tu correo.';
      }
    });
  }
});
