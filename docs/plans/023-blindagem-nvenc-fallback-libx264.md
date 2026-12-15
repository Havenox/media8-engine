# Plano 023 — Diagnóstico Forense e Blindagem NVENC contra Fallback Silencioso para `libx264`

- **Status:** Concluído (`2026-12-15`) — implantado e validado em produção ([Registro de implantação](../implementations/plano-023-blindagem-nvenc-fallback-libx264.md))
- **Data:** `2026-12-15`
- **Origem:** Prioridade 2A derivada do [Plano 021](021-serializacao-render-hf-4-workers.md)
- **Contrato aplicável:** Regra **GPU / CUDA / NVENC FIRST** ([AGENTS.md](../../AGENTS.md)) — executar H.264 com NVENC primeiro e registrar `encoder_used` e `gpu_fallback_reason` ao recorrer à CPU.
- **Runtime alvo:** `hf-renderer` nativo Windows (`:9847`, Node `v22.23.4`, `@hyperframes/producer` + `@hyperframes/engine`, `Gyan.FFmpeg 8.1.1-full_build`, RTX 5070 12 GB).
- **Digests SHA-256 de referência (runtime instalado):**
  - `@hyperframes/engine/dist/utils/gpuEncoder.js`: `f800fa1009e81a90934f53211b65685f5dfb3a3cba6b2aaeeb2ac452176b7708`
  - `renderer/entrypoint.mjs`: `022ab8e584109d91a08e96c5f80f5fedd6e9475e5e172d6c0bd9028a9bcc0ed4`
  - `renderer/chunk-worker.mjs`: `5b77ad293bc2b633986075acf61b10220690652859b418f781c8756e1316652b`

---

## 1. Resumo Executivo da Descoberta

A inspeção somente leitura em `engine_jobs.db`, nos MP4s finais em `D:\M8StudioData\projects` e no código-fonte de `@hyperframes/engine` e `@hyperframes/producer` revelou um bug estrutural silencioso com impacto muito além de apenas 3 projetos:

1. **Incidência na telemetria:** nos últimos **60 renders concluídos**, **22 (`36,7%`)** reportaram `encoder.codec = "libx264"` (CPU) — incluindo vários renders **solo**, sem nenhuma concorrência de `render_hf` (`38c3abe3`, `2785fcd1`, `b2a4de38`, `9904c3d1`, `a7bb12a4`, `72b23797`).
2. **Subnotificação sistemática no `entrypoint.mjs`:** a função `aggregateChunkPerf()` (`entrypoint.mjs:344-350`) preenche `encoder: first.encoder`, reportando **somente o encoder do Chunk 0** e ocultando fallbacks nos Chunks 1, 2 ou 3 (ex.: `ed5d6cf4` reportado como `h264_nvenc` gastou `70,6 s` de `encodeMs` no Chunk 1 e `60,2 s` no Chunk 3; `91bbab0f` gastou `84,7 s` no Chunk 1; `e2bf10b6` gastou `42,7 s` no Chunk 1).
3. **Mistura de `libx264` e `h264_nvenc` no mesmo MP4 final:** a inspeção direta das assinaturas `x264 - core` nos MP4s entregues provou que chunks codificados em CPU (`libx264`) e chunks em GPU (`h264_nvenc`) estão sendo **concatenados no mesmo arquivo** via `ffmpeg -f concat -c copy`.

---

## 2. Evidências Forenses

### 2.1 Evidência no Bitstream dos MP4s Entregues (`x264 - core`)

