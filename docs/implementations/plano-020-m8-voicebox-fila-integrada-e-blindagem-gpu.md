# Implantação do Plano 020 — Fila Integrada no `m8-voicebox`, Visibilidade de GPU na UI e Blindagem Contra Leases Fantasmas

- **Data:** 2026-12-14
- **Especificação:** [Plano 020](../plans/020-m8-voicebox-fila-integrada-e-blindagem-gpu.md)
- **Revisões implantadas em produção:**
  - `media8-engine`: **`1.11.0`** (commit `30bb904` — anterior `d51b644` `1.10.0`)
  - `m8-voicebox`: **`0.2.0`** (commit `a8a5b54c` — evolução sobre `a650a381`, `2fdffb02`, `61fe6bac`, `6068ae73`, `185675c9`, `e93c970a`)
- **Rollback e backup verificados:**
  - Backup completo (`.env` e SQLite/state de `media8-engine` + `m8-voicebox`): `C:\Users\Havenox\backups\media8\plano-020-20261214-193751`
  - Tags Docker: `m8-media8-engine:rollback-pre-plano020` e `m8-voicebox:rollback-pre-plano020`

---

## 1. Problema Resolvido e Arquitetura Entregue

### 1.1 Blindagem do GPU Lock (`media8-engine 1.11.0`)
- **`POST /v1/gpu-lock/acquire`** ([api.py](../../src/media8_engine/api.py)): monitora desconexão HTTP (`request.is_disconnected()` a cada `0.25s`) e cancelamento ASGI durante a espera na fila. Se o cliente desconectar antes de receber o lock, o `_Waiter` é removido na hora; se a concessão acontecer exatamente na fronteira da desconexão, o lease é imediatamente liberado (`allow_managed=False`) com `HTTP 499` — zerando **leases fantasmas**.
- **`POST /v1/gpu-lock/heartbeat` e `ResourceScheduler.renew()`** ([scheduler.py](../../src/media8_engine/scheduler.py), [schemas.py](../../src/media8_engine/schemas.py)): renova o `expires_at` apenas de leases standalone (`managed=False`), retornando `404` para leases `managed=True` (protegendo `hf-renderer` e lanes internas). O loop de espera passou a calcular o wakeup dinâmico pelo menor `expires_at` standalone, acordando jobs externos assim que um lease expirar.

### 1.2 Fila Integrada, `waiting_gpu` e `IdleReaper` (`m8-voicebox 0.2.0`)
- **`GpuCoordinator`** ([gpu_coordinator.py](../../../m8-voicebox/m8_satellite/gpu_coordinator.py)):
  - `_pending_gpu_calls` + `has_gpu_work` protegem a espera antes da concessão do lock externo; `IdleReaper` e `supervisor.py` jamais reciclam o worker enquanto houver geração aguardando ou rodando.
  - TTL standalone reduzido de `1800s` para **`90s`** (`M8_GPU_LOCK_STANDALONE_TTL_SEC`) com heartbeat automático a cada **`25s`** (`M8_GPU_LOCK_HEARTBEAT_SEC`) e `release_all_standalone_leases()` no shutdown do worker.
  - Durante espera externa (`> 0.4s`), consulta `GET /v1/scheduler` a cada `2s`, popula `gpu_wait` (`holder_service`, `holder_operation`, `external_waiting`, `since`) e transita a geração para `status == "waiting_gpu"`. Apenas o item `#1` da fila interna (`task_queue.py`) solicita o GPU Lock externo; os itens `#2..#N` aguardam na fila interna (`queue_position = 1, 2...`).
  - Cancelar uma geração em `waiting_gpu` fecha a conexão HTTP pendente em `/v1/gpu-lock/acquire`, removendo o waiter da engine na hora e finalizando o registro no SQLite (`Generation cancelled`).
- **`IdleReaperLoop`** ([idle_reaper.py](../../../m8-voicebox/m8_satellite/idle_reaper.py)): `should_idle_drain()` só recicla após `M8_IDLE_UNLOAD_SEC` quando `not coord.has_gpu_work` **e** `(list_loaded_models() or (coord.gpu_was_used and _cuda_initialized()))` — eliminando também o loop vazio de reciclagens causado pelo *self-test* CUDA no boot.
- **UI Frontend** (`GenerationQueue.tsx`, `HistoryTable.tsx`, `gpuWait.ts`, `pt-BR`/`en`): exibe status âmbar **`Aguardando GPU da Media8 Engine (em uso por Renderizador de vídeo)`** (e equivalente para `m8-WhisperX`, `Removedor de fundo`, `Análise de vídeo`), contagem de fila interna e botão **Cancelar** ativo.

