# Implantação do Plano 023 — Blindagem NVENC contra Fallback Silencioso para `libx264`

- **Data:** `2026-12-15 01:24–01:33 (BRT)`
- **Especificação:** [Plano 023](../plans/023-blindagem-nvenc-fallback-libx264.md)
- **Revisões implantadas em produção:**
  - `media8-engine`: **`1.11.1`** (commit `5bd3a1e`, anterior `03d5439` `1.11.0`)
  - `media8-engine-client`: **`1.6.0`** (`min_server_version: 1.9.0`, `min_client_version: 1.0.0`, compatível)
  - `hf-renderer`: wrapper nativo Windows (`PID 65252`, `checkpointProtocol: 1`, `nvencGuardProtocol: 1`, `nvencVerified: true`, `nvencPresetsCount: 19`, `requireNvenc: true`)
- **Backup e tag de rollback verificados:**
  - Backup completo SHA-256: `C:\Users\Havenox\backups\media8\plano-023-20261215-012413` (`entrypoint.mjs`, `chunk-worker.mjs`, `hyperframes.env.bak`, `HyperFrames-Renderer-Native.xml`, `media8-engine.env.bak`, `engine_jobs.db.bak`, `prod-engine-head.txt`, `sha256.txt`)
  - Tag Docker: `m8-media8-engine:rollback-pre-plano023`
- **Manifesto SHA-256 dos artefatos do `hf-renderer` ([sha256.json](../../scripts/hf_renderer_nvenc/sha256.json)):**
  - `gpuEncoder.js` (esperado em `node_modules`): `f800fa1009e81a90934f53211b65685f5dfb3a3cba6b2aaeeb2ac452176b7708`
  - `entrypoint.mjs`: `022ab8e584109d91a08e96c5f80f5fedd6e9475e5e172d6c0bd9028a9bcc0ed4` → `e0432966a18c8ce22fa169b4dd364bbb875fbf553964218605bff9814de0afeb`
  - `chunk-worker.mjs`: `5b77ad293bc2b633986075acf61b10220690652859b418f781c8756e1316652b` → `d9d158ca96daf7649f77a9268012a243f1b6ace54ec104b9773c3347437b0585`
  - `nvenc-guard.mjs`: `1fde073a376a6aca81563c1a0dd138c8f0b0c05a127cdbf13b222c4e121497a0`

---

## 1. O Que Foi Entregue

1. **Pré-validação NVENC no boot (`entrypoint.mjs`):** ao subir `:9847`, testa `h264_nvenc` (320×240, timeout `15.000 ms`, até 2 tentativas) e lê `ffmpeg -h encoder=h264_nvenc` (`19` presets, incluindo `p1..p7`), expondo `nvencGuardProtocol: 1`, `nvencVerified`, `nvencPresetsCount` e `requireNvenc` em `/health` e enviando `verifiedGpuEncoder` / `verifiedNvencPresets` aos `chunk-worker.mjs`.
2. **Adaptador em memória `nvenc-guard.mjs` via `node:module` `registerHooks` (`chunk-worker.mjs`):** valida o `SOURCE_SHA256` de `@hyperframes/engine/dist/utils/gpuEncoder.js` sem tocar `node_modules` em disco, injeta diretamente o encoder e presets pré-validados (**zero probes `ffmpeg` por chunk**), eleva o timeout dinâmico de `2.000 ms` → `15.000 ms`, serializa candidatos (`nvenc` primeiro), impede cache permanente de `null` e habilita diagnóstico de probe por padrão.
3. **Guarda de mismatch e telemetria `NVENC FIRST`:**
   - `entrypoint.mjs`: registra `encoder` por chunk em `perf.chunks[i]`, emite `encoder_used`, `encoder_mismatch`, `gpu_fallback_reason` e `chunk_codecs`, e bloqueia qualquer fallback CPU ou concatenação mista quando `HF_REQUIRE_NVENC=true` e `gpu !== false`.
   - `media8-engine 1.11.1` ([clients.py](../../src/media8_engine/clients.py)): `_producer_performance()` e `render_project_via_hf()` propagam `encoder` por chunk, `encoder_used`, `encoder_mismatch` e `gpu_fallback_reason`, com log `WARNING` explícito em caso de desvio.

---

## 2. Portões e Testes Executados

