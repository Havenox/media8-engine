# Plano 020 — Fila Integrada no `m8-voicebox`, Visibilidade de GPU na UI e Blindagem Contra Leases Fantasmas

- **Status:** Concluído (`2026-12-14`)
- **Data:** 2026-12-14
- **Repositórios afetados:**
  - `G:\DEV\Media8\media8-engine` (`1.10.0` → **`1.11.0`**, commit `30bb904`)
  - `G:\DEV\Media8\m8-voicebox` (`e93c970a` → **`0.2.0`**, commit `a8a5b54c`)
  - Documentação operacional do host: `G:\DEV\Havenox-PC`
  - Estudo de caso canônico: [Implantação Plano 020](../implementations/plano-020-m8-voicebox-fila-integrada-e-blindagem-gpu.md)
- **Pré-requisito de cutover (regra inegociável):** qualquer recriação de container (`media8-engine` ou `m8-voicebox`) **somente** pode ocorrer após duas checagens consecutivas de ociosidade total em `GET http://localhost:8780/v1/scheduler` (`active == []` e `waiting == 0`), sem jamais interromper jobs do `hf-renderer` ou de outros usuários em produção.

---

## 1. Histórico Consolidado — O que já foi feito e publicado desde o Plano 019

Esta seção consolida todas as evoluções entregues e validadas em produção em `2026-12-14` após o fechamento do [Plano 019](019-satelite-m8-voicebox.md) que ainda não tinham estudo/plano consolidado:

| Ordem | Repositório / Commit | Entrega validada em produção |
| :--- | :--- | :--- |
| 1 | `media8-engine` `d51b644` (`1.10.0`) | Novo endpoint `POST /v1/transcribe/audio` (multipart + `X-API-Key` + `caller`) sob `ResidentGpuLane` (`whisperx`), permitindo transcrição avulsa orquestrada pela engine sem deadlock na RTX 5070 (`222 passed`). |
| 2 | `m8-voicebox` `a650a381` / `2fdffb02` | Integração do satélite **`m8-WhisperX`** no backend (`m8_satellite/whisperx_backend.py`, `STTRouter`, `/models/status`, `/dub/capabilities`, `/transcribe`, `/v1/audio/transcriptions`) e na UI (**Modelos**, **Capturas**, **Dublagem**), sempre roteando `m8-voicebox → media8-engine (:8780) → whisperx (:8770)`. Lock GPU da Dublagem refatorado para atuar por estágio (`separate` isolado) para eliminar deadlock quando a transcrição delega para a engine. |
| 3 | `m8-voicebox` `61fe6bac` | `GET /system/readiness` (`backend/services/readiness.py`) passou a reconhecer `m8_whisperx` como `state="ready", remote=True, fix=None` (eliminando banner falso de download em Capturas e bolinha laranja). `STTRouter.model_size` passou a honrar `CaptureSettings.stt_model` (`m8-whisperx`), cobrindo transcrição de amostras em Vozes, `/transcribe` sem `model`, alias `whisper-1` e MCP. |
| 4 | `m8-voicebox` `6068ae73` | **`Português (Brasil)` (`pt-BR`)** tornou-se o idioma padrão global de vozes e geração: coluna persistida `generation_settings.default_language='pt-BR'` com migração SQLite idempotente, novo seletor **Idioma padrão (Vozes e Geração)** em **Configurações → Geral**, tradução de nomes de idiomas via `Intl.DisplayNames` com `Português (Brasil)` no topo, remoção de todos os defaults `'en'` hardcoded (exceto engines somente-inglês), normalização `pt-BR → pt` por motor e orientação automática de sotaque brasileiro em `Qwen CustomVoice` / `Qwen VoiceDesign`. |
| 5 | `m8-voicebox` `185675c9` | Parser visual de detalhes do VoiceDesign (`backend/services/voice_design.py`) ampliado para português do Brasil: gênero, faixas de idade numéricas (`30 a 35 anos`, `early thirties`), tom/ritmo, sotaque brasileiro/regionais, chips de tom em PT-BR e detecção de negações (*"sem soar rouca"* não marca `Rouca`). |
| 6 | `m8-voicebox` `e93c970a` | **Voice Design nativo do OmniVoice**: `omnivoice` incluído em `DESIGN_ENGINES` (padrão para novos perfis projetados), novo componente `OmniVoiceDesignPicker.tsx` com os atributos oficiais do `k2-fsa/OmniVoice` (*Gênero*, *Idade*, *Tom/Altura*, *Sussurro*), seletor de motor (`OmniVoice` vs `Qwen VoiceDesign`) na criação/edição e `resolve_omnivoice_instruct()` com merge por categoria e extração automática de atributos para perfis em prosa (`13 passed`). |

