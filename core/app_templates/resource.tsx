'use client';

import { FormEvent, useEffect, useState } from 'react';
import { request, Row } from './client';

type Field = { type: string; required: boolean; maxlength: number; trim: boolean; unique: boolean; default?: string | number | boolean };
type Props = { name: string; path: string; fields: Record<string, Field> };
const label = (s: string) => s.replace(/([A-Z])/g, ' $1').replace(/_/g, ' ');

export function Resource({ name, path, fields }: Props) {
  const [rows, setRows] = useState<Row[]>([]);
  const [editing, edit] = useState<Row | null>(null);
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState('');
  async function load() {
    setBusy(true);
    setError('');
    try { setRows(await request(path)); }
    catch (e) { setError(String(e)); }
    finally { setBusy(false); }
  }
  useEffect(() => { void load(); }, [path]);

  async function mutate(method: string, id?: string, data?: Record<string, unknown>) {
    setBusy(true);
    try {
      await request(path + (id ? '/' + encodeURIComponent(id) : ''), method, data);
      edit(null);
      await load();
      return true;
    } catch (e) { setError(String(e)); setBusy(false); return false; }
  }
  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const values: Record<string, unknown> = {};
    for (const [key, field] of Object.entries(fields)) {
      const value = data.get(key);
      if (field.type === 'Boolean') values[key] = data.has(key);
      else if (value !== '') values[key] = field.type === 'Number' ? Number(value) : value;
    }
    if (await mutate(editing ? 'PUT' : 'POST', editing?._id, values)) form.reset();
  }
  return <main>
    <header><div><small>WORKSPACE / {path.toUpperCase()}</small><h1>{label(name)} records</h1></div>
      <button disabled={busy} onClick={load}>Refresh</button></header>
    {error && <p role="alert">{error}</p>}
    <div className="grid">
      <section><h2>Directory · {rows.length}</h2>
        {!rows.length && <p>{busy ? 'Loading…' : 'No records yet.'}</p>}
        {rows.map(row => <article key={row._id}>
          <dl>{Object.keys(fields).map(k => <div key={k}><dt>{label(k)}</dt><dd>{String(row[k] ?? '—')}</dd></div>)}</dl>
          <button disabled={busy} onClick={() => edit(row)}>Edit</button>
          <button className="danger" disabled={busy} onClick={() => {
            if (confirm('Delete this record?')) void mutate('DELETE', row._id);
          }}>Delete</button>
        </article>)}
      </section>
      <form key={editing?._id || 'new'} onSubmit={save}>
        <h2>{editing ? 'Edit' : 'New'} {label(name).toLowerCase()}</h2>
        {Object.entries(fields).map(([k, field]) => <label key={k}>{label(k)}
          {field.type === 'Boolean' ? <input type="checkbox" name={k} defaultChecked={Boolean(editing?.[k] ?? field.default)}/> :
          <input name={k} type={field.type === 'Number' ? 'number' : 'text'} step="any"
            maxLength={field.maxlength} required={field.required} defaultValue={String(editing?.[k] ?? field.default ?? '')}/>}
        </label>)}
        <button className="primary" disabled={busy}>Save record</button>
        {editing && <button type="button" onClick={() => edit(null)}>Cancel</button>}
      </form>
    </div>
  </main>;
}
