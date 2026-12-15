import { createHash } from "node:crypto";
import { registerHooks } from "node:module";

export const GPU_ENCODER_SHA256 = "f800fa1009e81a90934f53211b65685f5dfb3a3cba6b2aaeeb2ac452176b7708";
const VERIFIED_ENCODER_SYM = Symbol.for("media8.verified-gpu-encoder");
const VERIFIED_PRESETS_SYM = Symbol.for("media8.verified-nvenc-presets");

const ANCHOR_TIMEOUT = "const GPU_PROBE_TIMEOUT_MS = 2000;";
const REPLACE_TIMEOUT = 'const GPU_PROBE_TIMEOUT_MS = Number.parseInt(process.env.HF_GPU_PROBE_TIMEOUT_MS ?? "15000", 10) || 15000;';

const ANCHOR_SELECT = `export async function selectUsableGpuEncoder(candidates, isUsable) {
    const results = await Promise.all(candidates.map(async (encoder) => {
        try {
            return { encoder, usable: await isUsable(encoder) };
        }
        catch {
            return { encoder, usable: false };
        }
    }));
    for (const result of results) {
        if (result.usable) {
            return result.encoder;
        }
    }
    return null;
}`;

const REPLACE_SELECT = `export async function selectUsableGpuEncoder(candidates, isUsable) {
    for (const encoder of candidates) {
        try {
            if (await isUsable(encoder)) {
                return encoder;
            }
        }
        catch {
            // try next candidate
        }
    }
    return null;
}`;

const ANCHOR_CACHED_ENCODER = `let cachedGpuEncoder = undefined;
export function getCachedGpuEncoder() {
    cachedGpuEncoder ??= detectGpuEncoder().catch((error) => {
        // A lock that outlasted the retries says nothing about the GPU, so the next render asks again.
        cachedGpuEncoder = undefined;
        throw error;
    });
    return cachedGpuEncoder;
}`;

const REPLACE_CACHED_ENCODER = `let cachedGpuEncoder = undefined;
export function getCachedGpuEncoder() {
    const preverified = globalThis[Symbol.for("media8.verified-gpu-encoder")];
    if (typeof preverified === "string" && preverified.length > 0) {
        return Promise.resolve(preverified);
    }
    cachedGpuEncoder ??= detectGpuEncoder().then((encoder) => {
        if (encoder === null) {
            cachedGpuEncoder = undefined;
        }
        return encoder;
    }).catch((error) => {
        // A lock that outlasted the retries says nothing about the GPU, so the next render asks again.
        cachedGpuEncoder = undefined;
        throw error;
    });
    return cachedGpuEncoder;
}`;

const ANCHOR_DEBUG = `function isGpuProbeDebugEnabled() {
    const value = process.env.HYPERFRAMES_DEBUG_GPU_PROBE;
    return value === "1" || value === "true";
}`;

const REPLACE_DEBUG = `function isGpuProbeDebugEnabled() {
    const value = process.env.HYPERFRAMES_DEBUG_GPU_PROBE;
    return value !== "0" && value !== "false";
}`;

const ANCHOR_PRESETS = `let cachedNvencPresets = undefined;
/** The presets this ffmpeg's h264_nvenc takes; empty when it cannot be read, which keeps the pN names. */
export function getCachedNvencPresets() {
    cachedNvencPresets ??= readNvencPresets();
    return cachedNvencPresets;
}`;

const REPLACE_PRESETS = `let cachedNvencPresets = undefined;
/** The presets this ffmpeg's h264_nvenc takes; empty when it cannot be read, which keeps the pN names. */
export function getCachedNvencPresets() {
    const preverified = globalThis[Symbol.for("media8.verified-nvenc-presets")];
    if (Array.isArray(preverified) && preverified.length > 0) {
        return Promise.resolve(new Set(preverified));
    }
    cachedNvencPresets ??= readNvencPresets().then((presets) => {
        if (presets.size === 0) {
            cachedNvencPresets = undefined;
        }
        return presets;
    }).catch((error) => {
        cachedNvencPresets = undefined;
        throw error;
    });
    return cachedNvencPresets;
}`;