| Projeto | Arquivo | Tamanho | Chunks `x264` no bitstream | Posições no arquivo | `encodeMs` por chunk (telemetria) |
|---|---|---:|---:|---|---|
| `14122026-lorena-trafego-s8-...` | `final.mp4` | 77,2 MB | **1 de 4** | `0,1%` | Chunk 0: **55,1 s** · Chunks 1–3: `9,1 / 17,0 / 17,1 s` (`0c311d7f`) |
| `14122026-barbara-teles-reels-...` | `final.mp4` | 78,7 MB | **1 de 4** | `0,1%` | Chunk 0: **51,6 s** · Chunks 1–3: `23,5 / 32,8 / 21,5 s` (`6c269220`) |
| `popcine-silo144-doc` *(solo)* | `final.mp4` | 48,9 MB | **1 de 4** | `0,1%` | Chunk 0: **41,5 s** · Chunks 1–3: `8,8 / 8,5 / 11,5 s` (`38c3abe3`) |
| `14122026-diego-castro-reels-s17-...` | `final.mp4` | 32,8 MB | **3 de 4** | `0,2%`, `21,7%`, `47,2%` | Chunks 0–2: **38,8 / 52,6 / 53,9 s** · Chunk 3: `9,8 s` (`79b66504`) |
| `dark-winden-popcine` *(solo)* | `final.mp4` | 6,5 MB | **4 de 4** | `0,7%`, `32,4%`, `63,0%`, `81,7%` | `40,9 / 20,6 / 24,4 / 29,1 s` (`2785fcd1` / `cefe3c53`) |
| `dark-winden-popcine` *(mesmo projeto)* | `dark-brender.mp4` | 10,3 MB | **0 de 4** | — *(100% NVENC)* | `18,6 / 10,2 / 9,9 / 9,1 s` (`ef70d026`) |

### 2.2 Padrão de Contenção nos Logs de `encodeMs` vs `captureMs`

| Job (`id`) | Codec reportado | `encodeMs` por chunk `[c0, c1, c2, c3]` | `captureMs` por chunk `[c0, c1, c2, c3]` | Leitura |
|---|---|---|---|---|
| `d781a346` (`podcast-dra.-danielle`) | `h264_nvenc` | `4,6 / 4,2 / 3,7 / 3,7 s` | `44,7 / 42,1 / 47,6 / 42,6 s` | **Referência 4/4 NVENC** (~4 s/chunk) |
| `38c3abe3` (`popcine-silo144-doc`, solo) | `libx264` | **`41,5`** `/ 8,8 / 8,5 / 11,5 s` | `61,9 / 98,0 / 98,1 / 88,5 s` | Chunk 0 caiu para CPU; 1–3 rodaram em NVENC |
| `9ecc0855` (`popcine-westworld`) | `libx264` | **`40,0`** `/ 12,6 / 12,6 / 10,1 s` | `59,1 / 85,5 / 85,8 / 77,3 s` | Chunk 0 em CPU; 1–3 em NVENC |
| `0c311d7f` (`lorena-trafego-s8`) | `libx264` | **`55,1`** `/ 9,1 / 17,0 / 17,1 s` | `104,9 / 127,2 / 84,9 / 81,5 s` | Chunk 0 em CPU; 1–3 em NVENC |
| `6c269220` (`barbara-teles`) | `libx264` | **`51,6`** `/ 23,5 / 32,8 / 21,5 s` | `84,1 / 175,2 / 117,1 / 88,5 s` | Chunk 0 em CPU |
| `ed5d6cf4` (`barbara-teles`) | `h264_nvenc` *(mascarado)* | `16,4 /` **`70,6`** `/ 23,5 /` **`60,2 s`** | `95,2 / 191,4 / 109,6 / 103,1 s` | Chunk 0 em NVENC mascarou Chunks 1 e 3 lentos |
| `91bbab0f` (`lorena-trafego-s8`) | `h264_nvenc` *(mascarado)* | `21,0 /` **`84,7`** `/ 32,4 / 29,0 s` | `107,4 / 199,7 / 102,9 / 97,5 s` | Chunk 0 em NVENC mascarou Chunk 1 lento |

---

## 3. Causa Raiz Exata no Código

A falha não está na RTX 5070 nem nos parâmetros enviados pela `media8-engine` (`clients.py:494` envia `"gpu": True` sempre que `gpu=True`). A cadeia exata ocorre dentro de `@hyperframes/engine/dist/utils/gpuEncoder.js`:

1. **Cada chunk é um processo Node isolado (`chunk-worker.mjs`):** a variável de módulo `let cachedGpuEncoder = undefined` (`gpuEncoder.js:76`) inicia vazia em **todos os 4 chunks**.
2. **4 probes `ffmpeg.exe` disparados em paralelo por chunk:** o build instalado (`Gyan.FFmpeg 8.1.1-full_build`) compila 4 candidatos H.264 de GPU (`h264_nvenc`, `h264_vaapi`, `h264_qsv`, `h264_amf`). Ao chamar `detectGpuEncoder()`, `selectUsableGpuEncoder()` (`gpuEncoder.js:32-47`) usa **`Promise.all(...)`**, abrindo **4 processos `ffmpeg.exe` simultaneamente** — sendo 3 deles inutilizáveis no host NVIDIA (`vaapi` exit `-40`, `qsv` exit `-1313558101`, `amf` exit `-1313558101`).
3. **Timeout rígido de apenas `2.000 ms` (`GPU_PROBE_TIMEOUT_MS = 2000`, `gpuEncoder.js:27`):** cada `ffmpeg.exe` tem no máximo 2 segundos para carregar o binário `full_build`, inicializar `nvEncodeAPI64.dll`, criar o filtro `lavfi` e codificar 1 frame `320×240` (e o mesmo deadline de `2.000 ms` é usado em `readNvencPresets()` na linha `288`).
4. **Por que o Chunk 0 é o mais atingido:**
   - Em repouso e prioridade `Normal`, o probe de `h264_nvenc` levou **`261–290 ms`** em benchmark controlado.
   - Porém, em produção, `run-native.ps1` inicia o renderer em **`BelowNormal`**, herdado por todos os `chunk-worker.mjs` e seus `ffmpeg.exe`.
   - O Chunk 0 dispara antes (`cache_ready`), captura menos frames ou termina a captura exatamente quando os **Chunks 1, 2 e 3 estão no pico máximo** de CPU e I/O (3 Chromiums + 3 mixagens de áudio + extração/escrita em disco).
   - Sob contenção em `BelowNormal`, os 4 processos `ffmpeg.exe` do probe do Chunk 0 ultrapassam `2.000 ms` → `ManagedChildProcess` envia `SIGTERM` (`reason: "deadline"`).
5. **Cache permanente de `null` e silêncio absoluto:**
   - `canUseGpuEncoderOnce()` retorna `false`, `selectUsableGpuEncoder()` resolve para `null`, e `getCachedGpuEncoder()` (`gpuEncoder.js:78`) **armazena `null` em cache** (só limpa `cachedGpuEncoder = undefined` em `.catch(...)`, nunca quando resolve `null`).
   - `buildEncoderArgs()` vê `shouldUseGpu = useGpu && gpuEncoder !== null` → `false` → cai para `libx264`.
   - `logGpuProbeFailure()` (`gpuEncoder.js:179-195`) só emite log se `HYPERFRAMES_DEBUG_GPU_PROBE` for `"1"` ou `"true"` — por isso o fallback ocorre **sem nenhum aviso nos logs**.

```mermaid
flowchart TD
    subgraph Atual["Fluxo Atual (Com Falha Intermitente)"]
        A1["chunk-worker (BelowNormal) termina captura durante pico dos demais chunks"] --> A2["detectGpuEncoder() spawna 4x ffmpeg.exe em Promise.all (nvenc, vaapi, qsv, amf)"]
        A2 --> A3["GPU_PROBE_TIMEOUT_MS = 2000ms estoura sob disputa CPU/I/O"]
        A3 --> A4["getCachedGpuEncoder() faz cache permanente de null (sem log)"]
        A4 --> A5["Chunk encoda em libx264 (CPU) e concatena via -c copy com chunks NVENC"]
    end

    subgraph Solucao["Fluxo-Alvo Plano 023 (Blindagem NVENC)"]
        B1["Boot de entrypoint.mjs: pré-valida h264_nvenc (15s timeout) + presets p1..p7 uma única vez"] --> B2["Payload do chunk-worker recebe verifiedGpuEncoder='nvenc' e presets"]
        B2 --> B3["nvenc-guard.mjs (registerHooks + SHA-256) injeta cache pré-validado (0 probes por chunk)"]
        B3 --> B4["Telemetria por chunk + HF_REQUIRE_NVENC=true impede mistura silenciosa CPU+GPU"]
    end
```

### 3.1 Achado Secundário: Parâmetro `quality="delivery"` vs `ENCODER_PRESETS`