### Incidente observado em produção (`2026-12-14 19:10–19:20 BRT`)
1. Enquanto o `hf-renderer` executava renders reais de produção na RTX 5070 (~2 min cada), duas gerações manuais na UI do `m8-voicebox` (`Brender` e `Teste2`, `OmniVoice`) entraram na fila de GPU Lock da `media8-engine` (`POST /v1/gpu-lock/acquire`).
2. Como `GpuCoordinator.gpu_scope()` só incrementava `_active_gpu_calls` **após** receber o lease, o contador permaneceu em `0` durante toda a espera na fila externa.
3. Aos `45s` (`M8_IDLE_UNLOAD_SEC=45`), o `IdleReaper` detectou `_active_gpu_calls == 0` com `torch.cuda.is_initialized() == True` (inicializado pelo *Accelerator self-test* no boot) e acionou `POST /internal/drain?reason=idle_timeout`, fazendo o supervisor matar e reciclar o worker durante a espera.
4. As gerações interrompidas foram gravadas no SQLite como **`failed` (`Server was shut down during generation`)**.
5. Como `POST /v1/gpu-lock/acquire` na `media8-engine` não detectava desconexão HTTP do cliente aguardando na fila, ao terminar o render do `hf-renderer` a engine concedeu leases (`aea33aae8398` + 2 itens seguintes, TTL `1800s`) para o worker já encerrado — criando **leases fantasmas** (`owner=m8-voicebox-ui`) que bloquearam temporariamente o job seguinte do `hf-renderer` (`14122026-lorena-trafego-s8`, `seq 328`) em `waiting_resource`.
6. **Mitigação aplicada (19:20 BRT):** liberados cirurgicamente **apenas** os 3 leases órfãos `m8-voicebox-ui`; nenhum job de produção quebrou e o job `14122026-lorena-trafego-s8` retomou imediatamente em `running` no `hf-renderer`.

---

## 2. Arquitetura-Alvo — Fila Integrada + Visibilidade na UI + Blindagem de Lease

### Princípios Inegociáveis
1. **Respeito absoluto à fila de produção:** o `m8-voicebox` nunca fura fila, nunca cancela nem interfere em jobs da `media8-engine` (`hf-renderer`, `whisperx`, `bgremover`, `rea-video`).
2. **1 representante por vez na fila externa:** se o usuário enfileirar N gerações na fila interna do `m8-voicebox` (`task_queue.py`), **apenas a 1ª geração** solicita o GPU Lock externo na `media8-engine`; as posições `#2..#N` aguardam na fila interna do próprio `m8-voicebox`.
3. **FIFO justo entre gerações:** ao terminar a geração `#1`, o `m8-voicebox` libera o lease na `media8-engine`. Se houver outro serviço aguardando na engine (ex.: `hf-renderer`), o scheduler da engine atende o serviço externo antes da geração `#2` do Voicebox; se a engine estiver livre, a geração `#2` assume em seguida.
4. **Zero lease fantasma (dupla camada):**
   - **Na espera:** `POST /v1/gpu-lock/acquire` monitora desconexão HTTP (`request.is_disconnected()`) e cancela o waiter imediatamente se o chamador cair ou o usuário cancelar na UI.
   - **Durante execução:** leases standalone (`managed=False`) usam **TTL curto (`90s`)** com **heartbeat automático a cada `25s`** (`POST /v1/gpu-lock/heartbeat`) + liberação explícita no shutdown do worker. Mesmo sob `SIGKILL`, nenhum lease standalone jamais prende a GPU por 30 minutos.
