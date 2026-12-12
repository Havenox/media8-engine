import { createHash } from 'node:crypto';
import { registerHooks } from 'node:module';

// The producer exposes a PNG range but currently has no seek-without-capture hook.
// This adapter is scoped to the checkpoint subprocess and guarded by the exact
// installed runtime digest. Render and delivery workers load unmodified modules.
const SOURCE_SHA256 = 'f81d261f83aa1fa3c357caecf707734c1f1b6be6ee031bcc355f099654113e04';
const CORE = 'async function captureFrameCore(session, frameIndex, time) {';
const PREPARED = '    if (session.staticFrames?.has(absFrameIndex) &&';
const SYMBOL = Symbol.for('media8.checkpoint-preroll');
const EMPTY_PNG = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNgYGBgAAAABQABpfZFQAAAAABJRU5ErkJggg==', 'base64');

export function installPrerollAdapter() {
  let installed = false;
  const hooks = registerHooks({
    load(url, context, nextLoad) {
      const result = nextLoad(url, context);
      if (!url.endsWith('/@hyperframes/engine/dist/services/frameCapture.js')) return result;
      const raw = Buffer.from(result.source);
      if (createHash('sha256').update(raw).digest('hex') !== SOURCE_SHA256) {
        throw new Error('checkpoint_runtime_version_unverified');
      }
      const source = raw.toString('utf8');
      const after = source.indexOf(CORE);
      const insert = source.indexOf(PREPARED, after);
      if (after === -1 || insert === -1) throw new Error('checkpoint_runtime_hook_missing');
      installed = true;
      const replacement = `    const checkpointPreroll = globalThis[Symbol.for('media8.checkpoint-preroll')];
    if (checkpointPreroll && options.format === 'png' && !session.motionBlur) {
      const buffer = checkpointPreroll(time);
      if (buffer) {
        const { quantizedTime } = await prepareFrameForCapture(session, frameIndex, time);
        return { buffer, quantizedTime, captureTimeMs: Date.now() - startTime };
      }
    }
`;
      return { ...result, source: source.slice(0, insert) + replacement + source.slice(insert) };
    },
  });
  return {
    ready() { return installed; },
    window(fps, start, end, kept) {
      const skipped = new Set();
      globalThis[SYMBOL] = (seconds) => {
        const frame = Math.round(seconds * fps);
        if (frame >= start && frame < end && !kept.has(frame)) {
          skipped.add(frame);
          return EMPTY_PNG;
        }
        return null;
      };
      return skipped;
    },
    close() { delete globalThis[SYMBOL]; hooks.deregister(); },
  };
}