Durante a inspeção identificou-se também que `clients.py:465` envia `quality: "delivery"`, valor inexistente em `ENCODER_PRESETS` (`draft: 28`, `standard: 18`, `high: 15` em `chunkEncoder.js:26-30`). Quando `ENCODER_PRESETS["delivery"]` retorna `undefined`, `buildEncoderArgs()` aplica os defaults `preset="medium"` e `quality=23` (`-cq 23` no `h264_nvenc` / `-crf 23` no `libx264`), em vez de `standard` (`18`).

- **Decisão no Plano 023:** **não alterar** `quality="delivery"` neste plano, pois mudar `-cq 23` → `-cq 18` altera bitrate e tamanho final dos MP4s de produção e exige decisão editorial explícita.

### 3.2 Presets NVENC Confirmados no Build Instalado (`Gyan.FFmpeg 8.1.1-full_build`)

Consulta direta a `ffmpeg.exe -hide_banner -h encoder=h264_nvenc` confirmou suporte nativo aos presets `p1`..`p7` (default `p4` = medium), além dos aliases legados (`default`, `slow`, `medium`, `fast`, `hp`, `hq`, `bd`, `ll`, `llhq`, `llhp`, `lossless`, `losslesshp`).

---

## 4. Solução Arquitetural (Zero Edição em `node_modules`)

Seguindo o padrão já validado no [Plano 013B](../implementations/plano-013b-checkpoints-diretos-e-renderer.md) (`checkpoint-preroll.mjs` via `registerHooks` de `node:module` em Node `v22.23.4`, protegido por `SOURCE_SHA256` e versionado em `scripts/hf_renderer_nvenc/`):

### Camada 1 — Pré-validação Única no Boot (`entrypoint.mjs`)
- No boot do servidor `:9847` (em repouso), executar **1 única vez** o probe real de `h264_nvenc` (`320×240`, timeout `15.000 ms`, até 2 tentativas) e ler `ffmpeg -h encoder=h264_nvenc` para capturar os presets `p1..p7`.
- Expor em `GET /health`: `nvencVerified`, `nvencPresetsCount` e `nvencGuardProtocol: 1`.
- Passar `verifiedGpuEncoder: "nvenc"` e `verifiedNvencPresets: [...]` no `payload` JSON de cada `chunk-worker.mjs` quando `useGpu === true` e `nvencVerified === true`.

### Camada 2 — Adaptador `nvenc-guard.mjs` via `node:module` `registerHooks` (`chunk-worker.mjs`)
- Instalado no `chunk-worker.mjs` antes do `import("@hyperframes/producer")`.
- Verifica `SOURCE_SHA256 === f800fa1009e81a90934f53211b65685f5dfb3a3cba6b2aaeeb2ac452176b7708` de `@hyperframes/engine/dist/utils/gpuEncoder.js` (falha explícita `nvenc_guard_runtime_version_unverified` se um upgrade futuro do pacote alterar o arquivo, mantendo `node_modules` intacto).
- Aplica três proteções em memória:
  1. Se `globalThis[Symbol.for('media8.verified-gpu-encoder')] === 'nvenc'` e `verifiedNvencPresets` estiver populado, `getCachedGpuEncoder()` e `getCachedNvencPresets()` retornam imediatamente os valores validados — **zero subprocessos `ffmpeg` de probe por chunk**.
  2. No fallback dinâmico (caso não pré-validado), eleva `GPU_PROBE_TIMEOUT_MS` de `2.000` para `15.000 ms`, avalia `nvenc` sequencialmente antes de `vaapi`/`qsv`/`amf` e **nunca** faz cache permanente de `null` em caso de timeout.
  3. Loga explicitamente qualquer falha de probe mesmo sem variável de debug.

### Camada 3 — Telemetria por Chunk, Guarda de Mismatch e Política `NVENC FIRST`
- Em `C:\Users\Havenox\aplicacoes\hyperframes\.env`: habilitar `HYPERFRAMES_DEBUG_GPU_PROBE=1` e `HF_REQUIRE_NVENC=true`.
- Em `entrypoint.mjs` (`aggregateChunkPerf`):
  - Preservar `encoder: d.perf?.encoder` dentro de cada entrada de `perf.chunks[i]`.
  - Emitir `encoder_used` (resumo de todos os chunks), `encoder_mismatch: boolean` e `gpu_fallback_reason` (`null` quando `4/4` `h264_nvenc`).
  - Quando `HF_REQUIRE_NVENC=true` e `gpu !== false`: se algum chunk cair para `libx264`, falhar explicitamente (após 1 retry opcional em NVENC) em vez de concatenar silenciosamente CPU + GPU com `-c copy`.
