import { Api, hash, query, verify } from './api';
import type { Manifest, Profile, Snapshot } from './api';

interface DirectoryHandle extends FileSystemDirectoryHandle {
  values(): AsyncIterable<DirectoryHandle | FileSystemFileHandle>;
  queryPermission(options: { mode: 'readwrite' }): Promise<PermissionState>;
  requestPermission(options: { mode: 'readwrite' }): Promise<PermissionState>;
}

type PickerWindow = Window & { showDirectoryPicker?: (options: { mode: 'readwrite' }) => Promise<DirectoryHandle> };
const picker = (window as PickerWindow).showDirectoryPicker;
export const supportsFolders = window.isSecureContext && typeof picker === 'function';
export function pickFolder() {
  if (!supportsFolders || !picker) throw new Error('Folder access requires trusted HTTPS and a supported browser with permission.');
  return picker.call(window, { mode: 'readwrite' });
}

export interface Endpoint {
  scan(): Promise<Manifest>;
  read(path: string): Promise<Blob>;
  write(path: string, blob: Blob, expected: string | null, wanted: string): Promise<void>;
  versions(path: string): Promise<Snapshot[]>;
  version(path: string, id: string): Promise<Blob>;
}

export class ServerEndpoint implements Endpoint {
  constructor(private readonly api: Api, private readonly prefix: string) {}
  scan() { return this.api.json<Manifest>(this.prefix + '/manifest'); }
  read(path: string) { return this.api.binary(this.prefix + '/file' + query(path)); }
  async write(path: string, blob: Blob, expected: string | null, wanted: string) {
    const result = await this.api.put(this.prefix + '/file' + query(path), blob, wanted, expected);
    if (result.sha !== wanted) throw new Error('Destination did not confirm the verified hash.');
  }
  versions(path: string) { return this.api.json<Snapshot[]>(this.prefix + '/versions' + query(path)); }
  version(path: string, id: string) { return this.api.binary(this.prefix + '/versions/' + id + query(path)); }
}

const fileAccess = { mode: 'readwrite' } as const;

