import assert from 'node:assert/strict';
import { mkdir, mkdtemp, readdir, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { installCheckpointRoutes, validatePlan } from './checkpoint-routes.mjs';

const timeline = { duration: 10, fps: 30 };
const plan = {
  composition_hash: 'a'.repeat(64), fps: 30, total_frames: 300,
  checkpoints: [{ label: 'opening', frame: 0 }, { label: 'middle', frame: 90 }],
  windows: [{ start_frame: 0, end_frame: 1 }, { start_frame: 60, end_frame: 91 }],
};

test('accepts ordered, bounded and disjoint windows', () => {
  assert.equal(validatePlan(plan, timeline), true);
});

test('rejects overlaps, invalid labels, geometry and out-of-window frames', () => {
  assert.equal(validatePlan({ ...plan, windows: [{ start_frame: 0, end_frame: 80 }, ...plan.windows.slice(1)] }, timeline), false);
  assert.equal(validatePlan({ ...plan, checkpoints: [{ label: '../x', frame: 0 }] }, timeline), false);
  assert.equal(validatePlan({ ...plan, total_frames: 4321 }, timeline), false);
  assert.equal(validatePlan({ ...plan, checkpoints: [{ label: 'gap', frame: 5 }] }, timeline), false);
});

test('releases both slots and removes worker files when the project fails to open', async () => {
  const root = await mkdtemp(join(tmpdir(), 'hf-checkpoint-test-'));
  try {
    const projectsDir = join(root, 'projects');
    const rendersDir = join(root, 'renders');
    await mkdir(join(projectsDir, 'missing-index'), { recursive: true });
    await mkdir(rendersDir);
    let slots = 0;
    const queue = { acquire: async () => { slots += 1; }, release: () => { slots -= 1; } };
    const callbacks = new Map();
    installCheckpointRoutes({
      post: (_, callback) => callbacks.set('post', callback),
      delete: (_, callback) => callbacks.set('delete', callback),
    }, {
      projectsDir, rendersDir, isAuthorized: () => true,
      normalizeProjectDirField: (value) => value, resolveInsideDir: join,
      parseStaticHtmlMeta: () => timeline, renderQueue: queue, chunkSlotPool: queue,
    });
    const context = {
      req: { param: () => '1'.repeat(32), raw: new Request('http://localhost'),
             json: async () => ({ ...plan, projectDir: 'missing-index' }) },
      json: (body, status = 200) => ({ body, status }),
    };
    const failed = await callbacks.get('post')(context);
    assert.equal(failed.status, 422);
    assert.equal(failed.body.worker_exited, true);
    assert.equal(slots, 0);
    assert.deepEqual(await readdir(rendersDir), []);
    assert.equal((await callbacks.get('delete')(context)).body.worker_exited, true);
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});
