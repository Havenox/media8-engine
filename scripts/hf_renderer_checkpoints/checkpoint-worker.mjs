import { readFile, readdir, rm } from 'node:fs/promises';
import { join } from 'node:path';
import { performance } from 'node:perf_hooks';
import { installPrerollAdapter } from './checkpoint-preroll.mjs';

const controller = new AbortController();
process.on('message', (message) => {
  if (message === 'cancel') controller.abort();
});
process.on('disconnect', () => controller.abort());

async function run({ projectDir, workDir, compositionHash, fps, checkpoints, windows }, adapter) {
  const { createRenderJob, executeRenderJob } = await import('@hyperframes/producer');
  if (!adapter.ready()) throw new Error('checkpoint_runtime_hook_missing');
  const started = performance.now();
  const frames = [];
  const stages = [];
  const checkpointTimings = [];
  let simulatedFrames = 0;
  let rasterizedFrames = 0;
  for (const [index, window] of windows.entries()) {
    controller.signal.throwIfAborted();
    const path = join(workDir, `window-${index}`);
    const observed = new Map();
    const planned = checkpoints.filter((point) => point.frame >= window.start_frame && point.frame < window.end_frame);
    const skip = adapter.window(fps, window.start_frame, window.end_frame, new Set(planned.map((point) => point.frame)));
    const job = createRenderJob({
      fps, workers: 1, useGpu: true, format: 'png-sequence', quality: 'draft',
      range: { startSeconds: window.start_frame / fps, endSeconds: window.end_frame / fps },
    });
    const begin = performance.now();
    try {
      await executeRenderJob(job, projectDir, path, (progress) => {
        if (typeof progress.framesRendered !== 'number') return;
        for (const point of planned) {
          if (!observed.has(point.frame) && progress.framesRendered > point.frame - window.start_frame) {
            observed.set(point.frame, performance.now() - begin);
          }
        }
      }, controller.signal);
      const png = (await readdir(path)).filter((file) => file.endsWith('.png')).sort();
      if (png.length !== window.end_frame - window.start_frame) throw new Error('checkpoint_range_mismatch');
      simulatedFrames += png.length;
      rasterizedFrames += png.length - skip.size;
      for (const checkpoint of planned) {
        const offset = checkpoint.frame - window.start_frame;
        const readStarted = performance.now();
        frames.push({ label: checkpoint.label, frame: checkpoint.frame,
                      png: (await readFile(join(path, png[offset]))).toString('base64') });
        checkpointTimings.push({ label: checkpoint.label, frame: checkpoint.frame,
                                 progress_reached_ms: observed.get(checkpoint.frame) ?? null,
                                 png_read_ms: performance.now() - readStarted });
      }
      stages.push({ ...window, preroll_unrasterized_frames: skip.size, wall_ms: performance.now() - begin,
                    producer: job.perfSummary?.stages ?? {} });
    } finally {
      await rm(path, { recursive: true, force: true });
    }
  }
  controller.signal.throwIfAborted();
  return { composition_hash: compositionHash, frames,
           performance: { simulated_frames: simulatedFrames, rasterized_frames: rasterizedFrames,
                          producer_wall_ms: performance.now() - started,
                          per_checkpoint: checkpointTimings, windows: stages } };
}

let envelope;
const adapter = installPrerollAdapter();
try {
  const request = JSON.parse(await readFile(process.argv[2], 'utf8'));
  envelope = { result: await run(request, adapter) };
} catch (error) {
  envelope = { error: controller.signal.aborted ? 'checkpoint_cancelled' : (error.code || 'checkpoint_capture_failed') };
  console.error(error);
} finally {
  if (adapter.ready()) {
    const { drainBrowserPool } = await import('@hyperframes/engine');
    await drainBrowserPool();
  }
  adapter.close();
  if (process.connected) {
    process.send(envelope, () => process.disconnect());
  }
}
