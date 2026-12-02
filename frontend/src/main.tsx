import { useEffect, useMemo, useRef, useState } from 'react';
import type { FormEvent, ReactNode } from 'react';
import { createRoot } from 'react-dom/client';
import { Api, errorText, hash, saveDownload, verify } from './api';
import type { Device, Direction, Job, JobDetail, Manifest, Mapping, Mode, Preview, Profile, Project, Share, Snapshot } from './api';
import { allowFolder, BrowserEndpoint, folderHandle, pickFolder, ServerEndpoint, supportsFolders } from './endpoints';
import type { Endpoint } from './endpoints';
import { runTransfer } from './transfer';
import './style.css';

const credentialKey = 'sync-manager-session';
type Notice = { message: string; error?: boolean };
type Notify = (notice: Notice) => void;
const timestamp = (seconds: number) => new Date(seconds * 1000).toLocaleString();
const size = (bytes: number) => bytes < 1024 ? bytes + ' B' :
  bytes < 1024 ** 2 ? (bytes / 1024).toFixed(1) + ' KiB' : (bytes / 1024 ** 2).toFixed(1) + ' MiB';
const input = (form: HTMLFormElement, name: string) => String(new FormData(form).get(name) || '');
const errorNotice = (notify: Notify, error: unknown) => notify({ message: errorText(error), error: true });

function useTask(notify: Notify) {
  const [busy, setBusy] = useState(false);
  const active = useRef(false);
  const task = async (action: () => Promise<void>) => {
    if (active.current) return;
    active.current = true;
    setBusy(true);
    try { await action(); }
    catch (error) { errorNotice(notify, error); }
    finally { active.current = false; setBusy(false); }
  };
  return { busy, task };
}

function Brand() {
  return <div className="brand"><span className="mark" aria-hidden="true">⇄</span><strong>sync-manager</strong></div>;
}

function SignIn({ enter, notice, notify }: { enter: (token: string) => Promise<void>; notice: Notice | null; notify: Notify }) {
  const [pairing, setPairing] = useState(false);
  const { busy, task } = useTask(notify);
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = event.currentTarget;
    const api = new Api();
    void task(async () => {
      const value = pairing ? { code: input(form, 'code').trim(), label: input(form, 'label'), role: 'browser' } :
        { password: input(form, 'password') };
      const result = await api.json<{ token: string; role: string }>(pairing ? '/pair' : '/login', value);
      if (result.role === 'peer') throw new Error('Use a browser pairing code for this device.');
      await enter(result.token);
    });
  };
  return <main className="entry">
    <section className="signin panel">
      <Brand />
      <h1>{pairing ? 'Pair this browser' : 'Sign in'}</h1>
      <p className="muted">{pairing ? 'Enter the one-time browser code from the host’s Devices page.' : 'Open your file transfer and project sync workspace.'}</p>
      {notice && <p role="alert" className="notice error">{notice.message}</p>}
      <form onSubmit={submit}>
        {pairing ? <>
          <label>Device name<input name="label" placeholder="Windows laptop" required maxLength={80} /></label>
          <label>Pairing code<input name="code" autoComplete="one-time-code" required /></label>
        </> : <label>Owner password<input name="password" type="password" autoComplete="current-password" required /></label>}
        <button className="primary" disabled={busy}>{pairing ? 'Pair browser' : 'Sign in'}</button>
      </form>
      <button className="link-button" onClick={() => { notify({ message: '' }); setPairing(!pairing); }} disabled={busy}>
        {pairing ? 'Sign in as owner' : 'Pair with a code'}
      </button>
    </section>
  </main>;
}

