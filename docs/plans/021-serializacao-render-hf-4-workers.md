# Plano 021 — Serialização do `render_hf` (`1×4` GPU Workers Dedicados)

- **Status:** Implantado (`2026-12-15`) — cutover validado; aguardando observação do próximo lote real ([Registro de implantação](../implementations/plano-021-serializacao-render-hf-4-workers.md))
- **Data:** `2026-12-15`
- **Escopo (Prioridade 1):** Ajuste coordenado de concorrência entre `media8-engine` (`SCHEDULER_MAX_RENDER_HF=2` → `1`) e `hf-renderer` nativo (`PRODUCER_MAX_CONCURRENT_RENDERS=2` → `1`), mantendo `PRODUCER_MAX_CHUNK_PROCESSES=4` e `SCHEDULER_MAX_NVENC_FAST=4`. Sem alteração de código-fonte da engine nem bump de versão SemVer (`1.11.0` mantida; cliente `1.6.0` 100% compatível).
- **Alvos operacionais no host:**
  - `C:\Users\Havenox\aplicacoes\media8-engine\.env`
  - `C:\Users\Havenox\aplicacoes\hyperframes\.env`
  - Container `media8-engine` (`:8780`)
  - Tarefa agendada `HyperFrames-Renderer-Native` (`:9847`)
- **Pré-requisito inegociável de cutover:** duas checagens consecutivas (intervalo de 5–10 s) confirmando ociosidade total em `GET http://localhost:8780/v1/scheduler` (`busy == false`, `active == []`, `waiting == 0`) e `GET http://localhost:9847/health` (`activeRenders == 0`, `activeChunkSlots == 0`), além de zero processos `chrome-headless-shell.exe` filhos ativos.

---

## 1. Contexto e Diagnóstico Baseado em Evidências (`2026-12-15`)

### Como o `hf-renderer` realmente escalona workers

O wrapper Windows do `hf-renderer` (`entrypoint.mjs` + `chunk-worker.mjs`) controla a execução com **dois semáforos globais**:

1. `renderQueue = new Semaphore(PRODUCER_MAX_CONCURRENT_RENDERS)` — teto atual em produção: **`2` renders simultâneos**.
2. `chunkSlotPool = new Semaphore(PRODUCER_MAX_CHUNK_PROCESSES)` — teto global de subprocessos em paralelo: **`4` slots no total**.

Ao contrário da impressão visual no dashboard (`"Capturing (4 GPU workers)"` exibido nos dois cards ativos), **não existem 8 workers rodando na GPU**. Os 2 projetos dividem e disputam os mesmos **4 slots globais** de `chunkSlotPool`, enquanto o cronômetro `Decorrido` já corre para ambos mesmo quando um chunk está aguardando slot.

Além disso:
- Cada `chunk-worker.mjs` executa o ciclo completo do seu trecho (`compile` → `video_extract` → `audio_process` → `capture` → `encode` → `assemble`), e no final o `entrypoint.mjs` apenas concatena os MP4s (`ffmpeg -f concat -c copy`).
- Conforme calibrado no [Plano 013B](../implementations/plano-013b-checkpoints-diretos-e-renderer.md), **1 único job com 4 workers** já leva o **NVDEC da RTX 5070 a 88–92% de utilização de pico**, consome até **`~6,5 GiB` de RAM** na árvore e **`~4,4 GiB` de VRAM global**, somado à disputa de CPU no **i5-14400F** (10C/16T com o renderer em prioridade `BelowNormal`) e I/O no SSD SATA `D:\` (`ADATA SU635`).
- O pool `nvenc_fast` (`SCHEDULER_MAX_NVENC_FAST=4`) trata apenas operações de FFmpeg isolado na GPU (cortes, B-rolls, `media8-wave`) e **não** sofre desse gargalo de Chromium/NVDEC/CPU dos chunk-workers.

```mermaid
flowchart TD
    subgraph Atual["Configuração Atual (render_hf=2, maxConcurrentRenders=2)"]
        A1["Job A + Job B admitidos simultaneamente"] --> A2["Disputa pelos mesmos 4 slots globais (chunkSlotPool)"]
        A2 --> A3["Contenção de CPU, NVDEC e SSD D: + compileMs/browserProbeMs inflados"]
        A3 --> A4["3,6–5,6 fps por job, fallbacks para libx264 e falha capture_disk stalled"]
    end

    subgraph Alvo["Configuração-Alvo Plano 021 (render_hf=1, maxConcurrentRenders=1)"]
        B1["1 Job admitido por vez no render_hf"] --> B2["4 slots dedicados em chunkSlotPool (1x4 GPU workers)"]
        B2 --> B3["Sem disputa entre composições + nvenc_fast=4 preservado"]
        B3 --> B4["~10,5–20,7 fps ponta-a-ponta, picos ~16,8 fps e menor latência de entrega"]
    end
