# Plano 030 — Onda 1: Observador Global de GPU (Zero `nvidia-smi`) e Higiene de Conexões HTTP/SQLite/S3

**Status:** Concluído (`2026-12-19`) · [Estudo de Caso](../implementations/plano-030-onda1-observador-gpu-global-e-higiene-conexoes.md)
**Itens cobertos:** `OPT-02`, `OPT-06`, `OPT-03`, `OPT-04`, `OPT-05` *(`OPT-01` original reprovado — `100 ms` continua disponível sem piso forçado nem pausa em background; substituído pelo pacote de calibração sob demanda + 3 camadas NVML + seletor `100ms`–`1min` + redraw inteligente no `web/app.js`)*
**SemVer alvo:**
- `media8-engine`: `1.13.1` → `1.14.0` (`MINOR` — altera o default de `GET /v1/projects` para `tier="hot"` e adiciona variáveis `OBSERVER_GPU_*` e `SATELLITES_CACHE_TTL_SEC`)
- `media8-dashboard` / `media8-observer`: `1.0.0` → `1.1.0` (`MINOR` — expõe API interna somente leitura na rede `m8-internal`)
- Satélites GPU (`bgremover`, `whisperx`, `rea-video`, `m8-voicebox`): bump `PATCH`

**Repositórios / pastas afetadas:**
- `G:\DEV\Media8\media8-dashboard` (`media8-observer`)
- `G:\DEV\Media8\media8-engine`
- `G:\DEV\Media8\background-remover`
- `C:\Users\Havenox\aplicacoes\whisperx` *(pasta sem Git — exige backup SHA-256 obrigatório antes da edição)*
- `G:\DEV\Media8\rea-video`
- `G:\DEV\Media8\m8-voicebox`
- *(Apenas verificado — sem quebra: `G:\DEV\Media8\media8-engine-client` já envia `tier` explicitamente em `m8.py:712`.)*

---

## 1. Contexto, Evidências Medidas e Princípios Inegociáveis

Durante a auditoria ao vivo de `2026-12-19` (10h–17h de uptime ocioso, `engine_version=1.13.1`), foram medidas as seguintes causas de retenção de memória e pressão contínua na GPU/WDDM:

- **`dwm.exe` (PID `1336`):** `3.450,5 MB` de VRAM dedicada (sintoma de engasgo na aceleração de hardware do Chrome, WhatsApp Web e apps JS).
- **Spawns de `nvidia-smi` em 5 containers GPU ociosos:** `media8-engine` (`13` processos/10s, PID `33.969` em 10h), `m8-voicebox` (`13`/10s, PID `33.115`), `bgremover` (`7`/10s), `whisperx` (`7`/10s), `rea-video` (`7`/10s). Latência de `GET /health` da engine com picos de `1.178–1.577 ms`.
- **`vmmemWSL` / Commit Windows:** `15.586,8 MB` comprometidos pelo WSL2 (apenas `1,7 GB` de `AnonPages` e `10,55 GB` de `Cached` Linux retidos porque `load average` fica em `0.86 / 1.01 / 0.91`, impedindo `autoMemoryReclaim=gradual`), elevando commit do Windows a `36,66 GB / 48,83 GB (75%)` e `Memory Compression` a `7,19 GB`.
- **`media8-engine` (RSS interno):** `VmRSS = 238,9 MB` (`RssAnon = 196,6 MB`, `[heap] = 107,9 MB`, `VmHWM == VmRSS`, 17 threads, 16–20 FDs) vs. baseline limpo de `126,0 MB` (`+113 MB` retidos). Benchmarks isolados no container comprovaram retenção permanente pós-`gc.collect()`:
  - `500× sqlite3.connect()` sem `.close()`: **`+14,2 MB`**
  - `10× boto3.client("s3")` sem `.close()`: **`+13,2 MB`**
  - `200× httpx.AsyncClient()` em `probe_satellites`: **`+6,2 MB`**

### Princípios Inegociáveis desta Onda