function Transfers({ api, profile, notify }: { api: Api; profile: Profile; notify: Notify }) {
  const [files, setFiles] = useState<Share[]>([]);
  const [ready, setReady] = useState(false);
  const { busy, task } = useTask(notify);
  const refresh = async () => { setFiles(await api.json<Share[]>('/shares')); setReady(true); };
  useEffect(() => { void task(refresh); }, [api]);
  return <>
    <header className="page-head"><div><h1>File transfer</h1><p>Upload a file here and download it from another paired device.</p></div>
      <button onClick={() => void task(refresh)} disabled={busy}>Refresh</button></header>
    <section className="panel pad">
      <h2>Upload files</h2>
      <form className="inline upload" onSubmit={event => {
        event.preventDefault();
        const form = event.currentTarget;
        const picked = Array.from((form.elements.namedItem('files') as HTMLInputElement).files || []);
        void task(async () => {
          try {
            for (const file of picked) {
              if (file.size > profile.maxBytes) throw new Error(`${file.name} exceeds ${size(profile.maxBytes)}.`);
              await api.put('/shares?name=' + encodeURIComponent(file.name), file,
                crypto.subtle ? await hash(file) : undefined);
            }
            form.reset();
            notify({ message: `Uploaded ${picked.length} ${picked.length === 1 ? 'file' : 'files'}.` });
          } finally {
            await refresh();
          }
        });
      }}>
        <input aria-label="Files to upload" type="file" name="files" multiple required />
        <button className="primary" disabled={busy}>Upload</button>
      </form>
      <p className="muted small">Up to {size(profile.maxBytes)} per file.</p>
    </section>
    <section className="panel pad">
      <h2>Shared files</h2>
      {!files.length ? <p className="muted">{ready ? 'Uploaded files will appear here.' : 'Loading files…'}</p> :
        <div className="scroll"><table><thead><tr><th>File</th><th>Size</th><th>Uploaded</th><th /></tr></thead><tbody>
          {files.map(file => <tr key={file.id}><td>{file.name}</td><td>{size(file.size)}</td><td>{timestamp(file.created)}</td>
            <td><button disabled={busy} onClick={() => void task(async () => {
              const blob = await api.binary('/shares/' + file.id);
              if (crypto.subtle) await verify(blob, file.sha);
              saveDownload(blob, file.name);
            })}>Download</button></td></tr>)}
        </tbody></table></div>}
    </section>
  </>;
}

function Devices({ api, profile, reload, notify }: { api: Api; profile: Profile; reload: () => Promise<void>; notify: Notify }) {
  const [devices, setDevices] = useState<Device[]>([]);
  const [invite, setInvite] = useState<{ role: 'browser' | 'peer'; code: string; expires: number } | null>(null);
  const { busy, task } = useTask(notify);
  const refresh = async () => { setDevices(await api.json<Device[]>('/devices')); };
  useEffect(() => { void task(refresh); }, [api]);
  const makeInvite = (role: 'browser' | 'peer') => void task(async () => {
    const result = await api.json<{ code: string; expires: number }>('/invites', { role });
    setInvite({ ...result, role });
  });
  return <>
    <header className="page-head"><div><h1>Devices</h1><p>Pair a Windows browser or a second Docker installation.</p></div>
      <button onClick={() => void task(refresh)} disabled={busy}>Refresh</button></header>
    <div className="two">
      <section className="panel pad"><h2>Pair a device with this server</h2>
        <p className="muted">Generate a one-time code and enter it on the device you want to connect.</p>
        <div className="inline"><button className="primary" onClick={() => makeInvite('browser')} disabled={busy}>Browser code</button>
          <button onClick={() => makeInvite('peer')} disabled={busy}>Docker peer code</button></div>
        {invite && <div className="code-box"><label>{invite.role === 'browser' ? 'Browser' : 'Docker peer'} code
          <input readOnly value={invite.code} onFocus={event => event.currentTarget.select()} /></label>
          <span className="muted small">Expires {timestamp(invite.expires)}</span></div>}
      </section>
      <section className="panel pad"><h2>Connect to a Docker peer</h2>
        {profile.peerLabel && <p className="positive">Connected to {profile.peerLabel}</p>}
        {profile.peerConfigured ? <form onSubmit={event => {
          event.preventDefault();
          const form = event.currentTarget;
          void task(async () => {
            await api.json('/peer/pair', { code: input(form, 'code').trim(), label: input(form, 'label') });
            await reload();
            form.reset();
            notify({ message: 'Docker peer paired.' });
          });
        }}>
          <label>Peer name<input name="label" required maxLength={80} placeholder="Windows Docker" /></label>
          <label>Code from the peer<input name="code" required /></label>
          <button className="primary" disabled={busy}>Connect peer</button>
        </form> : <p className="muted">Set SYNC_PEER_URL on this server to connect to another installation.</p>}
      </section>
    </div>
    <section className="panel pad"><h2>Devices paired with this server</h2>
      {!devices.length ? <p className="muted">Paired devices will appear here.</p> :
        <ul className="record-list">{devices.map(device => <li key={device.device}><div><strong>{device.label}</strong>
          <div className="muted small">{device.role === 'browser' ? 'Browser' : 'Docker peer'} · Expires {timestamp(device.expires)}</div></div>
          <button disabled={busy} onClick={() => {
            if (!window.confirm(`Revoke access for ${device.label}?`)) return;
            void task(async () => {
              await api.request('/devices/' + device.device, { method: 'DELETE' });
              await refresh();
              notify({ message: 'Device access revoked.' });
            });
          }}>Revoke</button></li>)}</ul>}
    </section>
  </>;
}

