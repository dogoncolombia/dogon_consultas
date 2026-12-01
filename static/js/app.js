document.addEventListener('DOMContentLoaded', () => {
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
