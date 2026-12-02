import { Api, errorText, verify } from './api';
import type { Action, Direction, Preview } from './api';
import type { Endpoint } from './endpoints';

export async function runTransfer(
  api: Api,
  preview: Preview,
  choices: Record<string, Direction | 'skip'>,
  primary: Endpoint,
  target: Endpoint,
  progress: (label: string) => void,
  signal: AbortSignal,
) {
  const job = '/jobs/' + preview.id;
  const { actions } = await api.json<{ actions: Action[] }>(job + '/start', { resolutions: choices });
  let cursor = 0;
  try {
    for (const action of actions) {
      if (signal.aborted) break;
      progress(`${++cursor}/${actions.length} · ${action.path}`);
      const route = job + '/rows/' + action.seq;
      const wanted = (action.action === 'pull' ? action.peer : action.local)!;
      try {
        if (action.action === 'equal') {
          await verify(await primary.read(action.path), wanted);
          await verify(await target.read(action.path), wanted);
        } else {
          const push = action.action === 'push';
          const [source, destination] = push ? [primary, target] : [target, primary];
          const blob = await source.read(action.path);
          await verify(blob, wanted);
          if (signal.aborted) break;
          await destination.write(action.path, blob, push ? action.peer : action.local, wanted);
        }
      } catch (error) {
        await api.json(route, { error: errorText(error).slice(0, 500) });
        continue;
      }
      await api.json(route, { sha: wanted });
    }
    return await api.json<{ state: string }>(job + '/finish?cancel=' + signal.aborted, {});
  } catch (error) {
    await api.json(job + '/finish?cancel=true', {}).catch(() => {});
    throw error;
  }
}