type TreeEntry = { path: string; folder: boolean; blocked: boolean; depth: number };

function makeTree(left: Manifest | null, right: Manifest | null) {
  const entries = new Map<string, TreeEntry>();
  const add = (path: string, folder = false, blocked = false) => {
    const previous = entries.get(path);
    entries.set(path, { path, folder: folder || Boolean(previous?.folder),
      blocked: blocked && (previous?.blocked ?? true), depth: path.split('/').length - 1 });
  };
  for (const manifest of [left, right]) {
    if (!manifest) continue;
    manifest.blocked.forEach(path => add(path, false, true));
    manifest.folders.forEach(path => add(path, true));
    Object.keys(manifest.files).forEach(path => add(path));
  }
  return [...entries.values()].sort((a, b) => {
    const pa = a.path.split('/'), pb = b.path.split('/');
    for (let index = 0; index < Math.min(pa.length, pb.length); index++) {
      if (pa[index] !== pb[index]) return pa[index].localeCompare(pb[index]) || (pa[index] < pb[index] ? -1 : 1);
    }
    return pa.length - pb.length;
  });
}

function parentPaths(path: string) {
  const names = path.split('/');
  return names.slice(1).map((_, index) => names.slice(0, index + 1).join('/'));
}

function Check({ label, checked, mixed, disabled, change }: {
  label: string; checked: boolean; mixed?: boolean; disabled?: boolean; change: () => void;
}) {
  const element = useRef<HTMLInputElement>(null);
  useEffect(() => { if (element.current) element.current.indeterminate = Boolean(mixed); }, [mixed]);
  return <input ref={element} aria-label={label} type="checkbox" checked={checked} disabled={disabled} onChange={change} />;
}

