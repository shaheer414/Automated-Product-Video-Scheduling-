// Direct-to-R2 uploads: 1) ask server for a presigned URL, 2) PUT the file to R2, 3) tell server it's done.
const list = document.getElementById('upload-list');

document.getElementById('files').addEventListener('change', async e => {
  for (const file of e.target.files) await uploadOne(file);
  e.target.value = '';
  if (list.querySelector('.ok')) setTimeout(() => location.reload(), 600);
});

async function uploadOne(file) {
  const row = document.createElement('div');
  row.className = 'up';
  row.innerHTML = `<span>${file.name.replace(/</g, '&lt;')}</span><progress max="100" value="0"></progress><em>starting…</em>`;
  list.appendChild(row);
  const bar = row.querySelector('progress'), msg = row.querySelector('em');
  const fail = t => { msg.textContent = '✗ ' + t; msg.style.color = 'var(--bad)'; };
  try {
    const r = await fetch(`/api/projects/${window.PROJECT_ID}/presign`, {
      method: 'POST',
      headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrf()},
      body: JSON.stringify({filename: file.name, content_type: file.type, size: file.size}),
    });
    const j = await r.json();
    if (!r.ok) return fail(j.error || 'rejected');

    await new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open('PUT', j.upload_url);
      xhr.setRequestHeader('Content-Type', file.type);
      xhr.upload.onprogress = ev => { if (ev.lengthComputable) { bar.value = ev.loaded / ev.total * 100; msg.textContent = Math.round(bar.value) + '%'; } };
      xhr.onload = () => xhr.status < 300 ? resolve() : reject(new Error('storage error ' + xhr.status));
      xhr.onerror = () => reject(new Error('network/CORS error'));
      xhr.send(file);
    });

    const c = await fetch(`/api/assets/${j.asset_id}/complete`, {method: 'POST', headers: {'X-CSRF-Token': csrf()}});
    if (!c.ok) return fail((await c.json()).error || 'verification failed');
    msg.textContent = '✓ done'; msg.className = 'ok';
  } catch (err) { fail(err.message); }
}
