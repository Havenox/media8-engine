import { fork } from 'node:child_process';
import { mkdtemp, realpath, rm, writeFile } from 'node:fs/promises';
import { join, relative, isAbsolute } from 'node:path';
import { fileURLToPath } from 'node:url';

const worker = fileURLToPath(new URL('./checkpoint-worker.mjs', import.meta.url));
const JOB_ID = /^[a-f0-9]{32}$/;
const LABEL = /^[a-zA-Z0-9_-]{1,40}$/;

export function validatePlan(body, timeline) {
  const { composition_hash, fps, windows, checkpoints, total_frames } = body;
  if (typeof composition_hash !== 'string' || !/^[a-f0-9]{64}$/.test(composition_hash) ||
      typeof fps !== 'number' || !Number.isFinite(fps) || fps < 1 || fps > 120 ||
      fps !== timeline.fps || total_frames !== Math.ceil(timeline.duration * fps - 1e-7) ||
      !Array.isArray(windows) || windows.length < 1 || windows.length > 16 ||
      !Array.isArray(checkpoints) || checkpoints.length < 1 || checkpoints.length > 16) return false;
  let previous = -1;
  let size = 0;
  for (const window of windows) {
    if (!window || !Number.isInteger(window.start_frame) || !Number.isInteger(window.end_frame) ||
        window.start_frame <= previous || window.end_frame <= window.start_frame || window.end_frame > total_frames) return false;
    previous = window.end_frame - 1;
    size += window.end_frame - window.start_frame;
  }
  const labels = new Set();
  for (const point of checkpoints) {
    if (!point || typeof point.label !== 'string' || !LABEL.test(point.label) || labels.has(point.label) || !Number.isInteger(point.frame) ||
        !windows.some((window) => point.frame >= window.start_frame && point.frame < window.end_frame)) return false;
    labels.add(point.label);
  }
  return size <= 600;
}

function runWorker(file, signal) {
  return new Promise((resolve, reject) => {
    const child = fork(worker, [file], { stdio: ['ignore', 'ignore', 'inherit', 'ipc'], windowsHide: true });
    let reply;
    let spawnError;
    const cancel = () => {
      if (child.connected) child.send('cancel', () => {});
    };
    signal.addEventListener('abort', cancel, { once: true });
    if (signal.aborted) cancel();
    child.on('message', (message) => { reply = message; });
    child.once('error', (error) => { spawnError = error; });
    child.once('close', (code) => {
      signal.removeEventListener('abort', cancel);
      if (spawnError || code !== 0 || !reply) reject(new Error('checkpoint_worker_exit'));
      else resolve(reply);
    });
  });
}

export function installCheckpointRoutes(app, dependencies) {
  const { isAuthorized, normalizeProjectDirField, resolveInsideDir, parseStaticHtmlMeta,
          projectsDir, rendersDir, renderQueue, chunkSlotPool } = dependencies;
  const active = new Map();
  const cancelled = new Map();

  app.post('/checkpoints/:id', async (c) => {
    if (!isAuthorized(c.req)) return c.json({ error: 'Unauthorized' }, 401);
    const id = c.req.param('id');
    if (!JOB_ID.test(id) || active.has(id)) return c.json({ error: 'invalid_checkpoint_id' }, 409);
    if (cancelled.has(id)) return c.json({ error: 'checkpoint_cancelled', worker_exited: true }, 409);
    const controller = new AbortController();
    let finish;
    const done = new Promise((resolve) => { finish = resolve; });
    active.set(id, { controller, done });
    const abort = () => controller.abort();
    const clientSignal = c.req.raw.signal;
    clientSignal.addEventListener('abort', abort, { once: true });
    let workDir;
    try {
      const body = await c.req.json();
      const requested = resolveInsideDir(projectsDir, normalizeProjectDirField(body.projectDir));
      if (!requested) return c.json({ error: 'invalid_checkpoint_project' }, 400);
      const projectDir = await realpath(requested);
      const inside = relative(await realpath(projectsDir), projectDir);
      if (!inside || inside.startsWith('..') || isAbsolute(inside)) return c.json({ error: 'invalid_checkpoint_project' }, 400);
      const timeline = parseStaticHtmlMeta(join(projectDir, 'index.html'));
      if (!validatePlan(body, timeline)) return c.json({ error: 'invalid_checkpoint_plan' }, 422);
      workDir = await mkdtemp(join(rendersDir, '.checkpoints-'));
      const file = join(workDir, 'request.json');
      await writeFile(file, JSON.stringify({ projectDir, workDir, compositionHash: body.composition_hash,
                                             fps: body.fps, windows: body.windows, checkpoints: body.checkpoints }));
      await renderQueue.acquire();
      try {
        controller.signal.throwIfAborted();
        await chunkSlotPool.acquire();
        try {
          controller.signal.throwIfAborted();
          const reply = await runWorker(file, controller.signal);
          if (reply.error) return c.json({ error: reply.error, worker_exited: true }, 422);
          return c.json({ ...reply.result, worker_exited: true });
        } finally { chunkSlotPool.release(); }
      } finally { renderQueue.release(); }
    } catch (error) {
      return c.json({ error: controller.signal.aborted ? 'checkpoint_cancelled' : 'checkpoint_capture_failed',
                      worker_exited: true }, 422);
    } finally {
      clientSignal.removeEventListener('abort', abort);
      try {
        if (workDir) await rm(workDir, { recursive: true, force: true });
      } finally {
        active.delete(id);
        finish();
      }
    }
  });

  app.delete('/checkpoints/:id', async (c) => {
    if (!isAuthorized(c.req)) return c.json({ error: 'Unauthorized' }, 401);
    const id = c.req.param('id');
    if (!JOB_ID.test(id)) return c.json({ error: 'invalid_checkpoint_id' }, 400);
    const job = active.get(id);
    if (job) {
      job.controller.abort();
      await job.done;
    } else {
      cancelled.set(id, true);
      if (cancelled.size > 1024) cancelled.delete(cancelled.keys().next().value);
    }
    return c.json({ worker_exited: true });
  });
}
