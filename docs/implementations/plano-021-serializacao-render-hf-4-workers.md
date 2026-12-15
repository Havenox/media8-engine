# Implantação do Plano 021 — Serialização do `render_hf` (`1×4` GPU Workers Dedicados)

- **Data:** `2026-12-15 01:02–01:08 (BRT)`
- **Especificação:** [Plano 021](../plans/021-serializacao-render-hf-4-workers.md)
- **Versões mantidas em produção:**
  - `media8-engine`: **`1.11.0`** (sem alteração de código-fonte nem bump SemVer)
  - `media8-engine-client`: **`1.6.0`** (`min_server_version: 1.9.0`, `min_client_version: 1.0.0`, compatível)
  - `hf-renderer`: wrapper nativo Windows (`entrypoint.mjs` + `chunk-worker.mjs`, `checkpointProtocol: 1`)
- **Backup verificado (SHA-256):** `C:\Users\Havenox\backups\media8\plano-021-20261215-010211`
  - `HyperFrames-Renderer-Native.xml`: `d520e75c55a389499d56ad0695c717250864faf396deadc9f6b8ea930f764518`
  - `hyperframes.env.bak`: `ac8d977c582f5afd8de46a5a4464e6416b6115000db4e36dca8abff1e3e7fc48`
  - `media8-engine.env.bak`: `3c2475a2588a79c2c5a051642ee80838a43ca3e09e8594cbec9db0dbf95cba71`

---

## 1. Alterações Aplicadas em Produção

| Serviço / Arquivo | Variável | Antes | Depois | Container / Processo |
|---|---|---:|---:|---|
| `C:\Users\Havenox\aplicacoes\media8-engine\.env` | `SCHEDULER_MAX_RENDER_HF` | `2` | **`1`** | Container `media8-engine` recriado (`e39a63341f26` → `ddbbb378f618`, `:8780`) |
| `C:\Users\Havenox\aplicacoes\hyperframes\.env` | `PRODUCER_MAX_CONCURRENT_RENDERS` | `2` | **`1`** | Tarefa `HyperFrames-Renderer-Native` reiniciada (PID `4140` → **`61016`**, `:9847`) |
| `C:\Users\Havenox\aplicacoes\hyperframes\.env` | `PRODUCER_MAX_CHUNK_PROCESSES` | `4` | `4` *(mantido)* | 4 slots dedicados ao único `render_hf` ativo |
| `C:\Users\Havenox\aplicacoes\media8-engine\.env` | `SCHEDULER_MAX_NVENC_FAST` | `4` | `4` *(mantido)* | Paralelismo FFmpeg puro preservado |

---

## 2. Portões e Validação Executados

1. **Pré-checagem dupla de ociosidade (`01:02 BRT`, intervalo `6s`):**
   - `GET http://localhost:8780/v1/scheduler`: `busy=False`, `waiting=0`, `active=0` em ambas as leituras.
   - `GET http://localhost:9847/health`: `activeRenders=0`, `activeChunkSlots=0` e `0` processos `chrome-headless-shell.exe` em ambas as leituras.
2. **Validação da `media8-engine` (`:8780`):**
   - Recriação exclusiva (`docker compose up -d --no-deps --force-recreate media8-engine`).
   - `GET http://localhost:8780/health` → `status: "ok"`, `engine_version: "1.11.0"`, `vram_budget_mb: 9500`, `ram_budget_mb: 13500`.
   - `GET http://localhost:8780/v1/scheduler` → `pool_limits.render_hf: 1`, `render_hf_effective: 1`, `render_hf_reason: "configured"`, `pool_limits.nvenc_fast: 4`.
   - **Suíte isolada `pytest` no container** (diretório temporário `mktemp -d`, `SCHEDULER_VRAM_BUDGET_MB=10500`, `unset MEDIA_PORTARIA_ENV_FILE MEDIA_PORTARIA_AUDIO_POLICY`): **`226 passed` in `73.87s`**. *(Nota: na execução anterior sem `unset MEDIA_PORTARIA_AUDIO_POLICY`, 225/226 passaram e `test_opus_flag_and_warm_reuse` herdou `role_based` do ambiente do container; ao isolar a variável, toda a suíte passou 226/226).*