5. **Transparência total na UI:** quando a 1ª geração está aguardando a RTX 5070 na `media8-engine`, o usuário vê o status explícito **`Aguardando GPU · Media8 Engine ocupada por <serviço>`** no painel da fila e no card da geração, com cancelamento funcional a qualquer momento.

### Fluxo Integrado

```mermaid
flowchart TD
    U["Usuário enfileira 3 gerações na UI do m8-voicebox"] --> Q["Fila interna serial (task_queue.py)"]
    Q -->|"Item #2, #3: queued (interno)"| UI["GenerationQueue + Card de Histórico"]
    Q -->|"Item #1 (único a pedir GPU externa)"| C["GpuCoordinator.gpu_scope()"]
    C -->|"pending_gpu_calls += 1 (bloqueia idle_reaper)"| S["Status = waiting_gpu + consulta /v1/scheduler"]
    S -->|"Mostra 'Aguardando GPU (hf-renderer)'"| UI
    S -->|"POST /v1/gpu-lock/acquire (ttl=90s)"| E["media8-engine ResourceScheduler"]
    E -->|"Cliente desconectou / cancelou?"| X["Cancela waiter imediatamente (0 lease órfão)"]
    E -->|"GPU liberada pelo hf-renderer"| L["Lease concedido + Heartbeat 25s"]
    L -->|"Status = loading_model -> generating"| G["Inferência na RTX 5070"]
    G -->|"Concluiu ou falhou"| R["POST /v1/gpu-lock/release"]
    R -->|"Se há externo esperando na engine"| D["Dreno/reciclagem CUDA pós-liberação"]
    R -->|"Se fila interna tem #2"| Q
```

---

## 3. Fases de Execução e Portões

### Fase 1 — Blindagem do GPU Lock na `media8-engine` (`1.11.0`)
**Arquivos:** `src/media8_engine/api.py`, `src/media8_engine/scheduler.py`, `src/media8_engine/schemas.py`, `src/media8_engine/__init__.py`, `tests/test_voicebox_integration.py`, `docs/api-and-mcp.md`.

- [x] **1.1 Detecção de desconexão em `POST /v1/gpu-lock/acquire`:**
  - Receber `request: Request` no endpoint `acquire_gpu_lock`.
  - Rodar `acquire_task = asyncio.create_task(gpu_lock.acquire(...))` em paralelo com uma corrotina sentinela que checa `await request.is_disconnected()` a cada `0.25s`.
  - Se o cliente desconectar **antes** de `acquire_task` concluir: cancelar `acquire_task` (acionando o `except BaseException` de `ResourceScheduler.acquire` que remove o `waiter` e chama `self._cond.notify_all()`) e encerrar com `499` / sem criar lease.
  - Se `acquire_task` já concluiu exatamente na fronteira da desconexão: chamar `await gpu_lock.release(lease.lease_id, allow_managed=False)` imediatamente para garantir **zero lease órfão**.
- [x] **1.2 Heartbeat de lease standalone (`POST /v1/gpu-lock/heartbeat`):**
  - Adicionar `ResourceScheduler.renew(lease_id: str, ttl_sec: int | None = None, *, allow_managed: bool = False) -> ScheduledLease | None` em `scheduler.py` (atualiza `expires_at = time.time() + ttl` e persiste estado; recusa `managed=True` quando `allow_managed=False`).
  - Expor `POST /v1/gpu-lock/heartbeat` (autenticado por `require_api_key`, payload `{lease_id, ttl_sec?}`) retornando `{lease_id, expires_at}`.
  - Em `ResourceScheduler`, garantir reaper periódico ou verificação em `_reap_expired()` a cada tick para expirar automaticamente leases vencidos mesmo sem novas requisições de `acquire`/`release`.
- [x] **1.3 Versionamento e testes da engine:**
  - Atualizar `ENGINE_VERSION = "1.11.0"` (`MIN_CLIENT_VERSION = "1.0.0"` mantido).
  - Adicionar testes automatizados cobrindo:
    1. Desconexão HTTP enquanto aguarda na fila cancela o `waiter` e não gera lease fantasma;
    2. Desconexão na fronteira da concessão libera o lease automaticamente;
    3. `POST /v1/gpu-lock/heartbeat` renova lease standalone e recusa `404`/`403` para lease `managed=True` (protegendo `hf-renderer`);
    4. Expiração automática de lease standalone sem heartbeat libera imediatamente o próximo waiter (`hf-renderer`).
  - **Portão Fase 1:** suíte completa `pytest` no container `m8-media8-engine:cuda12.8` **100% verde** (`226+ passed`).