function FileTree({ left, right, targetName, chosen, setChosen, disabled, openVersions }: {
  left: Manifest | null; right: Manifest | null; targetName: string; chosen: Set<string>;
  setChosen: (paths: Set<string>) => void; disabled: boolean; openVersions: (path: string) => void;
}) {
  const entries = useMemo(() => makeTree(left, right), [left, right]);
  const [closed, setClosed] = useState(new Set<string>());
  const candidates = entries.filter(item => !item.blocked && (!item.folder ||
    [left, right].some(side => side && Object.hasOwn(side.files, item.path))));
  const selected = new Set<string>();
  const selectedBelow = new Map<string, number>();
  const totalsBelow = new Map<string, number>();
  for (const item of candidates) {
    const lineage = [...parentPaths(item.path), item.path];
    if (lineage.some(path => chosen.has(path))) {
      selected.add(item.path);
      lineage.forEach(path => selectedBelow.set(path, (selectedBelow.get(path) || 0) + 1));
    }
    lineage.forEach(path => totalsBelow.set(path, (totalsBelow.get(path) || 0) + 1));
  }
  const toggle = (path: string, checked: boolean) => {
    const next = new Set(selected);
    for (const candidate of candidates) {
      if (candidate.path === path || candidate.path.startsWith(path + '/')) {
        if (checked) next.delete(candidate.path);
        else next.add(candidate.path);
      }
    }
    setChosen(next);
  };
  function presence(manifest: Manifest | null, path: string) {
    if (!manifest) return '—';
    const entry = Object.hasOwn(manifest.files, path) ? manifest.files[path] : undefined;
    return entry ? size(entry.size) : manifest.folders.includes(path) ? 'Folder' :
      manifest.blocked.includes(path) ? 'Excluded' : '—';
  }
  return <section className="panel file-panel">
    <div className="panel-head"><h2>Project files</h2><span className="muted small">{selected.size} selected</span></div>
    {!entries.length ? <p className="empty">{left ? 'This scan found no entries.' : 'Scan folders to compare their contents.'}</p> :
      <div className="scroll file-scroll"><table className="files"><thead><tr>
        <th><Check label="Select all files" checked={candidates.length > 0 && selected.size === candidates.length}
          mixed={selected.size > 0 && selected.size < candidates.length} disabled={disabled || !candidates.length}
          change={() => setChosen(selected.size === candidates.length ? new Set() : new Set(candidates.map(item => item.path)))} /></th>
        <th>Name</th><th>Server</th><th>{targetName}</th><th /></tr></thead><tbody>
        {entries.filter(item => !parentPaths(item.path).some(path => closed.has(path))).map(item => {
          const total = totalsBelow.get(item.path) || 0, count = selectedBelow.get(item.path) || 0;
          return <tr key={item.path}><td><Check label={'Select ' + item.path} checked={total > 0 && total === count}
            mixed={count > 0 && count < total} disabled={disabled || !total} change={() => toggle(item.path, count === total)} /></td>
            <td className="filename"><div className="tree-name" style={{ paddingInlineStart: item.depth * 14 }}>
              {item.folder ? <button className="tree-toggle" aria-expanded={!closed.has(item.path)} aria-label={'Toggle ' + item.path}
                onClick={() => setClosed(old => {
                  const next = new Set(old);
                  if (next.has(item.path)) next.delete(item.path); else next.add(item.path);
                  return next;
                })}>{closed.has(item.path) ? '›' : '⌄'}</button> : <span className="file-glyph" aria-hidden="true">▪</span>}
              <span title={item.path}>{item.path.split('/').at(-1)}</span>
            </div></td><td>{presence(left, item.path)}</td><td>{presence(right, item.path)}</td>
            <td>{(!item.folder || (left && Object.hasOwn(left.files, item.path)) || (right && Object.hasOwn(right.files, item.path))) && !item.blocked &&
              <button className="quiet" disabled={disabled} onClick={() => openVersions(item.path)}>Versions</button>}</td></tr>;
        })}
      </tbody></table></div>}
  </section>;
}