1. **`OPT-01` original removido — `100 ms` 100% preservado quando escolhido:** não impor piso maior que `100 ms` nem pausar na marra por `document.hidden`. Em vez disso, o seletor é ampliado para `100ms, 300ms, 500ms, 1s, 3s, 5s, 10s, 30s, 1min`, o observer usa ritmo sob demanda (com dashboard fechado fica em eco `5–10 s` porque a engine não precisa de tick contínuo), a coleta NVML é dividida em 3 camadas (`1 s` ativo / `5 s` ocioso para métricas secundárias) e o `web/app.js` só redesenha gráficos `<canvas>` quando entra ponto novo.
2. **Observador Global apenas para leitura/telemetria:** o `media8-observer` centraliza a leitura de hardware/GPU via `pynvml` (`0 MB` VRAM, `~1–2 MB` RAM, zero subprocessos). Workers **PyTorch/CUDA** de execução de IA permanecem isolados por container para garantir drain e liberação total dos 12 GB de VRAM entre tarefas.
3. **`gpu_lock` / `ResourceScheduler` 100% na engine:** a fila, os pools e os leases de GPU não saem da `media8-engine`.
4. **Sem dependência crítica da engine no observer:** se o `media8-observer` estiver fora do ar ou lentificar, `GET /health` da engine responde `200 OK` rapidamente (`timeout = 300 ms`), devolvendo `gpu_available: false` (ou fallback pontual `pynvml` cacheado) — **nunca** `subprocess.run(["nvidia-smi"])` no event loop.
5. **Padrão explícito `abre → opera → fecha`:** nenhuma conexão SQLite (`engine_jobs.db`) nem cliente S3 (`boto3`) fica aberto ao final da operação.

---

## 2. Arquitetura do Observador Global de Hardware/GPU (`OPT-02` + `OPT-06`)

```mermaid
flowchart LR
    GPU["RTX 5070 (Driver NVML)"] --> OBS["media8-observer<br/>(pynvml em memória · 0 subprocessos)"]
    OBS -- "Push :8789 (inalterado · tick 100 ms)" --> DASH["media8-dashboard (:8788)"]
    OBS -- "GET :8791/internal/gpu<br/>GET :8791/internal/hardware<br/>(somente m8-internal · 0 portas host)" --> ENG["media8-engine (:8780)<br/>/health + MCP + gpu_lock"]
    ENG -- "GET /health (cache 12 s · AsyncClient único)" --> BGR["bgremover (:8765)<br/>sem nvidia-smi"]
    ENG -- "GET /health (cache 12 s · AsyncClient único)" --> WHX["whisperx (:8770)<br/>sem nvidia-smi"]
    ENG -- "GET /health (cache 12 s · AsyncClient único)" --> REA["rea-video (:8785)<br/>sem nvidia-smi"]
    ENG -- "GET /health (cache 12 s · AsyncClient único)" --> VBX["m8-voicebox (:17493)<br/>sem nvidia-smi"]
```

---

## 3. Especificação Cirúrgica por Item e Repositório

### 3.1 `OPT-02` Parte A — Observador Global, Calibração NVML, Ticks (`100ms`–`1min`) e Redraw Inteligente (`media8-dashboard`)

- **Arquivos:**
  - `G:\DEV\Media8\media8-dashboard\config.json`
  - `G:\DEV\Media8\media8-dashboard\relay\config.go` (`defaultConfig`: `MaxTickMs=60000`, `AllowedTicksMs=[100, 300, 500, 1000, 3000, 5000, 10000, 30000, 60000]`)
  - `G:\DEV\Media8\media8-dashboard\relay\store.go` (`L167`, `L205`: `stale` dinâmico `max(cfg.StaleThresholdMs, recTick*2 + 5000)` para evitar falso banner em `30s`/`1min`)
  - `G:\DEV\Media8\media8-dashboard\relay\main_test.go`
  - `G:\DEV\Media8\media8-dashboard\observer\src\observer\config.py`
  - `G:\DEV\Media8\media8-dashboard\observer\src\observer\hardware.py` (3 camadas de coleta NVML)
  - `G:\DEV\Media8\media8-dashboard\observer\src\observer\internal_server.py` *(novo módulo leve usando stdlib `asyncio.start_server`, zero novas dependências em `requirements.txt`)*
  - `G:\DEV\Media8\media8-dashboard\observer\src\observer\main.py`
  - `G:\DEV\Media8\media8-dashboard\web\app.js`
  - `G:\DEV\Media8\media8-dashboard\docker-compose.yml`
  - `G:\DEV\Media8\media8-dashboard\observer\tests\test_observer.py`