---

### Fase 2 — Fila Integrada, `waiting_gpu`, Heartbeat e Fix do `idle_reaper` no `m8-voicebox` (Backend)
**Arquivos:** `m8_satellite/config.py`, `m8_satellite/gpu_coordinator.py`, `m8_satellite/idle_reaper.py`, `m8_satellite/health_ext.py`, `m8_satellite/app.py`, `backend/services/generation.py`, `backend/services/history.py`, `backend/services/task_queue.py`, `backend/models.py`, `backend/routes/tasks.py`.

- [x] **2.1 Rastreamento de espera e proteção no `GpuCoordinator` (`m8_satellite/gpu_coordinator.py`):**
  - Adicionar `_pending_gpu_calls: int = 0`, `_gpu_was_used: bool = False`, `_held_standalone_leases: set[str]`, e `_external_wait_state: dict[str, Any] | None = None` (`generation_id`, `operation`, `holder_service`, `holder_operation`, `external_waiting`, `since`).
  - Propriedade `has_gpu_work -> bool`: `self._active_gpu_calls > 0 or self._pending_gpu_calls > 0`.
  - Em `gpu_scope(operation, use_gpu=True, generation_id=None)`:
    - Incrementar `_pending_gpu_calls += 1` **ANTES** de `await self.acquire_standalone_lease(...)`, com `try/finally` garantindo decremento em qualquer saída (inclusive `CancelledError`).
    - Enquanto aguarda `POST /v1/gpu-lock/acquire`, rodar uma tarefa leve paralela (a cada `2.0s`) que consulta `GET /v1/scheduler` para preencher `_external_wait_state` com quem está ocupando a GPU (`holder_service`, `holder_operation`, `queue_position`).
    - Se a geração possuir `generation_id` e entrar em espera externa (> `0.5s` ou scheduler `busy`), atualizar o status da geração no SQLite para **`waiting_gpu`** (e reverter para `loading_model`/`generating` assim que o lease for concedido).
    - Usar `ttl_sec = cfg.gpu_lock_standalone_ttl_sec` (**padrão `90s`**, configurável via `M8_GPU_LOCK_STANDALONE_TTL_SEC`) em vez de `1800s`, com tarefa de **heartbeat a cada `25s`** chamando `POST /v1/gpu-lock/heartbeat` enquanto o `gpu_scope` estiver ativo.
    - Marcar `_gpu_was_used = True` ao entrar no uso efetivo da GPU.
    - Em `release_standalone_lease(lease_id)`: usar `asyncio.shield` para não perder a liberação em cancelamento; e **só** disparar `POST {sup_url}/internal/drain` pós-liberação se `waiting_external_other_service > 0` **e** `self._active_gpu_calls == 0` **e** `self._pending_gpu_calls == 0` (ou se houver serviço externo esperando antes do próximo item da fila).
  - Adicionar `await coord.release_all_standalone_leases()` chamado no `lifespan` shutdown do worker (`m8_satellite/app.py`).
- [x] **2.2 Fix definitivo no `IdleReaper` (`m8_satellite/idle_reaper.py`):**
  - Condição para `idle_timeout`:
    ```python
    cfg.idle_unload_sec > 0
    and not coord.has_gpu_work
    and (time.monotonic() - coord.last_gpu_activity) >= cfg.idle_unload_sec
    and (bool(list_loaded_models()) or (coord.gpu_was_used and _cuda_initialized()))
    ```
  - Garante dois ganhos simultâneos:
    1. **Nunca** mata/recicla o worker enquanto uma geração está aguardando na fila externa (`pending_gpu_calls > 0`) ou rodando (`active_gpu_calls > 0`);
    2. Elimina o loop de reciclagens vazias a cada `45s` quando o worker acabou de subir só com o *Accelerator self-test* e nenhum modelo chegou a ser carregado.
