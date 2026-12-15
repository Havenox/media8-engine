import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { test } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";
import {
  GPU_ENCODER_SHA256,
  parseNvencPresetNamesFromHelp,
  summarizeChunkEncoders,
  transformGpuEncoderSource,
} from "./nvenc-guard.mjs";

const __dirname = dirname(fileURLToPath(import.meta.url));
const GUARD_URL = pathToFileURL(join(__dirname, "nvenc-guard.mjs")).href;
const REAL_GPU_ENCODER_PATH =
  "C:/Users/Havenox/aplicacoes/hyperframes/renderer/node_modules/@hyperframes/engine/dist/utils/gpuEncoder.js";

test("parseNvencPresetNamesFromHelp extracts p1..p7 and legacy presets without duplicates", () => {
  const sample = `
Encoder h264_nvenc [NVIDIA NVENC H.264 encoder]:
  -preset            <int>        E..V....... Set the encoding preset (from 0 to 18) (default p4)
     default         0            E..V.......
     slow            1            E..V....... hq 2 passes
     medium          2            E..V....... hq 1 pass
     fast            3            E..V....... hp 1 pass
     p1              12           E..V....... fastest
     p4              15           E..V....... medium
     p7              18           E..V....... slowest
     hq              1            E..V....... High quality
  -tune              <int>        E..V.......
     hq              1            E..V.......
`;
  const names = parseNvencPresetNamesFromHelp(sample);
  assert.deepEqual(names, ["default", "slow", "medium", "fast", "p1", "p4", "p7", "hq"]);
});

test("summarizeChunkEncoders detects 4/4 nvenc, partial mismatch, full cpu fallback, and cpu-requested", () => {
  const nvenc4 = [0, 1, 2, 3].map(() => ({ perf: { encoder: { codec: "h264_nvenc" } } }));
  assert.deepEqual(summarizeChunkEncoders(nvenc4, true), {
    encoder_used: "h264_nvenc",
    encoder_mismatch: false,
    gpu_fallback_reason: null,
    chunk_codecs: ["h264_nvenc", "h264_nvenc", "h264_nvenc", "h264_nvenc"],
  });

  const mixed = [
    { perf: { encoder: { codec: "libx264" } } },
    { perf: { encoder: { codec: "h264_nvenc" } } },
    { perf: { encoder: { codec: "h264_nvenc" } } },
    { perf: { encoder: { codec: "h264_nvenc" } } },
  ];
  assert.deepEqual(summarizeChunkEncoders(mixed, true), {
    encoder_used: "libx264+h264_nvenc",
    encoder_mismatch: true,
    gpu_fallback_reason: "partial_chunk_cpu_fallback",
    chunk_codecs: ["libx264", "h264_nvenc", "h264_nvenc", "h264_nvenc"],
  });

  const allCpu = [0, 1, 2, 3].map(() => ({ perf: { encoder: { codec: "libx264" } } }));
  assert.deepEqual(summarizeChunkEncoders(allCpu, true), {
    encoder_used: "libx264",
    encoder_mismatch: false,
    gpu_fallback_reason: "chunk_fell_back_to_cpu_encoder",
    chunk_codecs: ["libx264", "libx264", "libx264", "libx264"],
  });

  assert.deepEqual(summarizeChunkEncoders(allCpu, false), {
    encoder_used: "libx264",
    encoder_mismatch: false,
    gpu_fallback_reason: null,
    chunk_codecs: ["libx264", "libx264", "libx264", "libx264"],
  });
});

test("transformGpuEncoderSource rewrites all 5 hooks and rejects missing anchors", () => {
  assert.throws(() => transformGpuEncoderSource("const x = 1;"), /nvenc_guard_runtime_hook_missing/);

  if (!existsSync(REAL_GPU_ENCODER_PATH)) {
    return;
  }
  const source = readFileSync(REAL_GPU_ENCODER_PATH, "utf8");
  const transformed = transformGpuEncoderSource(source);
  assert.match(transformed, /HF_GPU_PROBE_TIMEOUT_MS/);
  assert.match(transformed, /media8\.verified-gpu-encoder/);
  assert.match(transformed, /media8\.verified-nvenc-presets/);
  assert.doesNotMatch(transformed, /Promise\.all\(candidates\.map/);
});

test("installNvencGuard short-circuits probes when preverified and enforces SHA-256 against real gpuEncoder.js", { skip: !existsSync(REAL_GPU_ENCODER_PATH) }, () => {
  const gpuUrl = pathToFileURL(REAL_GPU_ENCODER_PATH).href;

  const okScript = `
    import { installNvencGuard } from ${JSON.stringify(GUARD_URL)};
    const guard = installNvencGuard({
      verifiedGpuEncoder: "nvenc",
      verifiedNvencPresets: ["p1", "p4", "p7"],
    });
    const mod = await import(${JSON.stringify(gpuUrl)});
    const t0 = Date.now();
    const enc = await mod.getCachedGpuEncoder();
    const presets = [...(await mod.getCachedNvencPresets())];
    const elapsed = Date.now() - t0;
    const seen = [];
    const selected = await mod.selectUsableGpuEncoder(["nvenc", "vaapi", "qsv", "amf"], async (c) => {
      seen.push(c);
      return c === "nvenc";
    });
    console.log(JSON.stringify({ ready: guard.ready(), enc, presets, elapsed, selected, seen }));
  `;
  const okRun = spawnSync(process.execPath, ["--input-type=module", "-e", okScript], { encoding: "utf8" });
  assert.equal(okRun.status, 0, okRun.stderr);
  const parsed = JSON.parse(okRun.stdout.trim());
  assert.equal(parsed.ready, true);
  assert.equal(parsed.enc, "nvenc");
  assert.deepEqual(parsed.presets, ["p1", "p4", "p7"]);
  assert.equal(parsed.selected, "nvenc");
  assert.deepEqual(parsed.seen, ["nvenc"]);
  assert.ok(parsed.elapsed < 500, `Expected preverified shortcut, took ${parsed.elapsed}ms`);

  const badShaScript = `
    import { installNvencGuard } from ${JSON.stringify(GUARD_URL)};
    installNvencGuard({ expectedSha256: "0".repeat(64) });
    await import(${JSON.stringify(gpuUrl)});
  `;
  const badRun = spawnSync(process.execPath, ["--input-type=module", "-e", badShaScript], { encoding: "utf8" });
  assert.notEqual(badRun.status, 0);
  assert.match(badRun.stderr, /nvenc_guard_runtime_version_unverified/);
  assert.equal(GPU_ENCODER_SHA256.length, 64);
});
