# Plano 030 — Onda 1: Observador Global de GPU (Zero `nvidia-smi`), Ticks `100ms`–`1min` e Higiene de Conexões HTTP/SQLite/S3

**Status:** Concluído (`2026-12-19`)
**Versões em produção:** `media8-engine 1.14.0` (`365c078`) · `media8-dashboard` / `media8-observer 1.1.0` (`ec47c87`) · `background-remover 0.1.2` (`a981fea`) · `rea-video 0.2.1` (`b5c185e`) · `whisperx 0.2.1` *(sem Git, backup SHA-256)* · `m8-voicebox 0.3.4` (`a7180fa4`)
**Plano:** [030-onda1-observador-gpu-global-e-higiene-conexoes.md](../plans/030-onda1-observador-gpu-global-e-higiene-conexoes.md)
**Itens concluídos:** `OPT-02`, `OPT-06`, `OPT-03`, `OPT-04`, `OPT-05`

## 1. Mudanças Implementadas

- **`media8-dashboard` / `media8-observer 1.1.0` (`ec47c87`):**
  - Seletor de ticks ampliado para **`100ms, 300ms, 500ms, 1s, 3s, 5s, 10s, 30s, 1min`** (`[100..60000]`), mantendo `100 ms` 100% disponível sem piso forçado nem pausa em background.
  - Coleta NVML dividida em 3 camadas em `hardware.py`: Camada 1 (`CPU/RAM/VRAM/GPU%`) acompanha o tick; Camada 2 (`NVENC/NVDEC`, `Clock SM`, `Watts`, `Temp`) tem teto de **`1 s` ativo / `5 s` ocioso**; Camada 3 (`name`, `power_limit_w`) lida **1× no boot**.
  - Servidor interno leve `internal_server.py` (stdlib `asyncio.start_server`) em `media8-observer:8791` (**somente `m8-internal`, zero portas publicadas no host**) servindo `GET /internal/gpu` e `GET /internal/hardware` com leitura rápida sob demanda quando snapshot envelhece.
  - `relay/store.go` com `effectiveStaleThresholdLocked = max(StaleThresholdMs, recTick*2 + 5000)` e task dedicada de `health_marker_loop` (`5 s`) em `main.py` evitando falso `stale` / `unhealthy` em `30s`/`1min`.
  - Redraw inteligente em `web/app.js` (`formatTickLabel`, gate de `historyChanged` nos 4 `<canvas>` e diff JSON-signature nas tabelas DOM).
- **4 satélites GPU (`OPT-06`) — zero `nvidia-smi` no `/health`:**
  - `background-remover 0.1.2` (`a981fea`), `rea-video 0.2.1` (`b5c185e`), `whisperx 0.2.1` *(pasta prod sem Git)* e `m8-voicebox 0.3.4` (`a7180fa4`). Todos passaram a retornar `gpu_name: null`, `vram_free_mb: null`, `vram_total_mb: null` em `GET /health` preservando `worker_active`, `queue_depth` e o `query_nvidia_smi()` pontual apenas em `POST /internal/drain` do `m8-voicebox`.
- **`media8-engine 1.14.0` (`365c078`):**
  - **`OPT-02` (`gpu_lock.py`, `config.py`, `api.py`, `mcp_gateway.py`):** adicionado `GpuObserverClient` + `inspect_gpu_async` lendo `http://media8-observer:8791/internal/gpu` via `httpx.AsyncClient` compartilhado no `lifespan` (timeout `300 ms`, cache `1,5 s`), preservando 100% do schema JSON em `/health` e MCP `m8_health_and_gpu_status`.
  - **`OPT-03` (`clients.py`, `api.py`, `mcp_gateway.py`):** adicionado `SatelliteProber` com `httpx.AsyncClient` compartilhado (fechado no `finally`) e cache TTL de `12 s` protegido por lock anti-stampede.
  - **`OPT-04` (`job_queue.py`):** convertido `_connect()` para `@contextmanager` com `finally: conn.close()` em todos os 17 pontos de `EngineJobQueue`, e extraído `_list_jobs_with_conn()` removendo a conexão aninhada em `get_batch_summary()`.
  - **`OPT-05` (`api.py`, `storage_manager.py`, `tests/test_plano017_listing.py`):** `GET /v1/projects` e `project_catalog()` passaram a ter default `tier="hot"` (`list_all_projects()` mantém `tier="all"` explicitamente); `project_storage_status()` consulta `Catalog` local antes de criar cliente S3; `_create_s3_client()` usa `boto3.session.Session().client(...)` (thread-safe); e `_managed_s3_client()` garante `close()` em `finally` compartilhando um único cliente por operação.

## 2. Pré-cutover, Backup e Rollback