- [x] **2.3 Exposição de `waiting_gpu` na API do Voicebox:**
  - `backend/services/task_queue.py`: incluir `"waiting_gpu"` em `_force_fail_if_active` e em `startup_cleanup` (se o container reiniciar de fato, recupera limpo).
  - `backend/models.py`: adicionar campo opcional `gpu_wait: Optional[dict] = None` em `HistoryResponse` (retrocompatível, `None` quando não estiver esperando GPU) e campo opcional `gpu_queue: Optional[dict] = None` em `ActiveTasksResponse` (`GET /tasks/active`).
  - `backend/services/history.py` + `backend/routes/tasks.py`: preencher `gpu_wait` no item ativo quando `gen.status == "waiting_gpu"` e `gpu_queue` em `/tasks/active` a partir de `coord.get_external_wait_state()`.
  - `backend/routes/generations.py`: garantir que `POST /generations/{id}/cancel` também cancela gerações em `status == "waiting_gpu"` — o que cancela a task no `task_queue`, fecha o `httpx.AsyncClient` do `/v1/gpu-lock/acquire`, dispara desconexão na `media8-engine` e limpa o waiter instantaneamente!
- [x] **2.4 Testes unitários do satélite (`m8_satellite/tests/test_satellite.py`):**
  - Teste 1: geração aguardando fila externa (`pending_gpu_calls == 1`) por período > `idle_unload_sec` **não** é interrompida pelo `IdleReaper`.
  - Teste 2: `IdleReaper` **não** dispara reciclagem quando nenhum modelo foi carregado (`gpu_was_used == False`).
  - Teste 3: heartbeat renova lease standalone durante geração longa e shutdown libera todos os leases pendentes.
  - Teste 4: cancelamento de geração em `waiting_gpu` cancela a espera no scheduler e marca a geração como cancelada sem deixar lease órfão.
  - Teste 5: 3 gerações enfileiradas na fila interna → somente a `#1` entra na fila externa (`acquire_standalone_lease` chamado 1 vez por vez); `#2` e `#3` ficam em `queue_position = 1, 2`.
  - **Portão Fase 2:** todos os testes em `m8_satellite/tests` verdes (`18+ passed`).

---

### Fase 3 — Painel de Fila Integrada na UI do `m8-voicebox` (Frontend)
**Arquivos:** `app/src/lib/api/types.ts`, `app/src/components/Generation/GenerationQueue.tsx`, `app/src/components/History/HistoryTable.tsx` (ou cards de histórico), `app/src/i18n/locales/pt-BR/translation.json`, `app/src/i18n/locales/en/translation.json`.

- [x] **3.1 Tipos e helpers:**
  - Adicionar `'waiting_gpu'` ao tipo `GenerationStatus` em `app/src/lib/api/types.ts` e interface `GpuWaitInfo` (`holder_service`, `holder_operation`, `external_waiting`, `since`).
  - Tratar `status === 'waiting_gpu'` como estado ativo (`isActive(g)`) em `GenerationQueue.tsx` e na lista de histórico (mantendo polling de `1.5s` e botão **Cancelar** habilitado).
- [x] **3.2 Visual claro no `GenerationQueue.tsx` e no card de histórico:**
  - **No botão da barra inferior (resumo da fila):** quando o item `#1` está em `waiting_gpu`, exibir ícone âmbar (relógio/fila) + resumo claro, ex.: **`Aguardando GPU · 2 na fila`**.
  - **No popover da fila e no card da geração (lateral direita):**
    - Exibir linha de status dedicada: **`Aguardando GPU da Media8 Engine (em uso por hf-renderer)`** (traduzindo nomes amigáveis: `hf-renderer` → `Renderizador de vídeo`, `whisperx` → `m8-WhisperX`, `bgremover` → `Removedor de fundo`, `rea-video` → `Análise de vídeo`).
    - Mostrar os itens `#2`, `#3` logo abaixo como **`Na fila (posição #1, #2)`**.
  - **No botão Cancelar:** permitir cancelar a geração em `waiting_gpu` com 1 clique (liberando imediatamente a vaga na fila externa).
- [x] **Portão Fase 3:** build Vite (`bunx --bun vite build`) limpo sem erros de TypeScript ou bundle.