```

### Medições Reais de Produção (`engine_jobs.db`, 2026-12-15)

| Cenário | Job (`id`) | Projeto | Frames | Parede (s) | FPS efetivo | `capAvgMs` | Encoder | Observação |
|---|---|---|---:|---:|---:|---:|---|---|
| **2 em paralelo** | `ed5d6cf4` | `14122026-barbara-teles-reels-...` | 1.955 | 369,7 s | 5,29 fps | 246 ms | `h264_nvenc` | Lote concorrente |
| **2 em paralelo** | `e5b11764` | `14122026-diego-castro-reels-s17-...` | 1.928 | 537,4 s | 3,59 fps | 233 ms | **`libx264`** | Fallback CPU sob disputa |
| **2 em paralelo** | `ad78a85e` | `14122026-eliana-mara-reels-s9-...` | 1.913 | 373,6 s | 5,12 fps | 276 ms | `h264_nvenc` | `Σcomp = 233,9 s` |
| **2 em paralelo** | `0697a456` | `14122026-lorena-trafego-s7-...` | 1.550 | 389,3 s | 3,98 fps | 269 ms | **`libx264`** | Fallback CPU sob disputa |
| **2 em paralelo** | `208f78bb` | `14122026-marcella-botteri-reels-s21-...` | 1.490 | 265,9 s | 5,60 fps | 252 ms | `h264_nvenc` | Lote concorrente |
| **2 em paralelo** | `edbbdc86` | `14122026-medinfuse-ara-atuba-reels-s5-...` | 2.098 | 412,0 s | 5,09 fps | 223 ms | **`libx264`** | Fallback CPU sob disputa |
| **2 em paralelo** | `ff95a4e8` | `14122026-medinfuse-guara-reels-s7-...` | 1.579 | 367,3 s | 4,30 fps | 298 ms | `h264_nvenc` | Lote concorrente |
| **2 em paralelo** | `487a9cc8` | `14122026-lorena-trafego-s8-...` | — | 239,7 s *(falha)* | — | — | — | `capture_disk stalled` |
| **1 sozinho (mesmo lote)** | `c4354eed` | `14122026-lorena-trafego-s8-...` | 2.650 | 251,4 s | **10,54 fps** | 201 ms | `h264_nvenc` | Captura solo com picos ~16,8 fps observados em `c3f69a97` |
| **1 sozinho (referência)** | `ef70d026` | `dark-winden-popcine` | 1.338 | 94,3 s | **14,19 fps** | 165 ms | `h264_nvenc` | Sem contenção |
| **1 sozinho (referência)** | `d781a346` | `podcast-dra.-danielle-1-corte-6` | 1.369 | 66,1 s | **20,70 fps** | 124 ms | `h264_nvenc` | Sem contenção |
| **1 sozinho (referência)** | `b13d87` | `panela-pressao-didatico-01` | 1.550 | 95,2 s | **16,28 fps** | 160 ms | `h264_nvenc` | Sem contenção |
| **1 sozinho (referência)** | `a9efb0` | `panela-de-pressao-em-corte` | 1.536 | 93,9 s | **16,35 fps** | 153 ms | `h264_nvenc` | Sem contenção |

**Conclusão diagnóstica:** Com `render_hf=2`, mesmo somando os dois jobs paralelos (`~7–10 fps` combinados), a vazão fica **abaixo** de um único render solo (`10,54–20,70 fps`), além de multiplicar overhead de `compile`/`browserProbe`, induzir fallback para `libx264` em CPU e provocar falhas `capture_disk stalled`.

---

## 2. Alterações Planejadas (Antes → Depois)

| Componente / Arquivo | Variável | Antes (Produção) | Depois (Alvo) | Justificativa |
|---|---|---:|---:|---|
| `C:\Users\Havenox\aplicacoes\media8-engine\.env` | `SCHEDULER_MAX_RENDER_HF` | `2` | **`1`** | Alinha ao default canônico em [config.py](../../src/media8_engine/config.py) e [.env.example](../../.env.example); serializa admissão no pool `render_hf`. |
| `C:\Users\Havenox\aplicacoes\hyperframes\.env` | `PRODUCER_MAX_CONCURRENT_RENDERS` | `2` | **`1`** | Alinha o semáforo `renderQueue` do `hf-renderer` à engine, evitando fila duplicada e disputa no `chunkSlotPool`. |
| `C:\Users\Havenox\aplicacoes\hyperframes\.env` | `PRODUCER_MAX_CHUNK_PROCESSES` | `4` | `4` *(mantido)* | Dedica integralmente os 4 chunk-workers ao único render ativo. |
| `C:\Users\Havenox\aplicacoes\media8-engine\.env` | `SCHEDULER_MAX_NVENC_FAST` | `4` | `4` *(mantido)* | Preserva paralelismo para FFmpeg puro na RTX 5070 (`media8-wave`, cortes, B-rolls). |

**Parâmetros explicitamente preservados (sem alteração):**
- `PRODUCER_MAX_WORKERS=1`, `PRODUCER_BROWSER_GPU_MODE=hardware`, `PRODUCER_WINDOWS_BEGINFRAME=true`, `HF_CHROME_MEMORY_SAMPLER=false`
- `SCHEDULER_VRAM_BUDGET_MB=9500`, `SCHEDULER_RAM_BUDGET_MB=13500`
- `SCHEDULER_WEBGL_EXTRA_VRAM_MB=1500`, `SCHEDULER_WEBGL_EXTRA_RAM_MB=2048`, `SCHEDULER_WEBGL_TIMEOUT_SEC=3600`
- `VISUAL_QA_CAPTURE_MODE=direct_checkpoints`

---

## 3. Fases de Execução e Portões

### Fase 1 — Pré-checagem de Ociosidade e Backup Verificado
- [x] **1.1 Dupla checagem de ociosidade:** executar duas leituras consecutivas (intervalo de 5–10 s) em `GET http://localhost:8780/v1/scheduler` e `GET http://localhost:9847/health` confirmando:
  - `busy == false`, `active == []`, `waiting == 0`
  - `activeRenders == 0`, `activeChunkSlots == 0`
  - Zero processos `chrome-headless-shell.exe` ativos no host.