---

## 2. Portões de Verificação Executados

### 2.1 Suítes Automatizadas
- **`media8-engine 1.11.0` (`docker exec media8-engine env -i ... pytest -q`):** **`226 passed`** in `70.57s` (incluindo os 4 novos testes de desconexão em `/v1/gpu-lock/acquire`, fronteira de concessão, `/v1/gpu-lock/heartbeat` + proteção `managed=True`, e expiração de lease standalone desbloqueando `hf-renderer`).
- **`m8-voicebox 0.2.0` (`docker exec m8-voicebox pytest -v m8_satellite/tests`):** **`18 passed`** in `19.72s` (incluindo os 5 novos testes de `IdleReaper` durante espera externa, `gpu_was_used=False`, heartbeat + shutdown cleanup, cancelamento em `waiting_gpu`, e serialização `#1` externo / `#2..#3` interno).
- **Testes de fila upstream do Voicebox:** `backend/tests/test_history_queue_position.py` (**`2 passed`**) e `backend/tests/test_task_queue_cancellation.py` (**`3/3 OK`**).
- **Build Vite Frontend (`Dockerfile.cuda` Stage `frontend` com `bunx --bun vite build`):** `3697 modules transformed`, built in `4.28s`, 0 erros.

### 2.2 Cutover Seguro e Ensaio E2E na RTX 5070
1. **Janela de ociosidade:** duas leituras consecutivas (`10s` de intervalo) em `GET /v1/scheduler` + `GET /v1/jobs` com `active == []`, `waiting == 0`, `jobs_running == 0`, `jobs_waiting_resource == 0`.
2. **Saúde pós-cutover:**
   - `GET http://localhost:8780/health` → `engine_version: "1.11.0"`, `status: "ok"`.
   - `GET http://localhost:8780/v1/satellites` → **7/7 satélites** alcançáveis (`status_code: 200`).
   - `GET http://localhost:8795/health` → `status: "healthy"`, `m8_satellite_version: "0.2.0"`, `accelerator: "cuda"`.
3. **Teste A (espera `64.8s > 45s` `idle_unload_sec`):**
   - Lease simulado `service="hf-renderer"` segurado por `64.8s`; heartbeat ao vivo em `t=32.5s` retornou `200 OK`.
   - Com 2 gerações `OmniVoice` `pt-BR` enviadas em sequência: `g1` permaneceu em `status == "waiting_gpu"` (`gpu_wait.holder_service == "hf-renderer"`) por toda a espera (`t=62.7s`), `g2` ficou na fila interna (`queue_position == 1`) e `/v1/scheduler` manteve exatamente `waiting == 1`.
   - Logs do `m8-voicebox` registraram **`0` linhas `idle_timeout`** durante a espera.
   - Após liberação do lock simulado (`64.8s`), ambas completaram normalmente (`2.16s` de áudio em `18.5s`; `2.00s` de áudio em `1.6s`).
4. **Teste B (cancelamento em `waiting_gpu`):**
   - Cancelar `g3` via `POST /generate/{id}/cancel` durante a espera removeu o waiter do `/v1/scheduler` imediatamente (`waiting == 0`), gravou `status == "failed"` (`Generation cancelled`) e deixou **`0` leases fantasmas** após a liberação do lock simulado.
5. **Teste C (purga pós-ensaio e restauração de VRAM):**
   - As 3 gerações de teste foram excluídas via `DELETE /internal/generations/{id}` e o worker reciclado via `POST /internal/drain?reason=e2e_cleanup`, restaurando a VRAM livre de **`7.549 MiB` → `9.509 MiB`** (`loaded_models: []`, `active_gpu_calls: 0`, `pending_gpu_calls: 0`, scheduler ocioso).

---

## 3. Referências
- [Plano 020 — Especificação](../plans/020-m8-voicebox-fila-integrada-e-blindagem-gpu.md)
- [API REST e Gateway MCP](../api-and-mcp.md)
- [Estudo de Caso 019 — Satélite `m8-voicebox`](plano-019-satelite-m8-voicebox.md)
- [Ficha Operacional `m8-voicebox` (`Havenox-PC`)](../../../../Havenox-PC/servicos/m8-voicebox.md)