---

### Fase 4 — Cutover Seguro (Zero Impacto na Produção) e Validação E2E Cruzada
- [x] **4.1 Janela de ociosidade confirmada:**
  - Confirmar **duas leituras seguidas** (intervalo `10s`) em `GET http://localhost:8780/v1/scheduler` com `active == []` e `waiting == 0`.
  - Confirmar `0` jobs ativos em `GET http://localhost:8780/v1/jobs?status=running` e `waiting_resource`.
- [x] **4.2 Backup e tags de rollback:**
  - Backup dos `.env` e SQLite (`media8-engine` + `m8-voicebox`) em `C:\Users\Havenox\backups\media8\plano-020-<timestamp>`.
  - Tags Docker de rollback: `m8-media8-engine:rollback-pre-plano020` e `m8-voicebox:rollback-pre-plano020`.
- [x] **4.3 Cutover em ordem (`media8-engine 1.11.0` primeiro, `m8-voicebox` depois):**
  - `C:\Users\Havenox\aplicacoes\media8-engine`: `git pull --ff-only`, recriar **somente** `media8-engine`, validar `GET /health` (`1.11.0`, `7/7` satélites) e `docker exec media8-engine pytest -q`.
  - `C:\Users\Havenox\aplicacoes\m8-voicebox`: `git pull --ff-only`, `docker compose up -d --build`, validar `GET /health` (`healthy`) e `docker exec m8-voicebox pytest -v m8_satellite/tests`.
- [x] **4.4 Ensaio real de concorrência controlada na RTX 5070 (com produção ociosa):**
  - **Teste A (espera > 45s sem morrer):** adquirir um lease temporário na `media8-engine` por `55s` (> `M8_IDLE_UNLOAD_SEC=45s`), disparar 2 gerações no `m8-voicebox` (`OmniVoice` em `pt-BR`), verificar que:
    1. A 1ª entra em `status == "waiting_gpu"` com `gpu_wait.holder_service` preenchido;
    2. A 2ª fica na fila interna (`queue_position == 1`) sem criar um 2º waiter na engine;
    3. Passados `55s`, o `idle_reaper` **não** mata o worker;
    4. Ao liberar o lease simulado, as 2 gerações executam e completam `200 OK` na sequência, sem erro!
  - **Teste B (cancelamento / desconexão sem lease fantasma):** adquirir lease externo, disparar geração no `m8-voicebox` e cancelar enquanto está em `waiting_gpu` → confirmar `scheduler.waiting == 0` imediatamente e `0` leases fantasmas ao liberar o lock!
  - **Teste C (purga pós-ensaio):** apagar as gerações de ensaio do teste A/B e confirmar `vram_free` restaurado após o idle unload.
- [x] **4.5 Fechamento documental:**
  - Atualizar este plano marcando `[x]` em cada item, criar o estudo de caso em `docs/implementations/plano-020-m8-voicebox-fila-integrada-e-blindagem-gpu.md`, atualizar `Havenox-PC/servicos/m8-voicebox.md` e `Havenox-PC/docs/logs/action-log.md`.

---

## 4. Critérios de Aceite

- [x] `media8-engine 1.11.0` publicada com desconexão limpa em `/v1/gpu-lock/acquire`, `POST /v1/gpu-lock/heartbeat` e proteção de leases `managed=True`.
- [x] `m8-voicebox` em produção com `pending_gpu_calls`, heartbeat `25s` / TTL `90s`, cleanup no shutdown e `IdleReaper` sem reciclar worker durante espera nem sem modelos carregados.
- [x] Enfileirar 3 gerações na UI do `m8-voicebox` com a engine ocupada coloca apenas a `#1` na fila externa da engine e exibe **`Aguardando GPU · Media8 Engine ocupada por ...`** no painel da fila e no card da geração.
- [x] Espera > `45s` na fila externa **nunca** mais gera `Server was shut down during generation`.
- [x] Cancelar ou reiniciar o worker durante a espera deixa **zero** leases fantasmas no `/v1/scheduler`.
- [x] Zero impacto em projetos reais (`D:\M8StudioData`), jobs legados, `hf-renderer` e demais satélites.