function Projects({ api, profile, notify, lockNavigation }: {
  api: Api; profile: Profile; notify: Notify; lockNavigation: (locked: boolean) => void;
}) {
  const { busy, task } = useTask(notify);
  const [projects, setProjects] = useState<Project[]>([]);
  const [remotes, setRemotes] = useState<Project[]>([]);
  const [project, setProject] = useState('');
  const [remote, setRemote] = useState('');
  const [mapping, setMapping] = useState<Mapping | null>(null);
  const [handle, setHandle] = useState<Awaited<ReturnType<typeof folderHandle>>>();
  const [newProject, setNewProject] = useState(false);
  const [left, setLeft] = useState<Manifest | null>(null);
  const [right, setRight] = useState<Manifest | null>(null);
  const [chosen, setChosen] = useState(new Set<string>());
  const [mode, setMode] = useState<Mode>('both');
  const [preview, setPreview] = useState<Preview | null>(null);
  const [resolutions, setResolutions] = useState<Record<string, Direction | 'skip'>>({});
  const [versions, setVersions] = useState<{ path: string; sides: { name: string; endpoint: Endpoint; rows: Snapshot[] }[] }>();
  const [progress, setProgress] = useState('');
  const controller = useRef<AbortController | null>(null);
  const browser = profile.role === 'browser';
  const targetName = browser ? profile.label : profile.peerLabel || 'Peer';
  const primary = project ? new ServerEndpoint(api, '/projects/' + project) : null;
  const target = browser ?
    mapping && handle ? new BrowserEndpoint(api, mapping.id, handle, profile) : null :
    remote ? new ServerEndpoint(api, '/peer/projects/' + remote) : null;

  async function getProjects() {
    const items = await api.json<Project[]>('/projects');
    setProjects(items);
    return items;
  }

  async function selectProject(id: string) {
    await clearScan();
    setProject(id);
    setMapping(null);
    setHandle(undefined);
    if (browser && id) {
      const value = await api.json<Mapping | null>('/browser/maps/' + id);
      setMapping(value);
      setHandle(value ? await folderHandle(value.id) : undefined);
    }
  }

  async function getPeers() {
    if (!browser && profile.peerLabel) {
      const items = await api.json<Project[]>('/peer/projects');
      setRemotes(items);
      if (items.length === 1) setRemote(items[0].id);
    }
  }

  useEffect(() => {
    void task(async () => {
      const items = await getProjects();
      if (items[0]) await selectProject(items[0].id);
      await getPeers();
    });
  }, [api, profile.peerLabel]);

  async function cancelPreview() {
    setPreview(null);
    setResolutions({});
    if (preview) await api.json('/jobs/' + preview.id + '/finish?cancel=true', {}).catch(() => {});
  }

  async function clearScan() {
    setLeft(null);
    setRight(null);
    setChosen(new Set());
    setVersions(undefined);
    await cancelPreview();
  }

  function bindFolder() {
    void task(async () => {
      const picked = await pickFolder();
      if (handle && mapping && await picked.isSameEntry(handle)) {
        setHandle(picked);
        notify({ message: 'Folder access restored.' });
        return;
      }
      const saved = await api.json<Mapping>('/browser/maps/' + project, { label: picked.name });
      await folderHandle(saved.id, picked);
      setMapping(saved);
      setHandle(picked);
      await clearScan();
      notify({ message: 'Folder mapping saved in this browser.' });
    });
  }

  async function scan() {
    if (!primary) return;
    await clearScan();
    const primaryFiles = await primary.scan();
    setLeft(primaryFiles);
    if (target) setRight(await target.scan());
  }

  function openVersions(path: string) {
    void task(async () => {
      const sides = await Promise.all([[primary, 'Server'], [target, targetName]].map(async ([endpoint, name]) => {
        if (!endpoint) return null;
        const rows = await (endpoint as Endpoint).versions(path);
        return { endpoint: endpoint as Endpoint, name: name as string, rows };
      }));
      setVersions({ path, sides: sides.filter(side => side !== null) });
    });
  }

  function rollback(endpoint: Endpoint, path: string, snapshot: Snapshot) {
    void task(async () => {
      if (!window.confirm(`Restore ${path} to this snapshot? The current copy will be saved first if it exists.`)) return;
      const current = await endpoint.scan();
      if (current.blocked.includes(path) || current.folders.includes(path)) throw new Error('A blocked entry occupies this path.');
      const expected = Object.hasOwn(current.files, path) ? current.files[path].sha : null;
      const blob = await endpoint.version(path, snapshot.id);
      await verify(blob, snapshot.sha);
      await endpoint.write(path, blob, expected, snapshot.sha);
      await clearScan();
      notify({ message: `Restored ${path}. Scan again before syncing.` });
    });
  }

  function execute() {
    if (!preview || !primary || !target) return;
    void task(async () => {
      const abort = new AbortController();
      controller.current = abort;
      lockNavigation(true);
      setProgress('Starting transfer…');
      try {
        const result = await runTransfer(api, preview, resolutions, primary, target, setProgress, abort.signal);
        notify({ message: result.state === 'completed' ? 'Sync completed. Verified copies are recorded in Job history.' :
          `Sync ${result.state}. Open Job history for file outcomes, then scan again.`, error: result.state === 'partial' });
      } finally {
        controller.current = null;
        lockNavigation(false);
        setProgress('');
        await clearScan();
      }
    });
  }

  const conflictCount = preview?.rows.filter(row => row.status === 'conflict').length || 0;
  const missingChoices = preview?.rows.some(row => row.status === 'conflict' && !Object.hasOwn(resolutions, row.path));
  const operationCount = preview?.rows.filter(row => ['push', 'pull', 'equal'].includes(row.status) ||
    (row.status === 'conflict' && Object.hasOwn(resolutions, row.path) && resolutions[row.path] !== 'skip')).length || 0;
  return <>
    <header className="page-head"><div><h1>Projects</h1><p>Compare folders, choose files, and review changes before syncing.</p></div>
      {!browser && <button disabled={busy} onClick={() => setNewProject(!newProject)}>{newProject ? 'Close form' : '+ Add project'}</button>}
    </header>
    {newProject && <section className="panel pad">
      <h2>Add a server folder</h2>
      <form className="project-form" onSubmit={event => {
        event.preventDefault();
        const form = event.currentTarget;
        void task(async () => {
          const item = await api.json<Project>('/projects', { label: input(form, 'label'), folder: input(form, 'folder') });
          await getProjects();
          await selectProject(item.id);
          setNewProject(false);
          notify({ message: 'Project folder mapped.' });
        });
      }}>
        <label>Project name<input name="label" placeholder="Example notes" required maxLength={80} /></label>
        <label>Folder relative to the mounted root<input name="folder" placeholder="mac-notes" required /></label>
        <button className="primary" disabled={busy}>Save project</button>
      </form>
    </section>}
    <section className="panel pad controls">
      <div className="project-form">
        <label>Server project<select value={project} disabled={busy} onChange={event => {
          const id = event.target.value;
          void task(() => selectProject(id));
        }}><option value="">Choose a project</option>{projects.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}</select></label>
        {browser ? <div className="control-group"><span className="field-label">{profile.label} folder</span>
          {mapping && <span className="mapping-title">{mapping.label}</span>}
          <div className="inline">
            <button disabled={busy || !project || !supportsFolders} onClick={bindFolder}>{mapping ? 'Choose folder again' : 'Choose folder'}</button>
            {handle && <button disabled={busy} onClick={() => {
              void task(async () => {
                if (await allowFolder(handle) !== 'granted') throw new Error('Folder permission was declined by the browser.');
                notify({ message: 'Folder access granted.' });
              });
            }}>Grant access</button>}
          </div>
        </div> : <label>Docker peer project<select value={remote} disabled={busy || !remotes.length} onChange={event => {
          setRemote(event.target.value);
          void task(clearScan);
        }}><option value="">Choose a peer project</option>{remotes.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}</select></label>}
        <button className="primary" onClick={() => void task(scan)} disabled={busy || !primary}>{busy && !progress ? 'Working…' : 'Scan folders'}</button>
      </div>
      {browser && !supportsFolders && <p className="muted small">Local folders require trusted HTTPS and a compatible browser policy. File transfer is still available.</p>}
      {!browser && !profile.peerLabel && <p className="muted small">Pair a Docker peer in Devices, or pair a Windows browser and open Projects there.</p>}
      {browser && mapping && !handle && <p className="muted small">Choose the folder again to give this browser profile access.</p>}
    </section>
    <FileTree left={left} right={right} targetName={targetName} chosen={chosen} disabled={busy} openVersions={openVersions}
      setChosen={paths => { setChosen(paths); if (preview) void task(cancelPreview); }} />
    {left && right && <section className="panel pad prepare">
      <label>Direction<select value={mode} disabled={busy} onChange={event => {
        setMode(event.target.value as Mode);
        if (preview) void task(cancelPreview);
      }}><option value="both">Bidirectional</option><option value="push">Push to {targetName}</option><option value="pull">Pull from {targetName}</option></select></label>
      <button className="primary" disabled={busy || chosen.size === 0} onClick={() => void task(async () => {
        await cancelPreview();
        const plan = await api.json<Preview>('/jobs/preview', { project, target_kind: browser ? 'browser' : 'peer',
          target_project: browser ? mapping?.id : remote, left, right, selection: [...chosen], mode });
        setPreview(plan);
      })}>Preview sync</button>
    </section>}
    {preview && <section className="panel pad">
      <div className="panel-head insetless"><div><h2>Sync preview</h2><p className="muted small">{preview.rows.length} files · {conflictCount} conflicts</p></div>
        <button onClick={() => void task(cancelPreview)} disabled={busy}>Cancel preview</button></div>
      <div className="scroll file-scroll"><table><thead><tr><th>Path</th><th>Status</th><th>Decision</th></tr></thead><tbody>
        {preview.rows.map(row => <tr key={row.path}><td className="break">{row.path}</td><td><span className={'tag ' + row.status}>{row.status}</span>
          <span className="row-note">{row.note}</span></td>
          <td>{row.status === 'conflict' ? <select aria-label={'Resolve ' + row.path}
            value={Object.hasOwn(resolutions, row.path) ? resolutions[row.path] : ''} disabled={busy}
            onChange={event => {
              const value = event.target.value;
              setResolutions(current => {
                const next = { ...current };
                if (value) Object.defineProperty(next, row.path, { value, enumerable: true, configurable: true });
                else delete next[row.path];
                return next;
              });
            }}><option value="">Choose resolution</option>{row.choices.map(choice => <option key={choice} value={choice}>
              {choice === 'push' ? 'Use server copy' : `Use ${targetName} copy`}</option>)}<option value="skip">Skip</option></select> : '—'}</td></tr>)}
      </tbody></table></div>
      <div className="inline run">
        <button className="primary" disabled={busy || Boolean(missingChoices) || !operationCount} onClick={execute}>Run sync</button>
        {progress && <><span role="status">{progress}</span><button onClick={() => controller.current?.abort()}>Stop after current file</button></>}
      </div>
    </section>}
    {versions && <section className="panel pad">
      <div className="panel-head insetless"><h2 className="break">Versions of {versions.path}</h2><button onClick={() => setVersions(undefined)} disabled={busy}>Close</button></div>
      <p className="muted small">Up to {profile.retention} previous versions per file on each endpoint.</p>
      <div className="two">{versions.sides.map(side => <div key={side.name}><h3>{side.name}</h3>
        {side.rows.length === 0 ? <p className="muted">No previous copies.</p> : <ul className="record-list">
          {side.rows.map(row => <li key={row.id}><div><strong>{timestamp(row.created)}</strong><div className="muted small">{size(row.size)} · {row.sha.slice(0, 12)}</div></div>
            <button disabled={busy} onClick={() => rollback(side.endpoint, versions.path, row)}>Restore</button></li>)}</ul>}</div>)}</div>
    </section>}
  </>;
}