export function transformGpuEncoderSource(source) {
  let out = source;
  const pairs = [
    [ANCHOR_TIMEOUT, REPLACE_TIMEOUT],
    [ANCHOR_SELECT, REPLACE_SELECT],
    [ANCHOR_CACHED_ENCODER, REPLACE_CACHED_ENCODER],
    [ANCHOR_DEBUG, REPLACE_DEBUG],
    [ANCHOR_PRESETS, REPLACE_PRESETS],
  ];
  for (const [anchor, replacement] of pairs) {
    if (!out.includes(anchor)) {
      throw new Error("nvenc_guard_runtime_hook_missing");
    }
    out = out.replace(anchor, replacement);
  }
  return out;
}

export function parseNvencPresetNamesFromHelp(helpText) {
  const names = [];
  const seen = new Set();
  let inPreset = false;
  for (const line of String(helpText || "").split(/\r?\n/)) {
    if (/^\s{1,3}-\S/.test(line)) {
      inPreset = /^\s{1,3}-preset\s/.test(line);
      continue;
    }
    if (!inPreset) continue;
    const match = /^\s{4,}([a-z][a-z0-9_]*)\s+-?\d+\s+[E.]\S{3}/.exec(line);
    if (match && !seen.has(match[1])) {
      seen.add(match[1]);
      names.push(match[1]);
    }
  }
  return names;
}

export function summarizeChunkEncoders(doneEvts, requestedGpu = true) {
  const codecs = (doneEvts || []).map((d) => d?.perf?.encoder?.codec ?? null);
  const unique = [];
  for (const codec of codecs) {
    if (codec && !unique.includes(codec)) {
      unique.push(codec);
    }
  }
  const encoder_mismatch = unique.length > 1;
  const encoder_used = unique.length === 1 ? unique[0] : unique.length > 1 ? unique.join("+") : null;
  const hasCpuFallback = Boolean(requestedGpu) && unique.some((c) => c === "libx264" || c === "libx265");
  const gpu_fallback_reason = hasCpuFallback
    ? (encoder_mismatch ? "partial_chunk_cpu_fallback" : "chunk_fell_back_to_cpu_encoder")
    : null;
  return {
    encoder_used,
    encoder_mismatch,
    gpu_fallback_reason,
    chunk_codecs: codecs,
  };
}

export function installNvencGuard(options = {}) {
  const {
    verifiedGpuEncoder,
    verifiedNvencPresets,
    expectedSha256 = GPU_ENCODER_SHA256,
  } = options;

  if (typeof verifiedGpuEncoder === "string" && verifiedGpuEncoder.length > 0) {
    globalThis[VERIFIED_ENCODER_SYM] = verifiedGpuEncoder;
  } else {
    delete globalThis[VERIFIED_ENCODER_SYM];
  }

  if (Array.isArray(verifiedNvencPresets) && verifiedNvencPresets.length > 0) {
    globalThis[VERIFIED_PRESETS_SYM] = [...verifiedNvencPresets];
  } else {
    delete globalThis[VERIFIED_PRESETS_SYM];
  }

  let installed = false;
  const hooks = registerHooks({
    load(url, context, nextLoad) {
      const result = nextLoad(url, context);
      const normalized = String(url).replace(/\\/g, "/");
      if (!normalized.endsWith("/@hyperframes/engine/dist/utils/gpuEncoder.js")) {
        return result;
      }
      const raw = Buffer.from(result.source);
      if (expectedSha256 && createHash("sha256").update(raw).digest("hex") !== expectedSha256) {
        throw new Error("nvenc_guard_runtime_version_unverified");
      }
      installed = true;
      return {
        ...result,
        source: transformGpuEncoderSource(raw.toString("utf8")),
      };
    },
  });

  return {
    ready() { return installed; },
    close() {
      delete globalThis[VERIFIED_ENCODER_SYM];
      delete globalThis[VERIFIED_PRESETS_SYM];
      hooks.deregister();
    },
  };
}