3. **Validação do `hf-renderer` nativo (`:9847`):**
   - Encerrado exclusivamente o processo `node.exe entrypoint.mjs` anterior (PID `4140`) e iniciada a tarefa `HyperFrames-Renderer-Native`.
   - Novo processo: **PID `61016`** (`"C:\Program Files\nodejs\node.exe" entrypoint.mjs`, iniciado em `2026-12-15T01:06:30-03:00`, `PriorityClass: BelowNormal`, `HF_CHROME_MEMORY_SAMPLER=false`).
   - `GET http://localhost:9847/health` → `status: "ok"`, `checkpointProtocol: 1`, `mode: "native-win32"`, `browserGpuMode: "hardware"`, `windowsBeginFrame: "true"`, `maxConcurrentRenders: 1`, `maxChunkProcesses: 4`, `maxWorkers: "1"`, `ffmpegNvenc: true`, `activeRenders: 0`, `activeChunkSlots: 0`.
   - `GET http://localhost:3010/health` (`hf-studio`) → `status: "ok"`, `61` projetos, container `ee7d10952aec` intacto sem reinício.
4. **Validação ponta-a-ponta e cliente CLI:**
   - `GET http://localhost:8780/v1/satellites` → **`7/7` satélites** com HTTP `200` (`bgremover`, `whisperx`, `rea_video`, `hf_studio`, `hf_renderer`, `downloader`, `voicebox`).
   - `python G:\DEV\Media8\media8-engine-client\m8.py check` → `ok: true`, `compatible: true`, `satellites_ok: true`, `client_version: "1.6.0"`, `engine_version: "1.11.0"`, `pool_limits.render_hf: 1`.
5. **Observação de lote real (Fase 4.2):**
   - Pendente de acompanhamento no próximo lote real submetido em produção para registrar a comparação antes vs. depois de FPS efetivo, `capAvgMs` e ausência de `capture_disk stalled`.

---

## 3. Auditoria de Integridade (Antes vs. Depois)

| Item | Antes do Cutover | Depois do Cutover |
|---|---|---|
| **Containers ativos** | 13 (`media8-engine` = `e39a63341f26`) | 13 (`media8-engine` = `ddbbb378f618`; demais 12 com IDs e uptimes preservados) |
| **Projetos HOT (`D:\M8StudioData\projects`)** | 195 | **195** |
| **SQLite (`engine_jobs.db`)** | `quick_check=ok`, `989` jobs | **`quick_check=ok`, `989` jobs** |
| **Satélites (`:8780/v1/satellites`)** | 7/7 online (`render_hf=2`) | **7/7 online (`render_hf=1`, `nvenc_fast=4`)** |
| **Renderer nativo (`:9847`)** | PID `4140` (`maxConcurrentRenders=2`, `maxChunkProcesses=4`) | **PID `61016`** (`maxConcurrentRenders=1`, `maxChunkProcesses=4`, `BelowNormal`) |

---

## 4. Procedimento de Reversão

1. Confirmar duas leituras ociosas consecutivas (`busy=false`, `waiting=0` em `:8780/v1/scheduler` e `activeRenders=0`, `activeChunkSlots=0` em `:9847/health`).
2. Restaurar `media8-engine.env.bak` e `hyperframes.env.bak` de `C:\Users\Havenox\backups\media8\plano-021-20261215-010211` validando contra `sha256.txt`.
3. Recriar somente `media8-engine` (`docker compose up -d --no-deps --force-recreate media8-engine`) e reiniciar somente o processo `node.exe entrypoint.mjs` via `Start-ScheduledTask -TaskName HyperFrames-Renderer-Native`.
4. Confirmar retorno de `pool_limits.render_hf=2` e `maxConcurrentRenders=2`.