- **Configuração de ticks (`config.json` + `relay/config.go`):**
  - Opções oficiais do seletor: **`100ms, 300ms, 500ms, 1s, 3s, 5s, 10s, 30s, 1min`** (`[100, 300, 500, 1000, 3000, 5000, 10000, 30000, 60000]`).
  - `min_tick_ms = 100`, `max_tick_ms = 60000` (`100 ms` permanece 100% disponível quando selecionado).
  - Formatação amigável no seletor de `web/app.js`: `60000` → `"1min"`, demais `>= 1000` → `"Xs"`, `< 1000` → `"Xms"`.
- **Ritmo sob demanda (quem manda na velocidade):**
  - A `media8-engine` **não** precisa de tick contínuo (seu `gpu_lock` / scheduler decide por orçamento fixo em MB/slots; GPU é lida apenas de forma informativa em `GET /health` e MCP `m8_health_and_gpu_status`).
  - **Com `0` viewers no dashboard:** o observer fica em modo eco calmo (`eco_tick_ms`: `5–10 s`).
  - **Se engine/MCP pedir `/internal/gpu` com snapshot mais velho que `1–2 s`:** o observer executa **1 leitura rápida sob demanda** (`~0,7 ms`, apenas `VRAM` + `GPU%`) e devolve fresquinho.
  - **Com dashboard aberto:** o ritmo é o **menor tick escolhido entre os viewers conectados** (`100ms` a `1min`).
- **3 camadas de coleta em `hardware.py` (custos reais medidos no container):**

  | Camada | Métricas | Custo medido | Cadência |
  | :---: | :--- | :---: | :--- |
  | **1 (Tempo real)** | `CPU % + RAM + Load` (`psutil`), `VRAM usada/livre`, `GPU %` | `0,039 ms` + `0,053 ms` + `0,677 ms` | Acompanha o tick escolhido (até **`100 ms`**) |
  | **2 (Secundárias — só dashboard)** | `NVENC % + NVDEC %`, `Clock SM (MHz)`, `Potência (W)` + `Temperatura (°C)` | `1,001 ms` + `0,236 ms` + `0,156 ms` | Teto de **`1 s` (ativo)** / **`5 s` (ocioso)** |
  | **3 (Estáticas / lentas)** | `Nome da GPU` + `Limite de Watts (250 W)` · `Jobs` · `Satélites` · `Disco` | `0,048 ms` (boot) · HTTP · HTTP · `0,140 ms` | **1× no boot** · `1 s` ativo / `3–5 s` ocioso (respeitando `max(base_ms, tick_ms)`) · `10–15 s` · `30 s` |

  - Impacto zero na engine: `NVENC %`, `NVDEC %`, `Clock SM`, `Potência (W)` e `Temperatura (°C)` nem são lidos nem usados pela `media8-engine` (100% exclusivos do painel).
  - Ganho imediato mesmo em `100 ms`: cai de 8 chamadas NVML/tick para apenas **2 chamadas NVML** (`VRAM` + `GPU%`).
- **Salvaguardas para ticks longos (`30s` e `1min`):**
  - `relay/store.go` (`L167`, `L205`): limiar de `stale` dinâmico `max(cfg.StaleThresholdMs, int64(recTick)*2 + 5000)` para evitar falso banner de "dados desatualizados".
  - `observer/src/observer/main.py`: task dedicada atualizando `/tmp/observer_health.json` a cada `5 s` (independente de `tick_ms`), evitando falso `unhealthy` no healthcheck Docker (`< 20 s`) quando o usuário escolher `30s` ou `1min`.