| Portão | Escopo | Resultado |
|---|---|---|
| **Testes unitários Node (`verify-nvenc-guard.mjs`)** | `parseNvencPresetNamesFromHelp`, `summarizeChunkEncoders`, `transformGpuEncoderSource`, `installNvencGuard` contra `gpuEncoder.js` real + bloqueio SHA-256 inválido | **`4/4 passed`** (`825 ms`) |
| **Suíte isolada `pytest` (`media8-engine 1.11.1`)** | Container `media8-engine` (`1f9c39477c19`) com `mktemp -d`, `SCHEDULER_VRAM_BUDGET_MB=10500`, `unset MEDIA_PORTARIA_ENV_FILE MEDIA_PORTARIA_AUDIO_POLICY` | **`230 passed`** (`162.01 s`) |
| **Saúde pós-cutover** | `GET :9847/health`, `GET :8780/health`, `GET :3010/health`, `GET :8780/v1/satellites` e `m8.py check` | **`7/7` satélites `200 OK`**, `ok: true`, `compatible: true`, `hf-studio` `ee7d10952aec` intacto |

---

## 3. Validação Real em Produção (Render 4-Chunks `dark-winden-popcine/hf`)

Ensaio executado diretamente em `POST http://127.0.0.1:9847/render` (`quality: "delivery"`, `gpu: true`, saída efêmera server-named removida após inspeção, sem alterar nenhum arquivo de `D:\M8StudioData\projects\dark-winden-popcine`):

| Métrica | Antes (`2785fcd1` / `cefe3c53`, `final.mp4`) | Depois (Plano 021 + Plano 023) |
|---|---|---|
| **Encoder reportado (`encoder_used`)** | `libx264` | **`h264_nvenc`** (`preset: p4`) |
| **`encoder_mismatch` / `gpu_fallback_reason`** | *(não existia)* | **`false`** / **`null`** |
| **Codecs dos 4 chunks (`chunk_codecs`)** | `4/4 libx264` | **`["h264_nvenc", "h264_nvenc", "h264_nvenc", "h264_nvenc"]`** |
| **`encodeMs` por chunk `[c0, c1, c2, c3]`** | `40,9 / 20,6 / 24,4 / 29,1 s` (`2785fcd1`) | **`9,25 / 11,42 / 10,18 / 10,83 s`** |
| **Ocorrências de `x264 - core` no MP4** | `4` (`0,7%`, `32,4%`, `63,0%`, `81,7%`) | **`0`** |
| **Duração total (`wall`)** | `122,3 s` (`2785fcd1`) / `207,8 s` (`cefe3c53`) | `148,3 s` (`1.338` frames, `4` workers) |
| **Falhas `gpuEncoder` no log pós-teste** | — | **`0`** |

---

## 4. Auditoria de Integridade Pós-Validação

- **Containers ativos:** `13` (`media8-engine` `1f9c39477c19` healthy; `12` demais com mesmos IDs e uptimes).
- **Renderer nativo (`:9847`):** PID `65252` (`BelowNormal`, `activeRenders: 0`, `activeChunkSlots: 0`, `nvencVerified: true`, `nvencPresetsCount: 19`, `requireNvenc: true`).
- **Projetos HOT (`D:\M8StudioData\projects`):** **`195`** (inalterados; MP4 temporário do ensaio removido).
- **SQLite (`engine_jobs.db`):** `PRAGMA quick_check = ok`, **`989` jobs**.

---

## 5. Procedimento de Reversão

1. Confirmar dupla ociosidade (`:8780/v1/scheduler` `busy=false, waiting=0` e `:9847/health` `activeRenders=0, activeChunkSlots=0`).
2. Em `C:\Users\Havenox\aplicacoes\hyperframes\renderer\`: restaurar `entrypoint.mjs`, `chunk-worker.mjs` e `..\.env` a partir de `C:\Users\Havenox\backups\media8\plano-023-20261215-012413` conferindo SHA-256 contra `sha256.txt`, remover `nvenc-guard.mjs` e reiniciar `HyperFrames-Renderer-Native`.
3. Em `C:\Users\Havenox\aplicacoes\media8-engine\`: retornar `git checkout 03d5439` (ou usar tag `m8-media8-engine:rollback-pre-plano023`) e executar `docker compose up -d --no-deps --force-recreate media8-engine`.