function History({ api, notify }: { api: Api; notify: Notify }) {
  const { busy, task } = useTask(notify);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [detail, setDetail] = useState<JobDetail | null>(null);
  const refresh = async () => { setJobs(await api.json<Job[]>('/jobs')); };
  useEffect(() => { void task(refresh); }, [api]);
  return <>
    <header className="page-head"><div><h1>Job history</h1><p>Review sync runs and their per-file outcomes.</p></div><button disabled={busy} onClick={() => void task(refresh)}>Refresh</button></header>
    <section className="panel pad"><h2>Recent sync jobs</h2>
      {!jobs.length ? <p className="muted">Sync previews and runs will appear here.</p> : <ul className="record-list">{jobs.map(job => <li key={job.id}>
        <div><strong>{job.project || 'Project'}</strong><div className="muted small">{timestamp(job.created)} · {job.id.slice(0, 8)}</div></div>
        <span className={'tag ' + job.state}>{job.state}</span>
        <button disabled={busy} onClick={() => void task(async () => setDetail(await api.json<JobDetail>('/jobs/' + job.id)))}>Details</button>
      </li>)}</ul>}
    </section>
    {detail && <section className="panel pad"><div className="panel-head insetless"><h2>Job {detail.id.slice(0, 8)}</h2>
      <button onClick={() => setDetail(null)}>Close</button></div>
      <div className="scroll"><table><thead><tr><th>Path</th><th>Outcome</th><th>Details</th></tr></thead><tbody>
        {detail.rows.map(row => <tr key={row.path}><td className="break">{row.path}</td><td><span className={'tag ' + row.result}>{row.result}</span></td>
          <td className="break">{row.detail || row.note}</td></tr>)}
      </tbody></table></div>
    </section>}
  </>;
}