- **Backup SHA-256:** `C:\Users\Havenox\backups\media8\plano-030-20261219-212445` (`SHA256SUMS.txt` com `20` entradas cobrindo `media8-engine.env`, `engine_jobs.db`, `dashboard-config.json`, `whisperx\src\` e `rea-video\src\`).
- **Tags Docker de reversão (`:rollback-pre-plano030`):** `m8-media8-observer:1.0.0`, `m8-media8-dashboard:1.0.0`, `bgremover:cuda12.8`, `m8-whisperx:cuda12.8`, `m8-rea-video:cuda12.8`, `m8-voicebox:cuda12.8` e `m8-media8-engine:cuda12.8`.
- **Ordem de deploy:** `media8-dashboard` / `media8-observer` → 4 satélites GPU → `media8-engine 1.14.0` (`git pull --ff-only` + `docker compose up -d --no-deps --force-recreate media8-engine`).

## 3. Verificações e Comparativo Antes × Depois

| Métrica | Antes (`1.13.1`) | Depois (`1.14.0`) | Resultado |
| :--- | :---: | :---: | :--- |
| Latência `GET /health` (`127.0.0.1:8780`) | picos `1.178–1.577 ms` | **`5,5–9,7 ms`** | **`>150×` mais rápido** |
| Spawns ociosos `media8-engine` | `13` / 10 s (`nvidia-smi`) | **`0`** / 10 s | **Zero `nvidia-smi`** |
| Spawns ociosos `m8-voicebox` | `13` / 10 s (`nvidia-smi`) | **`0`** / 10 s | **Zero `nvidia-smi`** |
| Spawns ociosos `bgremover` / `whisperx` / `rea-video` | `7` / 10 s (`nvidia-smi`) | **0 `nvidia-smi`** *(apenas healthcheck Docker a cada `30 s`)* | **Zero `nvidia-smi`** |
| `VmRSS` ocioso `media8-engine` (PID 1) | `238,9 MB` | **`159,5 MB`** (`16` FDs) | **`-79,4 MB`** |
| `500×` SQLite `list_jobs()` + `get_batch_summary()` | `+14,2 MB` retidos pós-GC | **`+0,02 MB`** · **`delta_fd = 0`** · `closed_after_ctx = True` | **Leak eliminado** |
| `GET /v1/satellites` (`7/7` online) | recriação de `AsyncClient` + sem cache | **`2,6 ms`** (cache hit) / **`20,7 ms`** | **`7/7` saudáveis** |
| `GET /v1/projects?include_sizes=false` (default) | consultava `WARM`/`COLD` no S3 (`~12,8 s` em `tier=all`) | **`201,9 ms`** (`218` projetos **`HOT`**) | **Zero toque no S3 no default** |
| `GET /v1/jobs?limit=60&summary=true` | `36–43 ms` *(581 ms antes do Plano 025)* | **`11,0 ms`** | **Sub-`15 ms`** |
| `media8-dashboard` (`1.1.0`) `/health` & ticks | `100ms–10s`, 8 NVML/tick | **`1,7 ms`**, `stale: false`, 9 ticks (`100ms`–`1min`), 3 camadas NVML | **OK (`snapshot_age_ms: 42`)** |

### Suítes de Testes Executadas
- `media8-observer`: **`7 passed in 0.45s`**
- `media8-dashboard` relay Go: **`4/4 PASS (0.109s)`**
- `background-remover 0.1.2`: **`4 passed in 2.56s`**
- `m8-voicebox 0.3.4`: **`23 passed in 20.30s`**
- `media8-engine 1.14.0` (produção isolada): **`258 passed`** na corrida completa + **`test_opus_flag_and_warm_reuse` passed (`1 passed in 3.24s`)** após `unset MEDIA_PORTARIA_AUDIO_POLICY` (`role_based` no env do container → **`259/259` efetivamente verdes**).

### Snapshot de Recursos Pós-Deploy (10/10 containers `healthy`)
- `media8-engine`: `VmRSS = 159,5 MB` · `Threads = 17` · `FDs = 16`
- `media8-observer`: `VmRSS = 61,9 MB` · `Threads = 3` · `FDs = 11`
- `media8-dashboard`: `VmRSS = 11,5 MB` · `Threads = 12` · `FDs = 10`
- `bgremover`: `VmRSS = 134,0 MB` · `Threads = 17` · `FDs = 47`
- `whisperx`: `VmRSS = 59,0 MB` · `Threads = 7` · `FDs = 13`
- `rea-video`: `VmRSS = 86,1 MB` · `Threads = 20` · `FDs = 14`
- `m8-voicebox`: `VmRSS = 66,6 MB` · `Threads = 5` · `FDs = 13`

## 4. Nota de Medição e Próximos Passos

- **Nota de medição:** em `docker exec <container> sh -c "echo $$"`, o próprio runtime Docker/runc avança o contador de PID do namespace em **`6` PIDs** por invocação; medindo `back2back` (`0 s`) vs `+10 s` / `+21,3 s` isolamos exatamente `0` spawns ociosos em `media8-engine` e `m8-voicebox`, e apenas o healthcheck Docker (`curl`/`python` a cada `15–30 s`) nos demais.
- **Ondas futuras:** os 11 itens restantes (`OPT-07`–`OPT-17`, Ondas 2–4) permanecem preservados em [`docs/backlog.md`](../backlog.md) para discussão posterior.