- Em `media8-engine` ([clients.py](../../src/media8_engine/clients.py)): propagar `encoder_used`, `encoder_mismatch` e `gpu_fallback_reason` nos metadados e logs do render, cumprindo integralmente o contrato **NVENC FIRST** do `AGENTS.md`.

---

## 5. Fases de Execução e Portões

### Fase 1 — Artefatos Versionados e Testes Node do `nvenc-guard`
- [x] **1.1** Criar `scripts/hf_renderer_nvenc/` contendo `nvenc-guard.mjs`, patches de `entrypoint.mjs` e `chunk-worker.mjs`, e `sha256.json`.
- [x] **1.2** Adicionar testes unitários Node validando: verificação de `SOURCE_SHA256`, curto-circuito sem probe quando pré-validado, elevação de timeout + não-cache de `null` no caminho dinâmico, e detecção de `encoder_mismatch` em `aggregateChunkPerf`.

### Fase 2 — Telemetria na `media8-engine`
- [x] **2.1** Atualizar `src/media8_engine/clients.py` para registrar `encoder_used`, `encoder_mismatch` e `gpu_fallback_reason` a partir do payload retornado pelo `hf-renderer`.
- [x] **2.2** Adicionar testes em `tests/` cobrindo extração e propagação de `encoder_used` / `gpu_fallback_reason` (com bump SemVer adequado em `__init__.py` conforme `AGENTS.md`).

### Fase 3 — Cutover Seguro em Produção
- [x] **3.1** Dupla checagem de ociosidade (`busy=false`, `waiting=0`, `activeRenders=0`, `activeChunkSlots=0`) e backup verificado com SHA-256 em `C:\Users\Havenox\backups\media8\plano-023-<YYYYMMDD-HHMMSS>\`.
- [x] **3.2** Aplicar patches em `C:\Users\Havenox\aplicacoes\hyperframes\renderer\` validando hashes `before`/`after`, adicionar `HYPERFRAMES_DEBUG_GPU_PROBE=1` e `HF_REQUIRE_NVENC=true` em `C:\Users\Havenox\aplicacoes\hyperframes\.env`, e reiniciar `HyperFrames-Renderer-Native` (preservando `hf-studio` `:3010`).
- [x] **3.3** Publicar atualização da `media8-engine` (commit + push → `git pull --ff-only` → `docker compose up -d --no-deps --force-recreate media8-engine`) e validar `pytest` isolado (`100%` verde) + `m8.py check` (`7/7` satélites).

### Fase 4 — Validação Real em Produção
- [x] **4.1** Executar renders/lote real após o cutover e verificar:
  - `perf.chunks[0..3]` todos com `encoder.codec == "h264_nvenc"` e `encoder_mismatch == false`;
  - `0` ocorrências de `x264 - core` nos MP4s entregues;
  - `encodeMs` do Chunk 0 normalizado na faixa NVENC (`~4–20 s`, sem picos de `40–85 s` de `libx264`).

### Fase 5 — Encerramento Documental
- [x] **5.1** Criar estudo de caso `docs/implementations/plano-023-blindagem-nvenc-fallback-libx264.md`, atualizar índices na engine e atualizar fichas/save-state/action-log em `G:\DEV\Havenox-PC\`.

---

## 6. Procedimento de Rollback

1. Aguardar dupla checagem de ociosidade (`:8780/v1/scheduler` e `:9847/health`).
2. Restaurar `entrypoint.mjs`, `chunk-worker.mjs` e `hyperframes/.env` a partir de `C:\Users\Havenox\backups\media8\plano-023-<timestamp>\` conferindo SHA-256, e remover `nvenc-guard.mjs`.
3. Reverter `media8-engine` via `git checkout` / `rollback-pre-plano023` se aplicável e reiniciar `HyperFrames-Renderer-Native`.