- **Redraw inteligente no `web/app.js` (sem mexer em `100 ms`):**
  - Números e barras principais (`GPU %`, `VRAM`, `CPU %`, `RAM`) continuam atualizando no tick escolhido (até `100 ms`).
  - Os 4 `<canvas>` de histórico (`chart-gpu`, `chart-vram`, `chart-cpu`, `chart-power`) só redesenham quando realmente entra um ponto novo no histórico (1×/s) ou ao redimensionar a janela — cortando `~90%` das pinturas GPU no Chrome / `dwm.exe`.
  - Tabelas DOM de jobs e satélites só re-renderizam quando o conteúdo mudar.
- **Servidor interno (`internal_server.py`):**
  - Variável nova: `OBSERVER_INTERNAL_PORT` (default `8791`, bind `0.0.0.0:8791` exclusivamente nas redes Docker internas; **nenhum** mapeamento `ports:` no `docker-compose.yml`).
  - `GET /internal/gpu` → retorna o último `gpu_metrics` em memória (com leitura rápida sob demanda de `VRAM` + `GPU%` se snapshot > `1–2 s`): `available`, `name`, `vram_total_mb`, `vram_free_mb`, `vram_used_mb`, `gpu_util_pct`, `temp_c`, `power_w`, `ts`.
  - `GET /internal/hardware` → retorna `gpu`, `host`, `disk`, `ts` em memória (para futuros consumidores internos).
  - Qualquer outro caminho retorna `404`; qualquer método fora `GET`/`HEAD` retorna `405`.
  - Sobe junto com `run_observer()` e encerra limpo no bloco `finally`.

### 3.2 `OPT-02` Parte B — Consumo na `media8-engine` (zero `nvidia-smi` no `/health` e MCP)