function mappingDatabase() {
  return new Promise<IDBDatabase>((resolve, reject) => {
    const request = indexedDB.open('sync-manager-folders', 1);
    request.onupgradeneeded = () => request.result.createObjectStore('handles');
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}
export async function folderHandle(id: string, handle?: DirectoryHandle): Promise<DirectoryHandle | undefined> {
  const db = await mappingDatabase();
  try {
    return await new Promise((resolve, reject) => {
      const transaction = db.transaction('handles', handle ? 'readwrite' : 'readonly');
      const store = transaction.objectStore('handles');
      const request = handle ? store.put(handle, id) : store.get(id);
      transaction.oncomplete = () => resolve(handle ?? request.result);
      transaction.onabort = () => reject(transaction.error || request.error);
      transaction.onerror = () => reject(transaction.error || request.error);
    });
  } finally {
    db.close();
  }
}

export function allowFolder(handle: DirectoryHandle) {
  return handle.requestPermission(fileAccess);
}

const utf8 = new TextEncoder();
function safePath(path: string) {
  const names = path.split('/');
  if (utf8.encode(path).length > 1024 || names.length > 32 || names.some(name =>
    !name || utf8.encode(name).length > 255 || /[ .]$/.test(name) ||
    /[\u0000-\u001f\u007f-\u009f<>:"\\|?*]/.test(name) ||
    /^(con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])(\.|$)/i.test(name))) return null;
  return names;
}

function caseKey(name: string) {
  return name.normalize('NFC').toUpperCase().toLowerCase().replace(/[ .]+$/, '');
}

function absent(error: unknown) {
  return error instanceof DOMException && error.name === 'NotFoundError';
}

export class BrowserEndpoint implements Endpoint {
  private readonly ignored: RegExp[];
  private readonly versionsUrl: string;

  constructor(
    private readonly api: Api,
    mapping: string,
    private readonly root: DirectoryHandle,
    private readonly profile: Profile,
  ) {
    this.versionsUrl = '/browser/snapshots/' + mapping;
    this.ignored = profile.ignore.map(glob => new RegExp(
      '^' + glob.split('*').map(part => part.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('.*') + '$', 'i',
    ));
  }

  private excluded(name: string) { return this.ignored.some(rule => rule.test(name)); }

  private async checkCase(dir: DirectoryHandle, name: string) {
    for await (const entry of dir.values()) {
      if (entry.name !== name && caseKey(entry.name) === caseKey(name)) {
        throw new Error('A Windows filename collision was detected.');
      }
    }
  }

  private async locate(path: string, create: boolean) {
    const names = safePath(path);
    if (!names || names.some(name => this.excluded(name))) throw new Error('Path is invalid or excluded.');
    const name = names.pop()!;
    let directory = this.root;
    for (const part of names) {
      await this.checkCase(directory, part);
      directory = await directory.getDirectoryHandle(part, { create }) as DirectoryHandle;
    }
    await this.checkCase(directory, name);
    return { directory, name };
  }

  private async checkPermission() {
    if (await this.root.queryPermission(fileAccess) !== 'granted') {
      throw new Error('Grant access to the Windows folder before scanning or syncing.');
    }
  }

  async scan() {
    await this.checkPermission();
    const files: Manifest['files'] = Object.create(null);
    const folders: string[] = [];
    const blocked: string[] = [];
    let count = 0, fileCount = 0;
    const walk = async (directory: DirectoryHandle, prefix: string) => {
      for await (const entry of directory.values()) {
        if (++count > this.profile.maxEntries) throw new Error('Project has too many directory entries.');
        const path = prefix + entry.name;
        if (!safePath(path)) continue;
        if (this.excluded(entry.name)) {
          blocked.push(path);
        } else if (entry.kind === 'directory') {
          folders.push(path);
          await walk(entry, path + '/');
        } else {
          const file = await entry.getFile();
          if (file.size > this.profile.maxBytes) {
            blocked.push(path);
          } else {
            if (++fileCount > this.profile.maxFiles) throw new Error('Project exceeds the file count limit.');
            files[path] = { sha: await hash(file), size: file.size };
          }
        }
      }
    };
    await walk(this.root, '');
    return { files, folders, blocked };
  }

  async read(path: string) {
    await this.checkPermission();
    const { directory, name } = await this.locate(path, false);
    const handle = await directory.getFileHandle(name);
    const file = await handle.getFile();
    if (file.size > this.profile.maxBytes) throw new Error('File exceeds the transfer size limit.');
    return file;
  }

  async write(path: string, blob: Blob, expected: string | null, wanted: string) {
    await this.checkPermission();
    if (blob.size > this.profile.maxBytes) throw new Error('File exceeds the transfer size limit.');
    await verify(blob, wanted);
    const { directory, name } = await this.locate(path, expected === null);
    let handle: FileSystemFileHandle | undefined;
    try {
      handle = await directory.getFileHandle(name);
    } catch (error) {
      if (!absent(error)) throw error;
    }
    if (expected === null ? Boolean(handle) : !handle) {
      throw new Error('Destination changed after preview. Scan again.');
    }
    if (handle && expected !== null) {
      const current = await handle.getFile();
      if (current.size > this.profile.maxBytes) throw new Error('Destination now exceeds the transfer size limit.');
      await verify(current, expected);
      await this.api.put(this.versionsUrl + query(path), current, expected);
    }
    const target = handle ?? await directory.getFileHandle(name, { create: true });
    type ExclusiveHandle = FileSystemFileHandle & {
      createWritable(options: { mode: 'exclusive'; keepExistingData: boolean }): Promise<FileSystemWritableFileStream>;
    };
    const stream = await (target as ExclusiveHandle).createWritable({ mode: 'exclusive', keepExistingData: false });
    try {
      if (expected !== null) {
        await verify(await target.getFile(), expected);
      } else if ((await target.getFile()).size !== 0) {
        throw new Error('Destination appeared during transfer. Scan again.');
      }
      await stream.write(blob);
      await stream.close();
    } catch (error) {
      await stream.abort().catch(() => {});
      throw error;
    }
    await verify(await target.getFile(), wanted);
  }

  versions(path: string) { return this.api.json<Snapshot[]>(this.versionsUrl + query(path)); }
  version(path: string, id: string) { return this.api.binary(this.versionsUrl + '/' + id + query(path)); }
}