- [x] **1.2 Backup pré-cutover:** criar `C:\Users\Havenox\backups\media8\plano-021-<YYYYMMDD-HHMMSS>\` contendo:
  - Cópia de `C:\Users\Havenox\aplicacoes\media8-engine\.env` (`media8-engine.env.bak`)
  - Cópia de `C:\Users\Havenox\aplicacoes\hyperframes\.env` (`hyperframes.env.bak`)
  - Exportação XML da tarefa `HyperFrames-Renderer-Native` (`Export-ScheduledTask -TaskName HyperFrames-Renderer-Native`)
  - Manifesto `sha256.txt` gerado via `Get-FileHash -Algorithm SHA256`.

### Fase 2 — Atualização da `media8-engine` (`:8780`)
- [x] **2.1 Edição cirúrgica do `.env`:** alterar apenas `SCHEDULER_MAX_RENDER_HF=2` para `SCHEDULER_MAX_RENDER_HF=1` em `C:\Users\Havenox\aplicacoes\media8-engine\.env`.
- [x] **2.2 Recriação isolada do container:** a partir de `C:\Users\Havenox\aplicacoes\media8-engine`, executar:
  ```powershell
  docker compose up -d --no-deps --force-recreate media8-engine
  ```
- [x] **2.3 Portão de saúde e testes isolados:**
  - `GET http://localhost:8780/health` retornando `status: "ok"` e `7/7` satélites saudáveis.
  - `GET http://localhost:8780/v1/scheduler` confirmando `pool_limits.render_hf == 1`, `pool_limits.nvenc_fast == 4`, `vram_budget_mb == 9500`.
  - Executar `pytest -v` dentro do container com estado/storage temporário (`mktemp -d` e `SCHEDULER_VRAM_BUDGET_MB=10500`) sem tocar nos dados reais.

### Fase 3 — Atualização do `hf-renderer` Nativo (`:9847`)
- [x] **3.1 Edição cirúrgica do `.env`:** alterar apenas `PRODUCER_MAX_CONCURRENT_RENDERS=2` para `PRODUCER_MAX_CONCURRENT_RENDERS=1` em `C:\Users\Havenox\aplicacoes\hyperframes\.env`.
- [x] **3.2 Reinício controlado da tarefa nativa (preservando `hf-studio` em `:3010`):**
  - Identificar o PID listener da porta `9847` (`Get-NetTCPConnection -LocalPort 9847 -State Listen`), confirmar que é `node.exe` executando `entrypoint.mjs` e encerrar somente esse processo (aguardando a saída limpa da tarefa `HyperFrames-Renderer-Native`).
  - Subir novamente via `Start-ScheduledTask -TaskName HyperFrames-Renderer-Native`.
