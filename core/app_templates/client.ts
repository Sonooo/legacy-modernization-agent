export type Row = Record<string, string | number | boolean> & { _id: string };

export async function request(path: string, method = 'GET', body?: Record<string, unknown>) {
  const base = process.env.NEXT_PUBLIC_API_URL || 'http://127.0.0.1:8000/api';
  const response = await fetch(base + '/' + path, {
    method, cache: 'no-store', headers: { 'Content-Type': 'application/json' },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!response.ok) throw new Error('Request failed (' + response.status + '). Check the API and data.');
  return response.json();
}