- **Arquivos:**
  - `.env.example`
  - [`src/media8_engine/config.py`](../../src/media8_engine/config.py)
  - [`src/media8_engine/gpu_lock.py`](../../src/media8_engine/gpu_lock.py#L17-L48)
  - [`src/media8_engine/api.py`](../../src/media8_engine/api.py#L195-L210) e [`#L328-L346`](../../src/media8_engine/api.py#L328-L346)
  - [`src/media8_engine/mcp_gateway.py`](../../src/media8_engine/mcp_gateway.py#L171-L179)
- **Novas variáveis em `Settings` (`config.py`) e `.env.example`:**
  - `observer_gpu_url: str = "http://media8-observer:8791/internal/gpu"`
  - `observer_gpu_timeout_sec: float = Field(default=0.3, gt=0)`
  - `observer_gpu_cache_ttl_sec: float = Field(default=1.5, ge=0)`
- **Implementação:**
  - Nova função assíncrona `inspect_gpu_async(settings, *, client=None)` em `gpu_lock.py` com cache TTL em memória (`observer_gpu_cache_ttl_sec`, `1,5 s`), preservando 100% do schema JSON atual (`gpu_available`, `gpu_name`, `vram_total_mb`, `vram_free_mb`, `vram_used_mb`, `gpu_util_pct`).
  - Reutilizar um único `httpx.AsyncClient` compartilhado criado no `lifespan` de `api.py` e fechado com `await client.aclose()` no `finally`.
  - Se `observer_gpu_url` estiver vazio, inacessível ou exceder `300 ms`, devolver resposta segura sem bloquear o event loop (`gpu_available: False`, demais campos `None`) — opcionalmente aceitando fallback pontual `pynvml` cacheado caso instalado, **nunca** `subprocess.run(["nvidia-smi"])`.
  - Manter `inspect_gpu()` síncrona intacta apenas para compatibilidade legada/testes que a chamem diretamente (mas removê-la do fluxo de `GET /health` e `m8_health_and_gpu_status`).

### 3.3 `OPT-06` — Remover `nvidia-smi` do `/health` dos 4 Satélites GPU

Como só existe 1 RTX 5070 e a telemetria global vem do `media8-observer`, o `/health` dos satélites passa a responder apenas saúde do serviço e `worker_active` (`< 1 ms`, zero toque na GPU):

1. **`background-remover` (`G:\DEV\Media8\background-remover`):**
   - `src/bgremover/api.py` (`L130-L150`): remover chamada `get_gpu_info()` do `/health`.
   - Retornar `cuda_available` de flag leve cacheada no boot e `gpu_name=None, vram_total_mb=None, vram_free_mb=None` (todos já `Optional` em `schemas.py:148-153`).
   - Manter `get_gpu_info()` somente em `cli.py` para diagnóstico manual.
2. **`whisperx` (`C:\Users\Havenox\aplicacoes\whisperx` — sem Git):**
   - **Obrigatório:** gerar backup SHA-256 de `C:\Users\Havenox\aplicacoes\whisperx\src` antes de editar.
   - `src/whisperx_svc/api.py` (`L93-L108`): remover `get_gpu_info()` do `/health`; responder `gpu_available` de flag leve cacheada no boot, `gpu_name=None, vram_total_mb=None, vram_free_mb=None`, mantendo `worker_active`, `queue_depth` e `hf_token_configured`.
3. **`rea-video` (`G:\DEV\Media8\rea-video`):**
   - `src/rea_video_svc/api.py` (`L100-L118`): remover `get_gpu_info()` do `/health`; manter `caps` cacheado, `worker_active`, `queue_depth` e `disk`.
4. **`m8-voicebox` (`G:\DEV\Media8\m8-voicebox`):**
   - Remover `query_nvidia_smi()` de `collect_enriched_health()` (`m8_satellite/gpu_coordinator.py`) e de `_healthy_recycling_payload()` (`m8_satellite/supervisor.py:40-53`), mantendo `worker_active`, `loaded_models`, `queue_depth` e `active_gpu_calls`.
   - Preservar `query_nvidia_smi()` apenas em `POST /internal/drain` (`supervisor.py:264`), que só executa após reciclagem explícita do worker.

### 3.4 `OPT-03` — Reuso de `httpx.AsyncClient` + cache TTL em `probe_satellites()` (`media8-engine`)

- **Arquivos:**
  - [`src/media8_engine/config.py`](../../src/media8_engine/config.py) e `.env.example`
  - [`src/media8_engine/clients.py`](../../src/media8_engine/clients.py#L140-L167)
  - [`src/media8_engine/api.py`](../../src/media8_engine/api.py#L195-L210) e [`#L348-L350`](../../src/media8_engine/api.py#L348-L350)
  - [`src/media8_engine/mcp_gateway.py`](../../src/media8_engine/mcp_gateway.py#L177)
- **Config nova:** `satellites_cache_ttl_sec: float = Field(default=12.0, ge=0)`.
- **Implementação:**
  - Criar `SatelliteProber` (ou gerenciar um `httpx.AsyncClient(timeout=3.0)` compartilhado no `lifespan` de `api.py`, fechado no `finally`) com cache TTL (`12 s`) protegido por `asyncio.Lock` anti-stampede e flag `force_refresh: bool = False`.
  - Preservar a assinatura `probe_satellites(settings, *, client=None, force_refresh=False)` para compatibilidade com testes existentes.
  - Em `GET /v1/satellites`, reutilizar o prober compartilhado; no MCP `m8_health_and_gpu_status`, usar o mesmo helper (opcionalmente com `force_refresh=True` apenas se solicitado).

### 3.5 `OPT-04` — Fechamento imediato de SQLite (`abre → opera → fecha`) em `EngineJobQueue`

- **Arquivo:** [`src/media8_engine/job_queue.py`](../../src/media8_engine/job_queue.py#L142-L148) e [`#L524-L552`](../../src/media8_engine/job_queue.py#L524-L552)
- **Implementação:**
  - Converter `_connect(self)` para `@contextmanager`:
    ```python
    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()
    ```
  - Garante fechamento imediato e determinístico em **todos os 17 pontos** `with self._lock, self._connect() as conn:` sem mudar a semântica transacional (commit em sucesso, rollback em exceção).
  - Em `get_batch_summary()` (`:524-552`), extrair helper `_list_jobs_with_conn(conn, ...)` para eliminar a abertura da segunda conexão aninhada via `self.list_jobs()` (`:537`).
- **Teste novo:** confirmar que tentar `conn.execute("SELECT 1")` após sair de `with queue._connect() as conn:` levanta `sqlite3.ProgrammingError: Cannot operate on a closed database`, e validar estabilidade de RSS em 500 chamadas em loop.

### 3.6 `OPT-05` — `GET /v1/projects` default `tier="hot"` + cliente S3 único com fechamento imediato

- **Arquivos:**
  - [`src/media8_engine/api.py`](../../src/media8_engine/api.py#L516-L521) e [`#L552`](../../src/media8_engine/api.py#L552)
  - [`src/media8_engine/storage_manager.py`](../../src/media8_engine/storage_manager.py#L63-L100), `#L187`, [`#L383-L448`](../../src/media8_engine/storage_manager.py#L383-L448), `#L637`, `#L751`, `#L793`, `#L875`, `#L929`
  - [`tests/test_plano017_listing.py`](../../tests/test_plano017_listing.py#L74-L105)
- **Implementação:**
  1. Alterar default de `GET /v1/projects` (`api.py:518`) e `project_catalog()` (`storage_manager.py:383`) de `tier="all"` para `tier="hot"`.
  2. Em `list_all_projects()` (`storage_manager.py:419-420`), passar `tier="all"` explicitamente para manter `m8_projects_list` (MCP) e testes existentes de `list_all_projects` intactos.
  3. Em `_create_s3_client()` (`storage_manager.py:63-91`), usar `boto3.session.Session().client(...)` em vez de `boto3.client(...)` (elimina corrida de thread no `boto3.DEFAULT_SESSION`).
  4. Criar `@contextmanager def _managed_s3_client(settings, s3_client=None, *, catalog_only=False)`:
     - Se `s3_client is not None`, faz `yield s3_client` sem fechar o cliente fornecido externamente.
     - Se `s3_client is None`, cria via `_create_s3_client(...)` (preservando os 8 monkeypatches existentes na suíte de testes) e fecha em `finally` com `close = getattr(client, "close", None); if callable(close): close()`.
  5. Em `project_storage_status()` (`storage_manager.py:423-448`), consultar `Catalog(settings.state_dir).active(project_id)` **antes** de criar qualquer cliente S3; se precisar de S3 (para `_v2_status`, `_locate_project` ou `_s3_list_objects`), abrir **um único** `_managed_s3_client` no escopo da operação e repassá-lo a todas as subchamadas.
  6. Aplicar `_managed_s3_client` em todos os demais call sites (`project_catalog`, `_locate_project`, `_transition_legacy`, `transition_tier`, `verify_hydrate_inputs`, `_purge_legacy`, `purge_total` e `POST /v1/storage/gc` em `api.py:552`).
  7. Atualizar `tests/test_plano017_listing.py`: ajustar linha `101` para `?tier=all&include_sizes=false`, adicionar teste garantindo que `GET /v1/projects?include_sizes=false` usa default `hot` (`s3_calls == []`), e adicionar teste confirmando chamada de `client.close()` ao final de operações S3.
  8. **Nota sobre `media8-engine-client`:** `m8.py:712` já envia `tier=<args.tier>` explicitamente; zero quebra imediata (decisão futura opcional se o CLI também deve ter default `hot`).

---

## 4. Ordem Segura de Execução, Backup e Rollback

### Pré-deploy obrigatório
1. Snapshot SHA-256 de `C:\Users\Havenox\aplicacoes\media8-engine\.env`, `data\state\engine_jobs.db` e `C:\Users\Havenox\aplicacoes\whisperx\src`.
2. Tags Docker de reversão antes do rebuild/recreate: `rollback-pre-plano030` em cada imagem alterada (`m8-media8-observer`, `m8-bgremover`, `m8-whisperx`, `m8-rea-video`, `m8-voicebox`, `m8-media8-engine`).

### Ordem de deploy (zero downtime e retrocompatibilidade)
1. **`media8-observer`** (`media8-dashboard` stack) — passa a expor `:8791/internal/gpu` e `:8791/internal/hardware` somente em `m8-internal` (100% compatível com a engine atual).
2. **4 satélites GPU** (`bgremover`, `whisperx`, `rea-video`, `m8-voicebox`) — removem `nvidia-smi` do `/health`.
3. **`media8-engine` (`1.14.0`)** — ativa leitura do observer global, `probe_satellites` compartilhado/cacheado, fechamento imediato do SQLite e S3 (`tier="hot"` + `close()`).

### Rollback (~25 s por serviço)
- Restaurar a tag `:rollback-pre-plano030` e executar `docker compose up -d --no-deps --force-recreate <servico>` (plus restauração do `.env` / `whisperx\src` a partir do backup SHA-256 se necessário).

---

## 5. Plano de Validação e Critérios de Aceite

- [x] Testes unitários passando em `media8-observer` (`7 passed`), relay Go (`4/4 PASS`), nos satélites com suíte (`bgremover 4 passed`, `m8-voicebox 23 passed`) e na suíte completa da `media8-engine 1.14.0` (`259/259` efetivamente verdes: `258 passed` na corrida geral + `test_opus_flag_and_warm_reuse` com `unset MEDIA_PORTARIA_AUDIO_POLICY`).
- [x] Validação ao vivo em produção: **0 processos `nvidia-smi`** criados na `media8-engine` e nos 4 satélites GPU (`media8-engine` e `m8-voicebox`: `0` spawns em 10–21 s; demais: apenas healthcheck Docker a cada `15–30 s`).
- [x] Latência de `GET /health` da `media8-engine` (`127.0.0.1:8780`): **`5,5–9,7 ms`** (`< 50 ms`, eliminando os picos de `1.178–1.577 ms`).
- [x] `GET /v1/satellites` respondendo `7/7` saudáveis (**`2,6 ms`** em cache hit / **`20,7 ms`**) com `httpx.AsyncClient` único e TTL `12 s`.
- [x] `GET /v1/jobs` fechando conexões SQLite imediatamente (`closed_after_ctx=True`, `delta_fd=0` e **`+0,02 MB`** em `500× list_jobs() + get_batch_summary()` sobre cópia real de `engine_jobs.db`, vs **`+14,2 MB`** antes).
- [x] `GET /v1/projects?include_sizes=false` sem parâmetros respondendo somente `HOT` (`218` projetos em **`201,9 ms`**, vs `12,8 s` com `?tier=all`); `?tier=all` e `?tier=warm` fechando o cliente S3 ao finalizar.
- [x] Dashboard `:8788` (`1.1.0`) expondo as 9 opções de tick (`100ms, 300ms, 500ms, 1s, 3s, 5s, 10s, 30s, 1min`), sem falso `stale` (`stale: false`, `snapshot_age_ms: 42`) nem container `unhealthy` (`10/10` containers `healthy`).
- [x] Com dashboard fechado (`0` viewers), `media8-observer` opera em eco (`5–10 s`) e `GET /internal/gpu` dispara leitura rápida sob demanda (`~0,7 ms`) se o snapshot tiver mais de `1–2 s` (coberto em `test_observer.py`).
- [x] Coleta NVML em 3 camadas validada em `hardware.py` e `test_observer.py`: `VRAM` + `GPU%` no tick, `NVENC/NVDEC` + `Clock SM` + `Watts` + `Temp` com teto de **`1 s` (ativo) / `5 s` (ocioso)**, e `name` + `power_limit_w` lidos 1× no boot.
- [x] Redraw dos 4 `<canvas>` no `web/app.js` limitado a quando entra ponto novo no histórico (1×/s) ou resize, mesmo com tick em `100 ms`.

---

## 6. Mapa das Demais Ondas Reorganizadas (`OPT-07`–`OPT-17`)

Os 11 itens restantes foram reorganizados em 3 ondas independentes no [`backlog.md`](../backlog.md) para discussão futura:

- **Onda 2 (`P1` — 4 itens · Limpeza de vazamentos de conexão, formulários e baseline de RAM):** `OPT-07`, `OPT-08`, `OPT-09`, `OPT-10`.
- **Onda 3 (`P2` — 4 itens · Eliminação de picos gigantes de RAM em tarefas pesadas e resiliência de drain):** `OPT-11`, `OPT-12`, `OPT-13`, `OPT-14`.
- **Onda 4 (`P3` — 3 itens · Higiene de longo prazo para uptimes de semanas):** `OPT-15`, `OPT-16`, `OPT-17`.