- [x] **3.3 Portão do renderer nativo:**
  - `GET http://localhost:9847/health` retornando `status: "ok"`, `checkpointProtocol: 1`, `maxConcurrentRenders: 1`, `maxChunkProcesses: 4`, `maxWorkers: "1"`, `ffmpegNvenc: true`.
  - Confirmar prioridade `BelowNormal` no processo Node e `HF_CHROME_MEMORY_SAMPLER=false`.
  - Confirmar `hf-studio` (`:3010`) intacto, sem reinício.

### Fase 4 — Validação Ponta-a-Ponta e Critérios de Aceite
- [x] **4.1 Checagem de cliente e integridade:**
  - Executar `m8.py check` confirmando `7/7` satélites saudáveis.
  - Conferir os mesmos 13 containers ativos, mesma contagem de projetos HOT, SQLite `PRAGMA quick_check = ok` e zero jobs perdidos.
- [ ] **4.2 Observação em lote real de produção:**
  - Confirmar no `media8-dashboard` (`:8788`) apenas **1 job `render_hf` ativo por vez** e o restante aguardando na fila.
  - Confirmar `activeChunkSlots == 4` dedicados ao vídeo ativo durante a captura.
  - Registrar ganho consistente de FPS efetivo / redução de `capAvgMs` por vídeo, além da ausência de `capture_disk stalled` e monitoramento de eventuais fallbacks para `libx264`.

### Fase 5 — Encerramento Documental Pós-Cutover
- [x] **5.1 Estudo de caso na engine:** criar `docs/implementations/plano-021-serializacao-render-hf-4-workers.md` com comparação antes vs. depois medida em produção.
- [x] **5.2 Índices e arquitetura na engine:** atualizar [docs/README.md](../README.md), [docs/implementations/README.md](../implementations/README.md), [docs/architecture.md](../architecture.md) (substituir menção ao teto normal de dois em produção para um com 4 chunks dedicados) e atualizar o status deste plano para `Concluído`.
- [x] **5.3 Documentação operacional do host (`G:\DEV\Havenox-PC`):** atualizar `servicos/media8-engine.md`, `servicos/hyperframes.md`, `docs/00-save-state.md` e `docs/logs/action-log.md`.

---

## 4. Procedimento de Rollback

Caso seja necessário reverter a alteração:

1. Aguardar ociosidade total (`busy == false`, `active == []` em `:8780/v1/scheduler` e `activeRenders == 0`, `activeChunkSlots == 0` em `:9847/health`).
2. Restaurar `C:\Users\Havenox\aplicacoes\media8-engine\.env` e `C:\Users\Havenox\aplicacoes\hyperframes\.env` a partir de `C:\Users\Havenox\backups\media8\plano-021-<timestamp>\` validando SHA-256 contra `sha256.txt`.
3. Recriar apenas `media8-engine` (`docker compose up -d --no-deps --force-recreate media8-engine`) e reiniciar somente o listener `node.exe` do `hf-renderer` via tarefa `HyperFrames-Renderer-Native`.
4. Confirmar `pool_limits.render_hf == 2` em `GET http://localhost:8780/v1/scheduler` e `maxConcurrentRenders: 2` em `GET http://localhost:9847/health`.

---

## 5. Próximos Passos Fora de Escopo (Backlog para Decisão Posterior)

- **Prioridade 2A — Diagnóstico e blindagem contra fallback `libx264`:** causa raiz forense concluída e solução arquitetada no [Plano 023](023-blindagem-nvenc-fallback-libx264.md) (`GPU_PROBE_TIMEOUT_MS=2000` em `BelowNormal` causando cache permanente de `null` e mistura `libx264` + `h264_nvenc` no mesmo MP4).
- **Prioridade 2B — Eliminação do `audioProcessMs` duplicado (`4×`):** nos dados reais do lote, cada `chunk-worker.mjs` reprocessou o áudio de forma independente (`Σ = 200–280 s` por projeto, chegando a `231,8 s` até no vídeo solo `c4354eed`). Centralizar a mixagem de áudio em `entrypoint.mjs` antes do concat pode economizar **30–90 s por vídeo**.
- **Prioridade 3 — Cache de extração em NVMe:** avaliar a migração de `HYPERFRAMES_EXTRACT_CACHE_DIR` do SSD SATA `D:\` (`D:\M8StudioData\.extract-cache`) para uma unidade NVMe (`C:\` ou `R:\`) para reduzir latência de I/O concorrente entre os 4 chunks.
