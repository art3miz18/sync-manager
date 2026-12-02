export type Direction = 'push' | 'pull';
export type Mode = Direction | 'both';
export type FileEntry = { sha: string; size: number };
export type Manifest = { files: Record<string, FileEntry>; folders: string[]; blocked: string[] };
export type Project = { id: string; label: string; folder?: string };
export type Mapping = { id: string; label: string };
export type Device = { device: string; role: 'browser' | 'peer'; label: string; expires: number };
export type Profile = Pick<Device, 'device' | 'label'> & {
  role: 'owner' | 'browser'; node: string; peerConfigured: boolean; peerLabel: string | null;
  ignore: string[]; maxBytes: number; maxFiles: number; maxEntries: number; retention: number;
};
export type Share = FileEntry & { id: string; name: string; created: number };
export type Snapshot = FileEntry & { id: string; created: number };
export type Row = {
  path: string; local: string | null; peer: string | null;
  status: Direction | 'equal' | 'blocked' | 'conflict' | 'skip';
  choices: Direction[]; note: string;
};
export type Action = Row & { seq: number; action: Direction | 'equal' };
export type Preview = { id: string; rows: Row[] };
export type Job = { id: string; state: string; created: number; project: string; target: string };
export type JobDetail = Job & { rows: (Row & { result: string; detail: string })[] };

export const query = (path: string) => '?path=' + encodeURIComponent(path);
export const errorText = (error: unknown) => error instanceof Error ? error.message : String(error);

export class Api {
  constructor(readonly token = '') {}

  async request(path: string, init: RequestInit = {}) {
    const headers = new Headers(init.headers);
    if (this.token) headers.set('Authorization', 'Bearer ' + this.token);
    const response = await fetch('/api' + path, { ...init, headers, cache: 'no-store' });
    if (!response.ok) {
      const error = await response.json().catch(() => null);
      throw new Error(typeof error?.detail === 'string' ? error.detail :
        Array.isArray(error?.detail) ? (error.detail[0]?.msg || 'Invalid request.') :
        `Request failed (${response.status}).`);
    }
    return response;
  }

  async json<T>(path: string, value?: unknown): Promise<T> {
    const init = value === undefined ? {} : {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(value),
    };
    return (await this.request(path, init)).json();
  }

  async binary(path: string) {
    return (await this.request(path)).blob();
  }

  async put(path: string, content: Blob, wanted?: string, expected?: string | null) {
    const headers = new Headers({ 'Content-Type': 'application/octet-stream' });
    if (wanted !== undefined) headers.set('X-Content-SHA256', wanted);
    if (expected !== undefined) headers.set('X-Expected-SHA256', expected ?? '-');
    return (await this.request(path, { method: 'PUT', body: content, headers })).json();
  }
}

export async function hash(blob: Blob) {
  if (!globalThis.crypto?.subtle) throw new Error('Open sync-manager at localhost or a trusted HTTPS address to verify files.');
  const value = await crypto.subtle.digest('SHA-256', await blob.arrayBuffer());
  return Array.from(new Uint8Array(value), byte => byte.toString(16).padStart(2, '0')).join('');
}

export async function verify(blob: Blob, expected: string) {
  if (await hash(blob) !== expected) throw new Error('File changed after preview or failed SHA-256 verification. Scan again.');
}

export function saveDownload(blob: Blob, name: string) {
  const url = URL.createObjectURL(blob);
  const link = Object.assign(document.createElement('a'), { href: url, download: name });
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 30_000);
}
