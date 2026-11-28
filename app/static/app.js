// Shared helpers: CSRF header for fetch, local-time rendering, timezone, confirm dialogs.
const csrf = () => document.querySelector('meta[name=csrf]').content;

document.querySelectorAll('time.local').forEach(t => {
  const d = new Date(t.getAttribute('datetime'));
  if (!isNaN(d)) t.textContent = d.toLocaleString([], {dateStyle: 'medium', timeStyle: 'short'});
});

const tz = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
document.querySelectorAll('input.tz').forEach(i => i.value = tz);

const pad = n => String(n).padStart(2, '0');
const toLocalInput = d => `${d.getFullYear()}-${pad(d.getMonth()+1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
document.querySelectorAll('input.future').forEach(i => {
  i.min = toLocalInput(new Date(Date.now() + 60000));
  if (i.dataset.utc) i.value = toLocalInput(new Date(i.dataset.utc));
});

document.querySelectorAll('form[data-confirm]').forEach(f =>
  f.addEventListener('submit', e => { if (!confirm(f.dataset.confirm)) e.preventDefault(); }));
