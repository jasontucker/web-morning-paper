const api = async (method, url, body) => {
  const form = body instanceof FormData;
  const r = await fetch(url, { method, headers: form || !body ? {} : { 'Content-Type': 'application/json' }, body: form ? body : body && JSON.stringify(body) });
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(d.error || 'That didn’t work');
  return d;
};
const say = (form, text) => { const m = form.querySelector('.msg'); if (m) m.textContent = text; };
const on = (sel, ev, fn) => document.querySelectorAll(sel).forEach(el => el.addEventListener(ev, fn));

on('.votes button', 'click', async e => {
  const b = e.currentTarget, box = b.parentElement;
  const vote = b.getAttribute('aria-pressed') === 'true' ? 0 : Number(b.dataset.v);
  try { await api('POST', '/api/vote', { id: box.dataset.id, vote }); } catch { return; }
  box.querySelectorAll('button').forEach(x => x.setAttribute('aria-pressed', String(Number(x.dataset.v) === vote)));
});
on('#pin', 'click', async e => {
  const b = e.currentTarget, next = b.getAttribute('aria-pressed') !== 'true';
  await api('POST', '/api/pin', { id: b.dataset.id, on: next });
  b.setAttribute('aria-pressed', String(next)); b.textContent = next ? 'Unpin' : 'Pin';
});
on('#addform', 'submit', async e => {
  e.preventDefault(); const f = e.currentTarget, t = f.querySelector('textarea');
  try { const d = await api('POST', '/api/queue', { text: t.value }); t.value = ''; say(f, `${d.added} added to the next edition`); } catch (x) { say(f, x.message); }
});
on('#set', 'submit', async e => {
  e.preventDefault(); const f = e.currentTarget, v = n => f.elements[n].value, lines = n => v(n).split('\n').map(s => s.trim()).filter(Boolean);
  const weights = {}; f.querySelectorAll('[data-w]').forEach(i => { weights[i.dataset.w] = Number(i.value); });
  const topics = lines('topics').map(l => { const i = l.indexOf(':'); return i < 0 ? { name: l, keywords: [] } : { name: l.slice(0, i), keywords: l.slice(i + 1).split(',') }; });
  try {
    await api('PUT', '/api/settings', { paper_title: v('paper_title'), paper_tagline: v('paper_tagline'), stories: Number(v('stories')), max_age_days: Number(v('max_age_days')), outlet_max: Number(v('outlet_max')), favorite_max: Number(v('favorite_max')), avoid_faces: f.elements.avoid_faces.checked, weights, topics, muted: lines('muted') });
    say(f, 'Saved');
  } catch (x) { say(f, x.message); }
});
on('.imp', 'submit', async e => {
  e.preventDefault(); const f = e.currentTarget; say(f, 'Reading…');
  try { say(f, (await api('POST', `/api/import/${f.dataset.what}`, new FormData(f))).message); } catch (x) { say(f, x.message); }
});
on('#feed', 'submit', async e => {
  e.preventDefault(); const f = e.currentTarget; say(f, 'Checking…');
  try { const d = await api('POST', '/api/feeds', Object.fromEntries(new FormData(f))); f.reset(); say(f, d.warning ? `Added, but it failed: ${d.warning}` : 'Added'); } catch (x) { say(f, x.message); }
});
on('.feeds .on', 'change', e => api('PUT', `/api/feeds/${e.target.closest('li').dataset.id}`, { enabled: e.target.checked }));
on('.feeds .fav', 'change', e => api('PUT', `/api/feeds/${e.target.closest('li').dataset.id}`, { favorite: e.target.checked }));
on('.feeds .del', 'click', async e => { const b = e.currentTarget, li = b.closest('li'); if (b.dataset.sure) { await api('DELETE', `/api/feeds/${li.dataset.id}`); li.remove(); } else { b.dataset.sure = 1; b.textContent = 'Really remove?'; } });
on('#rebuild', 'click', async e => {
  const box = e.currentTarget.parentElement, log = document.getElementById('log');
  try { await api('POST', '/api/rebuild', {}); } catch (x) { return say(box, x.message); }
  log.hidden = false; say(box, 'Building…');
  const tick = async () => { const d = await api('GET', '/api/run'); log.textContent = d.log; if (d.status === 'running') setTimeout(tick, 2000); else say(box, d.status === 'ok' ? 'Done. Open the front page to read it.' : 'Failed'); };
  setTimeout(tick, 1000);
});

const today = document.getElementById('today');
if (today) fetch('/panel/today').then(r => (r.ok ? r.text() : '')).then(t => { if (t.trim()) { today.innerHTML = t; today.hidden = false; } }).catch(() => {});