type Screen = 'Projects' | 'File transfer' | 'Job history' | 'Devices';

function App() {
  const [token, setToken] = useState(() => localStorage.getItem(credentialKey) || '');
  const [profile, setProfile] = useState<Profile | null>(null);
  const [notice, setNotice] = useState<Notice | null>(null);
  const [screen, setScreen] = useState<Screen>('Projects');
  const [locked, setLocked] = useState(false);
  const [checking, setChecking] = useState(Boolean(token));
  const api = useMemo(() => new Api(token), [token]);

  async function enter(value: string) {
    const next = await new Api(value).json<Profile>('/me');
    localStorage.setItem(credentialKey, value);
    setToken(value);
    setProfile(next);
    setNotice(null);
    setScreen('Projects');
  }

  useEffect(() => {
    if (!token || profile) return;
    enter(token).catch(error => {
      localStorage.removeItem(credentialKey);
      setToken('');
      errorNotice(setNotice, error);
    }).finally(() => setChecking(false));
  }, []);

  async function signOut() {
    try {
      await api.json('/logout', {});
    } catch {
      // Always clear this browser's copy of the credential.
    }
    localStorage.removeItem(credentialKey);
    setToken('');
    setProfile(null);
    setNotice(null);
  }

  if (checking) return <main className="entry"><p>Opening sync-manager…</p></main>;
  if (!profile) return <SignIn enter={enter} notice={notice?.message ? notice : null} notify={setNotice} />;
  const screens: Screen[] = ['Projects', 'File transfer', 'Job history'];
  if (profile.role === 'owner') screens.push('Devices');
  const icons: Record<Screen, string> = { Projects: '▤', 'File transfer': '↔', 'Job history': '◷', Devices: '▣' };
  const views: Record<Screen, ReactNode> = {
    Projects: <Projects api={api} profile={profile} notify={setNotice} lockNavigation={setLocked} />,
    'File transfer': <Transfers api={api} profile={profile} notify={setNotice} />,
    'Job history': <History api={api} notify={setNotice} />,
    Devices: <Devices api={api} profile={profile} reload={async () => setProfile(await api.json<Profile>('/me'))} notify={setNotice} />,
  };
  return <div className="app">
    <aside className="sidebar"><Brand /><nav aria-label="Workspace">
      {screens.map(item => <button key={item} className={screen === item ? 'current' : ''}
        aria-current={screen === item ? 'page' : undefined} disabled={locked} onClick={() => { setScreen(item); setNotice(null); }}>
        <span aria-hidden="true">{icons[item]}</span>{item}</button>)}
    </nav><div className="session"><div className="session-label"><span className="dot" />{profile.label}</div>
      <button disabled={locked} onClick={() => void signOut()}>Sign out</button></div></aside>
    <main className="workspace">
      {notice?.message && <div role={notice.error ? 'alert' : 'status'} className={'notice ' + (notice.error ? 'error' : 'success')}>
        <span>{notice.message}</span><button aria-label="Dismiss message" className="quiet" onClick={() => setNotice(null)}>×</button></div>}
      {views[screen]}
    </main>
  </div>;
}

createRoot(document.getElementById('root')!).render(<App />);
