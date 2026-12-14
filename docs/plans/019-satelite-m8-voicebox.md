# Plano 019 · Satélite `m8-voicebox` (Estúdio de Voz Standalone + Integração Completa na `media8-engine`)

**Status:** Em execução (Fase 0 iniciada em 14/12/2026)  
**Data:** 14/12/2026  
**Escopo:** Novo satélite `m8-voicebox` (7º satélite), evolução `MINOR` da `media8-engine` (`1.8.1` → `1.9.0`), evolução `MINOR` do `media8-engine-client` (`1.5.0` → `1.6.0`) e catalogação operacional no `Havenox-PC`.  
**Origem técnica:** Análise do código-fonte de `jamiepine/voicebox` (v0.7.x), contratos do `ResourceScheduler` / `ResidentGpuLane` / Portaria de Mídia da `media8-engine` e diretrizes de `Havenox-PC/AGENTS.md`.

---

## 1. Objetivo e Decisões Fechadas

Adicionar o **Voicebox** como o 7º satélite oficial da `media8-engine` sob o nome **`m8-voicebox`**, operando simultaneamente em dois modos sem conflito:

1. **Modo Standalone (UI Web + API direta na LAN):** acesso via navegador em `http://192.168.18.18:8795` (mesmo padrão do `background-remover` em `:8765/ui`) para clonar vozes, testar engines TTS, ajustar efeitos `pedalboard`, montar *Stories* multi-track e operar dublagens visualmente.
2. **Modo Satélite Integrado (Engine REST + MCP + CLI):** qualquer agente no host ou na rede chama a `media8-engine` (`:8780`) e acessa **100% das capacidades oferecidas pela interface do Voicebox** (perfis, clonagem, *Voice Design*, geração nos 9 engines TTS, efeitos `pedalboard` e presets, versões/takes, *Stories* multi-track, dublagem de vídeo, gestão de modelos e capturas), com entrega direta nos projetos HOT via **Portaria de Mídia** (`SHA-256`, `media_identity.json`, políticas `role_based`).

### Decisões Arquiteturais Aprovadas

| Decisão | Escolha Definida | Consequência Técnica |
| --- | --- | --- |
| **Estratégia Git** | Repositório próprio **privado** (`git@github.com:Havenox/m8-voicebox.git`) com remote `upstream` em `https://github.com/jamiepine/voicebox.git` | Privacidade total das configs Media8 + capacidade integral de puxar atualizações do original via `git fetch upstream` + contribuição pontual via fork futuro. |
| **Topologia de Pastas** | Dev: `G:\DEV\Media8\m8-voicebox` · Prod: `C:\Users\Havenox\aplicacoes\m8-voicebox` · Referência original `G:\DEV\AI\voicebox` intocada | Espelha `media8-engine`, `background-remover` e `m8-media-downloader`. Deploy em produção exclusivamente via `git pull --ff-only`. |
| **Efemeridade das Gerações** | **Efêmero por padrão** nas chamadas da `media8-engine` (espelhando `bgremover` / Plano 006) | Após a Portaria validar `SHA-256` e publicar no projeto (`D:\M8StudioData`), o artefato temporário no `m8-voicebox` é removido em `try/finally`. Perfis, amostras e presets permanecem persistentes. |
| **Concorrência de GPU** | **Fila unificada via `ResourceScheduler`** tanto para a engine quanto para a UI standalone | Zero colisão de VRAM com `bgremover`, `whisperx`, `rea-video`, `hf-renderer` e `media8-qa` na RTX 5070 (12 GB). |
| **Armazenamento de Modelos (15–30 GB)** | **Volume nomeado Docker independente e compartilhado (`m8_hf_cache`, `external: true`)** | **Verificação real de disco (14/12/2026):** `C:\` = `402,59 GB` livres, `D:\` = `346,30 GB` livres, `G:\` = `26,10 GB` livres. Com `402,59 GB` livres em `C:\`, o `m8_hf_cache` em ext4 nativo no WSL2 (`docker_data.vhdx`, `71,61 GB`) tem margem ampla para imagem CUDA (~10–14 GB) + pesos (15–30 GB), entregando leitura **2x–4x mais rápida** que `9p`, symlinks nativos e compartilhamento sem duplicação por futuros containers IA (`HF_HOME=/models/huggingface`). Dados operacionais (`state`, `generations`, `dub`, `captures`) seguem em bind mounts locais em `aplicacoes\m8-voicebox\data\`. |

### 5 Ajustes Obrigatórios Incorporados

1. **Verificação real de disco pré-`m8_hf_cache`:** espaços reais medidos via `Get-PSDrive C,D,G` (`C:` 402,59 GB livres; `D:` 346,30 GB livres; `G:` 26,10 GB livres) — nunca assumir valores antigos nem instalar venvs/`node_modules` em `G:\`.
2. **Padrão do Plano 017 (`request_id` + CLI resiliente):** todas as operações pesadas de `/v1/voice/*` na `media8-engine` aceitam `request_id` idempotente na fila; os comandos pesados de `m8.py voice` (`1.6.0`) usam submissão assíncrona com polling transparente e `Ctrl+C` seguro (`JobWaitInterrupted`), mantendo `--no-wait`, `--batch` e `--request-id`.
3. **Padrão do Plano 018 (zero tetos arbitrários + zero-copy):** remoção de limites arbitrários em MB para mídia no `m8-voicebox` (apenas guarda de espaço livre real com **`HTTP 507`**) e acesso zero-copy somente leitura via `/data/m8studio:ro` para dublagem e extração de amostras de projetos HOT.
4. **Segurança do GPU Lock:** `m8-voicebox` só aceita o bypass de `X-M8-Scheduler-Lease` quando acompanhado de **`X-API-Key` válida** (`M8_VOICEBOX_API_KEY`); a `ResidentGpuLane` na `media8-engine` só libera a GPU após o satélite confirmar término/cancelamento efetivo da inferência (`active_gpu_calls == 0`) e descarga de modelos (`drained == true`).
5. **Smoke-test de dependências na Fase 1:** validar a importação de todos os engines instalados no venv CUDA 12.8 (`torch` CUDA `sm_120`, `qwen_tts`, `chatterbox`, `tada`, `omnivoice`, `kokoro`, `zipvoice`, `linacodec`, `pedalboard`, `onnxruntime`, `onnx_asr`, `stretch`, `fastmcp` e módulos `backend.backends.*`) antes de avançar para a Fase 2.

---

## 2. Topologia de Repositórios, Branches e Manutenção Upstream

### 2.1 Estrutura de Diretórios

- **`G:\DEV\AI\voicebox`** — permanece intocado (referência original).
- **`G:\DEV\Media8\m8-voicebox`** — repositório oficial de desenvolvimento.
  - `origin`: `git@github.com:Havenox/m8-voicebox.git` (privado)
  - `upstream`: `https://github.com/jamiepine/voicebox.git` (público, leitura)
  - Branch `upstream-main`: espelho puro de `upstream/main` (nunca recebe commits locais).
  - Branch `main`: branch de produção Media8 (base para deploy em `aplicacoes\m8-voicebox`).
- **`C:\Users\Havenox\aplicacoes\m8-voicebox`** — clone de produção do `origin` (branch `main`).
  - Nunca editar código aqui; toda mudança passa por commit/push em `G:\DEV\Media8\m8-voicebox` seguido de `git pull --ff-only`.
  - `.env` único na raiz (ignorado no `.gitignore`), bind mounts relativos autocontidos.

### 2.2 Regra de Diff Mínimo (Atualização Limpa do Upstream)

Para evitar conflitos ao trazer novas versões do `jamiepine/voicebox` (que recebe commits diários e novos engines como `zonos3_mini` / `Qwen3-ASR`), toda customização Media8 vive isolada em arquivos próprios:

```text
m8-voicebox/
├── m8_satellite/                  # Camada exclusiva Media8 (desacoplada do upstream)
│   ├── __init__.py
│   ├── app.py                     # Wrapper ASGI que envolve backend.app:create_app()
│   ├── config.py                  # Settings M8_* (GPU Lock, idle unload, GC, auth)
│   ├── gpu_coordinator.py         # Integração com /v1/gpu-lock da engine + anti-deadlock
│   ├── idle_reaper.py             # Auto-unload de VRAM + GC 4 camadas (TTL/LRU/órfãos)
│   ├── health_ext.py              # Enriquecimento do /health + /internal/drain + /internal/gc
│   └── tests/                     # Suíte de testes unitários da camada satélite
├── Dockerfile.cuda                # Imagem NVIDIA CUDA 12.8 (RTX 5070 sm_120) + SPA Web
├── docker-compose.yml             # Compose de produção interna Media8 (m8-internal + LAN :8795)
├── .env.example                   # Template de variáveis de produção
└── AGENTS.md                      # Regras de dev, deploy e sync com upstream
```

**Alterações aceitáveis em arquivos upstream:** idealmente **zero** (injeção via wrapper ASGI e monkey-patch controlado no bootstrap de `m8_satellite/app.py`, validado por testes automatizados que quebram cedo caso o upstream mude assinatura interna).

### 2.3 Procedimento Padrão de Sincronização com `upstream`

```powershell
Push-Location G:\DEV\Media8\m8-voicebox
git fetch upstream
git checkout upstream-main
git merge --ff-only upstream/main
git checkout main
git merge upstream-main
# Rodar testes do wrapper e build local antes de push
Pop-Location
```

---

## 3. Infraestrutura Docker, CUDA 12.8 (`sm_120`) e Armazenamento

### 3.1 `Dockerfile.cuda` (RTX 5070 Blackwell)

O `Dockerfile` original do Voicebox suporta apenas `cpu` e `rocm` (`python:3.12-slim`). O `Dockerfile.cuda` do `m8-voicebox` adotará build multi-estágio em 3 fases:

1. **Estágio 1 (`frontend` — `oven/bun:1`):** compila a SPA React (`web/dist`) com normalização CRLF (mesmo processo já validado no upstream).
2. **Estágio 2 (`backend-builder` — `nvidia/cuda:12.8.0-devel-ubuntu24.04` ou `runtime` + Python 3.12 + `uv`):**
   - Instala `torch>=2.10.0` e `torchaudio>=2.10.0` explicitamente do índice `--index-url https://download.pytorch.org/whl/cu128` (suporte nativo `sm_120` + piso CVE-2026-24747).
   - Instala `backend/requirements.txt`, `backend/requirements-nodeps.txt` (`--no-deps`: `chatterbox-tts`, `hume-tada`, `omnivoice`) e `Qwen3-TTS` com `--extra-index-url https://download.pytorch.org/whl/cu128` para impedir downgrade/substituição acidental do wheel CUDA.
   - Mantém `onnxruntime>=1.20` (CPU) para UVR-MDX-NET/Parakeet na Fase 1, evitando conflito de libs cuDNN/CUDA dentro do container (revisável em benchmark caso dublagem demande aceleração ONNX).
3. **Estágio 3 (`runtime` — `nvidia/cuda:12.8.0-runtime-ubuntu24.04`):**
   - Instala `python3.12`, `ffmpeg`, `sox` (obrigatório para `qwen-tts`), `gcc`/`g++` (obrigatório para JIT do Triton/CUDA), `curl`, `ca-certificates`.
   - Copia `/opt/venv`, `backend/`, `m8_satellite/`, `legal/` e `/app/frontend/` (SPA).
   - `CMD ["uvicorn", "m8_satellite.app:app", "--host", "0.0.0.0", "--port", "17493"]`.
   - `HEALTHCHECK` apontando para `http://localhost:17493/health`.

### 3.2 `docker-compose.yml` de Produção Interna (`C:\Users\Havenox\aplicacoes\m8-voicebox`)

| Parâmetro | Valor de Produção | Motivo |
| --- | --- | --- |
| `container_name` | `m8-voicebox` | Consistência com `m8-media-downloader` e `media8-engine`. |
| `image` | `m8-voicebox:cuda12.8` | Mesmo padrão `*:cuda12.8` dos demais satélites GPU. |
| `ports` | `0.0.0.0:${PORT:-8795}:17493` | Alinhado à faixa da família Media8 (`8765`, `8770`, `8780`, `8785`, `8790`, **`8795`**). |
| `networks` | `default` + `m8-internal` (`external: true`) | Engine fala via `http://m8-voicebox:17493` sem passar pelo loopback do host. |
| `extra_hosts` | `host.docker.internal:host-gateway` | Acesso fallback e compatibilidade com demais satélites. |
| `ipc` | `host` | Estabilidade de memória compartilhada PyTorch/CUDA. |
| `deploy.resources.reservations.devices` | `driver: nvidia`, `count: 1`, `capabilities: [gpu]` | Acesso exclusivo à RTX 5070 gerenciado pelo `ResourceScheduler`. |
| `restart` | `unless-stopped` | Recuperação automática no boot. |

### 3.3 Mapa de Volumes e Bind Mounts (Dados em Bind Local + Modelos em Volume Compartilhado `m8_hf_cache`)

| Origem (`Host` ou `Docker Volume`) | Container | Papel | Backup / Purga |
| --- | --- | --- | --- |
| `./data/state` (`voicebox.db`, `profiles/`, `presets`) | `/app/data` (base) | Perfis clonados, amostras, presets `pedalboard`, SQLite | **Persistente (backup obrigatório; visível no Explorer; nunca purgado pelo GC)** |
| `./data/generations` | `/app/data/generations` | Áudios temporários gerados | **Efêmero (engine) + TTL/LRU (UI standalone)** |
| `./data/captures` | `/app/data/captures` | Gravações/capturas da UI | Retenção configurável + purga manual no Explorer |
| `./data/dub` | `/app/data/dub` | Staging de projetos de dublagem | Purga pós-export (engine) + TTL/LRU (UI) |
| `./data/cache` | `/app/data/cache` | Cache de prompts de voz / intermediários | Descartável |
| **`m8_hf_cache`** *(volume nomeado `external: true`)* | `/models/huggingface` (`HF_HOME` / `HF_HUB_CACHE=/models/huggingface/hub` / `VOICEBOX_MODELS_DIR=/models/huggingface/hub`) | Hub compartilhado de pesos HuggingFace (Qwen3-TTS, OmniVoice, Chatterbox, TADA, Kokoro e futuras IAs Docker) | **Independente do ciclo de vida do `m8-voicebox`** (`down -v` não apaga); gestão via aba **Models** da UI, `m8_voice_models` (`DELETE /v1/voice/models/{name}`) ou Docker CLI/Desktop. |
| `${M8_STUDIO_DATA:-D:/M8StudioData}` | `/data/m8studio:ro` | Leitura direta (zero-copy) de áudios/vídeos de projetos quando permitido | Somente leitura |

> **Regra de infraestrutura compartilhada (`m8_hf_cache`):**
> - Criar uma única vez no host antes do primeiro `up`: `docker volume create m8_hf_cache` (mesmo padrão da rede `m8-internal`).
> - **Permissões multi-container (prevenção de `PermissionError`):** como vários containers podem ler/gravar no `m8_hf_cache`, o container `m8-voicebox` deve usar `umask 0002` e usuário/permissões compatíveis com os demais satélites GPU da stack (`bgremover`, `whisperx`, `rea-video`), evitando bloqueio de escrita quando outra IA containerizada reutilizar o mesmo cache.

### 3.4 Segurança de Rede (`RequestGuardMiddleware` + Blindagem)

1. Configurar no `.env`:
   - `VOICEBOX_ALLOWED_HOSTS=localhost,127.0.0.1,m8-voicebox,host.docker.internal,192.168.18.18`
   - `VOICEBOX_CORS_ORIGINS=http://192.168.18.18:8795,http://localhost:8795,http://127.0.0.1:8795`
2. No `m8_satellite/app.py`:
   - Bloquear (`403`) `POST /shutdown` e `POST /models/migrate` quando `M8_DOCKER_PRODUCTION=true` (impede derrubada remota ou movimentação indevida de diretório em produção).
   - Proteger rotas administrativas `/internal/*` (e opcionalmente todas as rotas não-UI) com header `X-API-Key` (`M8_VOICEBOX_API_KEY`).
   - **Nota sobre escopo de recursos desktop:** rotas `cuda.py`/`rocm.py` (auto-download de binário PyTorch desktop) retornam status informativo sem tentar baixar binários dentro do container imutável.

---

## 4. Arquitetura de GPU Lock, Prevenção de Deadlock e Higiene (`m8_satellite/`)

### 4.1 Coordenação Bidirecional Sem Deadlock (Engine × UI Standalone)

O maior risco operacional de um satélite híbrido (UI + Engine) é o **deadlock** ou o **OOM por concorrência**:
- Se a `media8-engine` adquirir um lease no `ResourceScheduler` e chamar o `m8-voicebox`, e o `m8-voicebox` tentasse adquirir *outro* lease de volta na engine, o sistema travaria em deadlock.
- Se a UI standalone gerar áudio sem avisar a engine, pode colidir com `bgremover` (8 GB) ou `whisperx` (6 GB) e causar CUDA OOM.

**Protocolo definitivo:**

```mermaid
flowchart TD
    REQ["Requisicao chega no m8-voicebox"]
    NEED{"Usa GPU?\n(ex.: OmniVoice, Qwen, Chatterbox, TADA, Dub)"}
    CPU["Executa direto\n(Kokoro, LuxTTS CPU, Pedalboard, CRUD)\n0 MB VRAM · Sem GPU Lock"]
    HDR{"Possui header valido\nX-M8-Scheduler-Lease?"}
    ENG["Fluxo Engine\n(Engine ja detem ResidentGpuLane)\nNao readquire lock -> zero deadlock"]
    UI["Fluxo Standalone UI\nPOST http://media8-engine:8780/v1/gpu-lock/acquire\nowner=m8-voicebox-ui, service=m8-voicebox"]
    WAIT["Aguarda fila do ResourceScheduler\n(respeita bgremover, whisperx, rea, hf-renderer)"]
    RUN["Executa inferencia GPU\nAtualiza last_gpu_activity_at"]
    REL["Standalone: POST /v1/gpu-lock/release\n(se houver waiter na engine -> drain imediato)"]
    IDLE["Idle Reaper\nSe ocioso > M8_IDLE_UNLOAD_SEC (45s)\nou POST /internal/drain -> unload_all_loaded_models()"]

    REQ --> NEED
    NEED -->|"Nao"| CPU
    NEED -->|"Sim"| HDR
    HDR -->|"Sim"| ENG --> RUN --> IDLE
    HDR -->|"Nao"| UI --> WAIT --> RUN --> REL --> IDLE
```

#### Detalhes de Implementação da Coordenação

1. **Engines que NÃO exigem GPU Lock (`CPU_ONLY_ENGINES`):** `kokoro`, `luxtts` (quando configurado em CPU), processamento `pedalboard` (`/effects/*`), montagem/exportação de *Stories* (CPU/FFmpeg) e todos os CRUDs de perfis/presets/histórico.
2. **Engines que EXIGEM GPU Lock (`GPU_ENGINES`):** `omnivoice`, `qwen`, `qwen_custom_voice`, `qwen_voice_design`, `chatterbox`, `chatterbox_turbo`, `tada`, `zonos3`, `whisper` (transcrição/dublagem), `qwen_llm` (personalidades/refinamento), separação vocal/dublagem quando em GPU.
3. **Ponto único de interceptação no Voicebox:**
   - **Gerações em fila:** envolver o despacho em `backend/services/task_queue.py` (ou via decorator em `backend/backends/__init__.py:_counted`) propagando o `ContextVar` do `X-M8-Scheduler-Lease` desde a requisição HTTP até a task em background.
   - **Chamadas síncronas/diretas GPU** (`/profiles/design`, `/transcribe`, `/dub/*`, `/v1/audio/speech`, `/models/load`, `/llm/*`): middleware/guard compartilhado usa o mesmo `GpuLeaseContext`.
4. **Resiliência caso a `media8-engine` esteja offline em manutenção:**
   - Flag `M8_GPU_LOCK_FAIL_OPEN=true` (padrão configurável): se `media8-engine:8780` estiver inacessível (connection refused), a UI standalone registra aviso no log e prossegue localmente; se a engine estiver **ativa e ocupada**, o satélite **sempre aguarda** a fila do `ResourceScheduler` (timeout `1800s`).
5. **Preempção e Drenagem de VRAM (`POST /internal/drain`):**
   - Executa `asyncio.to_thread(backends.unload_all_loaded_models)` (já existente e thread-safe no upstream em `backend/backends/__init__.py`), aguarda chamadas em voo terminarem, limpa cache de prompts de voz, executa `gc.collect()` + `torch.cuda.empty_cache()` + `torch.cuda.ipc_collect()` e devolve telemetria compatível com o `ResidentGpuLane`:
     ```json
     {
       "drained": true,
       "unloaded_models": ["OmniVoiceBackend"],
       "drain_sec": 0.42,
       "vram_free_before_mib": 6810,
       "vram_free_after_mib": 11420,
       "worker_exited": false
     }
     ```
   - **Nota sobre contexto CUDA residual (~350–550 MiB):** como o processo `uvicorn` mantém o contexto CUDA primário enquanto vivo, a Fase 1 valida em benchmark real se `12.227 MiB - ~500 MiB` mantém margem confortável para `bgremover` (`8.000 MiB`), `whisperx` (`6.000 MiB`) e `hf-renderer` WebGL (`3.500 MiB`). Caso em algum cenário falte margem, o plano já prevê evolução opcional (Fase 4B) para *self-recycle* ocioso do processo ou worker subprocesso dedicado.

### 4.2 Contrato do `/health` Enriquecido (Compatível com UI + `probe_satellites`)

O endpoint `GET /health` preserva **100% dos campos originais** de `models.HealthResponse` (não quebra nada no frontend React do Voicebox) e adiciona campos extras opcionais lidos por `probe_satellites` da `media8-engine`:

- `gpu_name`: `"NVIDIA GeForce RTX 5070"` (via `torch.cuda.get_device_name(0)` ou `pynvml`/`nvidia-smi`)
- `vram_free_mb`: memória livre real da GPU em MiB
- `vram_total_mb`: memória total da GPU em MiB
- `worker_active`: `bool` (se há inferência em voo ou modelos carregados em VRAM)
- `loaded_models`: lista dos modelos atualmente residentes em VRAM
- `queue_depth`: tamanho atual da fila interna de gerações + dublagens ativas
- `generations_disk_mb`: uso atual de disco em `/app/data/generations` + `/app/data/dub`
- `m8_satellite_version`: versão da camada satélite (`"0.1.0"`)

### 4.3 Política de Efemeridade e Higiene em 4 Camadas (Espelho do Plano 006)

Para garantir zero acúmulo de lixo em disco:

1. **Chamadas da `media8-engine` (`ephemeral=true` / header `X-M8-Ephemeral: true`):**
   - A engine gera o áudio (ou exporta *Story* / *Dub*), faz streaming para o staging da Portaria, valida integridade + `SHA-256`, publica no projeto HOT e executa **`DELETE` no satélite dentro de `try/finally`** (inclusive em caso de erro/cancelamento!).
2. **Reaper automático no `m8-voicebox` (`idle_reaper.py`, ciclo a cada 5 min):**
   - **Camada 1 — Órfãos efêmeros (Engine):** gerações/jobs marcados `ephemeral` não deletados pelo chamador (ex.: queda de rede) expiram em **`15 min`** (`M8_EPHEMERAL_TTL_MIN=15`).
   - **Camada 2 — Falhos:** gerações/dubs com `status=failed` expiram em **`30 min`** (`M8_FAILED_TTL_MIN=30`).
   - **Camada 3 — Uso Standalone (UI):** gerações da UI preservam grace/histórico por **`72 horas`** (`M8_STANDALONE_TTL_HOURS=72`), exceto itens marcados como **`favoritos`** (`is_favorite=true`) ou referenciados em uma *Story* ativa.
   - **Camada 4 — Cota LRU de Disco:** teto global de **`4096 MB`** (`M8_GENERATIONS_MAX_DISK_MB=4096`) para `generations/` + `dub/` (ordem de remoção: `failed` → `ephemeral` → gerações não-favoritas mais antigas).
3. **Proteção Absoluta (NUNCA removidos pelo GC):** `profiles/`, amostras de voz (`samples/`), avatares, presets de efeito `pedalboard`, `voicebox.db` (exceto linhas dos artefatos purgados) e `/models/huggingface`.
4. **Endpoint manual:** `POST /internal/gc` executa varredura imediata (com suporte a `?dry_run=true`).

---

## 5. Integração Completa na `media8-engine` (`v1.9.0`)

### 5.1 Configuração (`src/media8_engine/config.py` e `.env.example`)

Novas variáveis na `media8-engine`:

```env
VOICEBOX_URL=http://m8-voicebox:17493
VOICEBOX_API_KEY=
VOICEBOX_GPU_IDLE_SEC=15.0
VOICEBOX_TIMEOUT_SEC=1800.0
SCHEDULER_VOICEBOX_VRAM_MB=5500
SCHEDULER_VOICEBOX_RAM_MB=6000
```

### 5.2 Scheduler e `ResidentGpuLane` (`scheduler.py` + `resident_gpu.py`)

- Adicionar `"m8-voicebox"` em:
  - `SERVICE_PROFILES`: `("ai_heavy", cfg.scheduler_voicebox_vram_mb, cfg.scheduler_voicebox_ram_mb)` (padrão `5500 MB VRAM / 6000 MB RAM`).
  - `_EXCLUSIVE_SERVICES` e `_RESIDENT_SERVICES`.
- Instanciar uma `ResidentGpuLane` dedicada para `"m8-voicebox"` (idêntica às janelas do `whisperx` e `media8-qa`):
  - **Cache key:** `(engine, model_size)` — permite processar dezenas de falas/episódios em sequência com o mesmo modelo quente (`OmniVoice` ou `Qwen3-TTS 1.7B`) sem recarregar pesos entre frases!
  - **Preempção automática:** se chegar job de `bgremover`, `whisperx`, `rea-video`, `hf-renderer` ou `media8-qa`, a janela encerra novos despachos, espera a fala atual terminar, chama `POST /internal/drain` no `m8-voicebox`, registra telemetria de `drain` no histórico do scheduler e libera a GPU.
  - **Ociosidade:** sem novas tarefas por `VOICEBOX_GPU_IDLE_SEC` (ex.: `15s`), chama `POST /internal/drain` e libera o lease automaticamente.
  - **Bypass CPU:** chamadas para `kokoro`, `pedalboard` puro e metadados/CRUD executam **fora** da `ResidentGpuLane` (latência zero, sem bloquear GPU).

### 5.3 Novos Módulos na Engine (Sem God Files)

| Arquivo Novo / Editado | Responsabilidade |
| --- | --- |
| `src/media8_engine/voicebox_client.py` *(novo)* | Cliente `httpx.AsyncClient` tipado para o `m8-voicebox` (geração, streaming de áudio, perfis, efeitos, stories, dubbing, modelos, capturas, `/internal/drain`, propagação de `X-M8-Scheduler-Lease` e `X-M8-Ephemeral`, limpeza `try/finally`). |
| `src/media8_engine/voicebox_service.py` *(novo)* | Orquestração de alto nível: ponte com `ResidentGpuLane`, resolução de defaults do `Brand-Kit`, aplicação de glossário fonético, geração em lote (`batch`), publicação atômica via **Portaria de Mídia** (`transfer.finalize_staged_upload` + `media_staging.stage_upload` + recibo + proveniência). |
| `src/media8_engine/voicebox_api.py` *(novo)* | Router FastAPI dedicado montado em `/v1/voice/*` na `api.py`, mantendo `api.py` enxuta. |
| `src/media8_engine/clients.py` *(editar)* | Incluir `"voicebox"` em `probe_satellites` → **7/7 satélites**. |
| `src/media8_engine/scheduler.py` *(editar)* | Registrar perfil e eventos residentes de `"m8-voicebox"`. |
| `src/media8_engine/brand_kits.py` *(editar)* | Suporte retrocompatível ao bloco opcional `voice` nos Brand-Kits (perfil, engine, modelo, idioma, `instruct`, preset de efeito, `chunking/crossfade` e glossário fonético). |
| `src/media8_engine/mcp_gateway.py` *(editar)* | Expor 7 tools MCP coesas (`m8_voice_*`) + incluir `voicebox` na descrição de `m8_health_and_gpu_status`. |
| `tests/test_voicebox_integration.py` *(novo)* | Testes completos com mock HTTP + testes do scheduler/preempção + testes da Portaria + testes de efemeridade e falha. |

### 5.4 Integração com a Portaria de Mídia e Projetos HOT

Quando uma geração, *Story* exportada ou vídeo dublado tem `project_id` informado:

1. A engine baixa o arquivo do `m8-voicebox` em streaming diretamente para `media_staging.stage_upload` (mesmo volume do projeto em `D:\M8StudioData`).
2. Calcula `SHA-256` e tamanho no streaming e passa pelo finalizador compartilhado `transfer.finalize_staged_upload` (mesmo motor usado por Upload, URL e Google Drive do Plano 016).
3. **Política automática por destino (`target`):**
   - `target="inbox"` (ex.: narração principal de um episódio que vai passar por `wave-cut` e `whisperx`): Portaria `role_based` armazena PCM compatível em **FLAC lossless** (máxima precisão analítica, sem recompressão destrutiva).
   - `target="hf_assets"` (ex.: `subdir="voice"` ou `subdir="sfx"` pronto para a timeline do HyperFrames): Portaria aplica **Ogg Opus** (ou `normalize=off` se o chamador pedir WAV/MP3 original) e atualiza `recipe/media_identity.json`.
   - `target="renders"` ou `hf_assets` para **vídeo dublado**: segue regras de vídeo/NVENC da Portaria.
4. **Proveniência registrada:** a resposta (e metadados opcionais em `recipe/voice_generations.json`) registra `profile_id`, `profile_name`, `engine`, `model_size`, `language`, `seed`, `instruct`, `effects_preset`, `text_sha256`, `stored_path`, `stored_sha256` — permitindo reproduzir ou regenerar variações no futuro mesmo com o satélite operando em modo efêmero.
5. **Limpeza garantida (`try/finally`):** assim que a publicação HOT confirma integridade (ou em caso de falha), a engine chama `DELETE` no `m8-voicebox` para remover a geração temporária.
6. **Geração sem `project_id` (uso avulso via API/rede):** se um cliente HTTP chamar `POST /v1/voice/generate` com `return_audio=true` (sem `project_id`), a engine faz streaming direto do áudio na resposta HTTP e remove a geração efêmera no `finally` após o envio.

### 5.5 Catálogo Completo de Rotas REST na `media8-engine` (`/v1/voice/*`)

Todas as rotas exigem autenticação padrão da engine (`X-API-Key` / `Bearer`), suportam `async_job=true` + `batch_id` nas operações pesadas (fila SQLite existente com ticket e cancelamento), e cobrem **100% da interface do Voicebox**:

| Grupo | Método e Caminho | Capacidade Coberta |
| --- | --- | --- |
| **Descoberta & Modelos** | `GET /v1/voice/capabilities` | Engines, idiomas, limitações de `instruct`/tags/tamanhos e readiness. |
| | `GET /v1/voice/models` | Status de todos os modelos (baixado, carregado em VRAM, licença, tamanho). |
| | `POST /v1/voice/models/download` | Baixa modelo específico (async job com progresso). |
| | `POST /v1/voice/models/load` · `POST /v1/voice/models/unload` · `POST /v1/voice/models/drain` | Carrega/descarrega modelo ou drena toda a VRAM (`Admin` ou `API`). |
| | `DELETE /v1/voice/models/{model_name}` | Remove pesos do disco (`X-Admin-Key`). |
| **Perfis & Clonagem** | `GET /v1/voice/profiles` · `GET /v1/voice/profiles/{id}` | Lista e inspeciona perfis, amostras, efeitos padrão e personalidade. |
| | `POST /v1/voice/profiles` · `PUT /v1/voice/profiles/{id}` · `DELETE /v1/voice/profiles/{id}` | CRUD completo de perfis (inclusive personalidade e engine/tamanho padrão). |
| | `POST /v1/voice/profiles/{id}/samples` · `DELETE /v1/voice/profiles/samples/{sample_id}` | Adiciona amostra por upload **ou diretamente de um arquivo de projeto (`project_id` + `relative_path` + `start_sec/end_sec` opcional com recorte FFmpeg!)** com transcrição automática via WhisperX se `reference_text` for omitido. |
| | `POST /v1/voice/profiles/design` · `POST /v1/voice/profiles/design/describe` | **Voice Design** (cria voz a partir de descrição em texto via Qwen VoiceDesign ou OmniVoice). |
| | `GET /v1/voice/profiles/presets/{engine}` | Lista vozes preset curadas (`kokoro` 54 vozes, `qwen_custom_voice` 9 vozes, etc.). |
| | `PUT /v1/voice/profiles/{id}/effects` | Define cadeia de efeitos `pedalboard` padrão do perfil. |
| | `GET /v1/voice/profiles/{id}/export` · `POST /v1/voice/profiles/import` | Exporta/importa pacote `.zip` de perfil (backup/migração). |
| **Geração & Takes** | `POST /v1/voice/generate` | Gera fala/narração com qualquer dos 9 engines, `profile_id`/`profile_name` ou `brand_kit_id`, `language`, `instruct`, `personality`, `seed`, `max_chunk_chars`, `crossfade_ms`, `effects_preset`/`effects_chain`, `project_id` + `target`/`filename` (Portaria) ou streaming direto. |
| | `POST /v1/voice/generate/batch` | Gera lote de blocos/falas/episódios em **uma única janela `ResidentGpuLane`**, retornando recibos por item e suportando cancelamento por lote. |
| | `POST /v1/voice/audio/apply-effects` | Aplica cadeia/preset `pedalboard` a **qualquer áudio já existente em um projeto** (ex.: aplicar efeito telefone/rádio/compressor numa faixa sem regenerar TTS!). |
| **Efeitos `pedalboard`** | `GET /v1/voice/effects/available` | Catálogo dos 8 efeitos (Pitch Shift, Reverb, Delay, Chorus, Compressor, Gain, High-Pass, Low-Pass) e faixas de parâmetros. |
| | `GET / POST / PUT / DELETE /v1/voice/effects/presets[/{id}]` | CRUD completo de presets reutilizáveis (além dos 4 built-in). |
| **Stories (Multi-Track)** | `GET / POST / PUT / DELETE /v1/voice/stories[/{id}]` | CRUD de timelines multi-voz (podcasts, diálogos, audiobooks, narrações multi-personagem). |
| | `POST /v1/voice/stories/{id}/items` · `PUT / DELETE .../items/{item_id}` · `move` · `trim` · `split` · `volume` · `reorder` · `duplicate` · `version` | Controle completo da timeline multi-track (espelho 1:1 da UI). |
| | `POST /v1/voice/stories/{id}/export` | Exporta mixagem final (`wav`, `mp3`, `m4b` com capítulos) e publica no projeto via Portaria (ou streaming), com limpeza opcional da story temporária. |
| **Dublagem de Vídeo** | `GET /v1/voice/dub/capabilities` · `GET / POST / DELETE /v1/voice/dub/models[/{name}]` | Capacidades e modelos auxiliares de dublagem (UVR-MDX-NET, separação, etc.). |
| | `POST /v1/voice/dub/projects` · `GET / PATCH / DELETE /v1/voice/dub/projects[/{id}]` | Cria projeto de dublagem a partir de **vídeo de um projeto Media8** (zero re-upload) ou arquivo enviado. |
| | `GET / PATCH /v1/voice/dub/projects/{id}/lines` · `POST .../subtitles` · `.../translate` · `.../shorten` · `.../generate` · `.../paste` | Fluxo editorial completo: revisar legendas/falas, traduzir, encurtar para caber no lip-sync/tempo, gerar falas dubladas. |
| | `GET / PATCH /v1/voice/dub/projects/{id}/speakers[/{sid}]` · `POST .../save-voice` | Gerenciar locutores detectados e promover a voz de um locutor para perfil reutilizável. |
| | `POST /v1/voice/dub/projects/{id}/export` | Exporta vídeo dublado final e entrega no projeto Media8 via Portaria (com purga efêmera do projeto de dublagem quando `ephemeral=true`). |
| | `GET /v1/voice/dub/jobs/{job_id}` · `POST .../cancel` · `.../resume` | Controle de jobs longos de dublagem. |
| **Capturas & Personalidade** | `GET / DELETE /v1/voice/captures[/{id}]` · `POST .../refine` · `.../promote-sample` | Gerenciar capturas gravadas pela UI, refinar texto ou promover uma captura para amostra de perfil de voz. |
| | `POST /v1/voice/personality/compose` · `POST /v1/voice/personality/rewrite` | Usar a LLM de personalidade (local ou OpenAI-compatível configurada no Voicebox) para reescrever/compor falas no estilo do personagem. |

### 5.6 Catálogo MCP na `media8-engine` (7 Tools Coesas — 42 → 49 Tools)

Para oferecer **100% da interface** aos agentes sem degradar a precisão de seleção de ferramentas:

| Tool MCP | Ações (`action`) / Papel |
| --- | --- |
| **`m8_voice_profiles`** | `list`, `get`, `create`, `update`, `delete`, `add_sample` (aceita arquivo de projeto + recorte temporal + transcrição automática!), `delete_sample`, `design` (*Voice Design*), `describe_design`, `list_presets`, `set_effects`, `import`, `export`. |
| **`m8_voice_generate`** | Geração única ou em lote (`items`), escolhendo `profile` ou `brand_kit_id`, qualquer dos 9 engines (`omnivoice`, `qwen`, `qwen_custom_voice`, `qwen_voice_design`, `chatterbox`, `chatterbox_turbo`, `tada`, `kokoro`, `luxtts`), `language`, `instruct`, `personality`, `seed`, `max_chunk_chars`, `crossfade_ms`, `effects_preset`/`effects_chain`, e publicação direta em projeto HOT (`project_id`, `target`, `filename`) com limpeza efêmera automática. |
| **`m8_voice_effects`** | `list_available`, `list_presets`, `create_preset`, `update_preset`, `delete_preset`, `apply_to_project_audio` (aplica `pedalboard` em qualquer áudio do projeto e publica variante na Portaria). |
| **`m8_voice_stories`** | `list`, `get`, `create`, `update`, `delete`, `add_item` (pode gerar fala + inserir na timeline num passo ou usar geração existente), `move`, `trim`, `split`, `volume`, `reorder`, `duplicate`, `export` (WAV/MP3/M4B direto para projeto HOT). |
| **`m8_voice_dub`** | `capabilities`, `create_project` (a partir de vídeo do projeto Media8), `list_projects`, `status`, `get_lines`, `patch_lines`, `import_subtitles`, `translate`, `shorten`, `generate`, `list_speakers`, `patch_speaker`, `save_speaker_voice`, `export` (entrega vídeo dublado no projeto HOT), `cancel`, `resume`, `delete_project`. |
| **`m8_voice_models`** | `capabilities`, `status`, `download`, `load`, `unload`, `drain`, `delete`. |
| **`m8_voice_captures`** | `list`, `get`, `refine`, `promote_to_sample`, `delete`, `personality_compose`, `personality_rewrite`. |

### 5.7 Integração com `Brand-Kit` (`brand_kits.py`)

Extensão opcional e retrocompatível no JSON de cada Brand-Kit (ex.: `ether2050`):

```json
{
  "voice": {
    "profile_id": "uuid-do-perfil-no-voicebox",
    "profile_name": "Narrador Ether2050",
    "default_engine": "omnivoice",
    "fallback_engine": "qwen",
    "default_model_size": "1.7B",
    "language": "pt",
    "instruct": null,
    "effects_preset_id": "uuid-preset-narration-podcast",
    "max_chunk_chars": 280,
    "crossfade_ms": 40,
    "phonetic_glossary": {
      "Ether": "Éter",
      "Auryn": "Áurin",
      "level": "lével",
      "drop": "dróp",
      "slimes": "eslaimes"
    }
  }
}
```

Quando `m8_voice_generate` recebe `brand_kit_id` (ou infere do projeto), aplica automaticamente o perfil, engine, preset de compressor/HPF e substituições fonéticas — garantindo consistência absoluta entre episódios!

---

## 6. Cliente Remoto (`media8-engine-client`) e Skill (`editar-video-m8`)

1. **`media8-engine-client` (`v1.6.0`, `min_server_version = "1.9.0"`):**
   - `m8.py check` passa a reportar `satellites.voicebox` (`7/7`).
   - Novo grupo `m8.py voice`:
     - `m8.py voice models [status|download|load|unload|drain]`
     - `m8.py voice profiles [list|create|clone|design|delete|presets]`
     - `m8.py voice generate --project <slug> --text "..." [--profile ... | --brand-kit ...] [--engine omnivoice] [--preset ...]`
     - `m8.py voice effects [available|presets|apply]`
     - `m8.py voice stories [...]`
     - `m8.py voice dub [...]`
2. **Skill `editar-video-m8`:**
   - Adicionar protocolo de voz: checar `Brand-Kit.voice` antes de narrar, aplicar glossário fonético, usar `m8_voice_generate` apontando para `inbox` (FLAC lossless via Portaria) quando o áudio for a fala-mãe do vídeo (seguido de `wave-cut` + `whisperx` para word-timing exato), ou `hf_assets` quando for inserção/SFX/narração secundária.

---

## 7. Cronograma de Execução por Fases (De Cabo a Rabo)

### Fase 0 — Repositório, Remotes e Alinhamento de Ambiente (`m8-voicebox`)
- [x] Sincronizar os 5 ajustes obrigatórios e conferência real de disco (`C:` 402,59 GB / `D:` 346,30 GB / `G:` 26,10 GB livres) no Plano 019.
- [x] Clonar `https://github.com/jamiepine/voicebox.git` limpo em `G:\DEV\Media8\m8-voicebox` (preservando histórico e deixando `G:\DEV\AI\voicebox` intocado).
- [x] Configurar remotes: `upstream` → `https://github.com/jamiepine/voicebox.git` e `origin` → `git@github.com:Havenox/m8-voicebox.git`.
- [x] Criar branch `upstream-main` no commit base e publicar `upstream-main` + `main` no `origin` privado.
- [x] Escrever `AGENTS.md` próprio em `G:\DEV\Media8\m8-voicebox` (regras de dev/deploy/upstream sync).

### Fase 1 — Satélite Standalone + GPU-Safe (`m8-voicebox` 0.1.0 em `:8795`)
- [x] Implementar camada `m8_satellite/` (`app.py`, `config.py`, `gpu_coordinator.py`, `disk_guard.py`, `idle_reaper.py`, `health_ext.py`) sem alterar arquivos centrais do upstream (ou diff mínimo documentado), incluindo guarda `X-M8-Scheduler-Lease` + `X-API-Key`, zero tetos arbitrários (`HTTP 507`), zero-copy `/data/m8studio:ro` e política em 4 camadas.
- [x] Criar `Dockerfile.cuda` (CUDA 12.8 / `sm_120`), `docker-compose.yml` (porta `:8795`, `m8-internal`, binds em `./data/*`), `.env.example` e suíte `m8_satellite/tests/`.
- [x] Commit + push em `G:\DEV\Media8\m8-voicebox`.
- [x] Re-checar espaço em `C:\` e `D:\` e criar volume nomeado externo compartilhado no host (`docker volume create m8_hf_cache`), espelhando a convenção da rede `m8-internal`.
- [x] Clonar `git@github.com:Havenox/m8-voicebox.git` em `C:\Users\Havenox\aplicacoes\m8-voicebox`, configurar `.env` local e executar `docker compose up -d --build`.
- [x] **Portão de Validação da Fase 1 (Provas Reais na RTX 5070):**
  1. `docker exec m8-voicebox pytest -v m8_satellite/tests` 100% verde (`7/7` passed).
  2. Smoke-test de importação de todos os engines instalados no venv CUDA 12.8 + execução de kernel CUDA na RTX 5070 `sm_120` (`torch 2.11.0+cu128`).
  3. `GET http://localhost:8795/health` e `http://192.168.18.18:8795/health` retornam `status=healthy`, `gpu_available=true`, `gpu_name="NVIDIA GeForce RTX 5070"`, `vram_free_mb`.
  4. UI Web acessível no navegador em `http://192.168.18.18:8795` sem erros `403` de `RequestGuardMiddleware`/CORS.
  5. Teste real de geração com **OmniVoice** (`4.92s`, pico `4801 MiB`) e **Qwen3-TTS 1.7B** (`3.60s`, pico `7027 MiB`) em `pt-BR` + aplicação de efeito `pedalboard` (High-Pass + Compressor).
  6. Medição real de VRAM com `nvidia-smi` antes da carga (`2831 MiB`), durante inferência, após `POST /internal/drain` (`0.77s`, `2855 MiB`, `active_gpu_calls == 0`) e após `M8_IDLE_UNLOAD_SEC` (`45s`, `2851 MiB`) — overhead residual medido de **`~20–50 MiB`**.
  7. Teste de `POST /shutdown` bloqueado (`403`) e `POST /internal/gc` funcionando (`generations_disk_mb: 0.0`).

### Fase 2 — Integração Core na `media8-engine`
- [x] Atualizar `config.py`, `.env.example`, `clients.py` (`probe_satellites` 7/7), `scheduler.py` e `resident_gpu.py` (`ResidentGpuLane` para `m8-voicebox` liberando somente após confirmação de término/drain).
- [x] Criar `voicebox_client.py`, `voicebox_service.py` e `voicebox_api.py` cobrindo:
  - Modelos/Capacidades, Perfis/Clonagem (upload + zero-copy `/data/m8studio:ro`)/Voice Design, Geração única + lote (`batch`) com `request_id` idempotente (Plano 017), entrega na Portaria (`inbox` FLAC / `hf_assets` Opus) e deleção efêmera `try/finally`, Efeitos `pedalboard` + presets.
- [x] Expor as 4 tools MCP core (`m8_voice_models`, `m8_voice_profiles`, `m8_voice_generate`, `m8_voice_effects`).
- [x] Escrever e passar testes automatizados em `tests/test_voicebox_integration.py` (incluindo preempção do scheduler, limpeza em falha, `request_id` idempotente e deduplicação SHA-256 na Portaria) + suíte completa `pytest -v` (`220 passed`).

### Fase 3 — Paridade Total da Interface + `Brand-Kit.voice` (`media8-engine 1.9.0`)
- [x] Completar rotas e serviços na `media8-engine` para **Stories** (multi-track + export WAV/MP3/M4B na Portaria), **Dubbing** (projeto a partir de vídeo HOT zero-copy, revisão de falas/tradução/encurtamento, locutores, `save-voice`, exportação na Portaria), **Capturas** e **Personalidades** (`compose`/`rewrite`).
- [x] Adicionar as 3 tools MCP restantes (`m8_voice_stories`, `m8_voice_dub`, `m8_voice_captures`) totalizando **49 tools MCP**.
- [x] Implementar bloco `voice` + glossário fonético no `brand_kits.py` e resolução automática em `voicebox_service.py`.
- [x] Promover `ENGINE_VERSION = "1.9.0"` (preservando `MIN_CLIENT_VERSION = "1.0.0"`), expandir `tests/test_voicebox_integration.py`, rodar suíte completa `pytest -v` 100% verde (`221 passed`) e fazer commit + push em `G:\DEV\Media8\media8-engine`.

### Fase 4 — Cutover Controlado da Engine `1.9.0` + Concorrência (Standalone × Engine)
- [x] Confirmar ociosidade da produção (`GET /v1/scheduler`, `GET /v1/jobs`), criar backup em `C:\Users\Havenox\backups\media8\plano-019-20261214-042024` (bundles Git + snapshot consistente SQLite + `.env`) e tag `m8-media8-engine:rollback-pre-plano019`.
- [x] Atualizar `C:\Users\Havenox\aplicacoes\media8-engine\.env` + `git pull --ff-only`, recriar apenas `media8-engine` (`docker compose up -d --no-deps --force-recreate media8-engine`), preservar `hf-renderer` e demais containers, rodar `pytest -v` isolado no container (`221 passed in 55.67s`) e validar ao vivo `1.9.0`, `7/7` satélites e `49` tools MCP.
- [x] Validar em produção o ciclo cruzado completo (Standalone UI × Engine):
  1. Engine rodando `whisperx` (`gpu-lock`) → chamada standalone direta na UI (`:8795`) sem `X-M8-Scheduler-Lease` aguardou na fila do `ResourceScheduler` (`waiting=1`) sem OOM e concluiu ao liberar.
  2. Engine acionou `POST /v1/voice/generate/batch` com `X-M8-Scheduler-Lease` + `X-API-Key` → entrega Portaria (`b1.ogg`, `b2.ogg`), preempção por `bgremover` disparou `POST /internal/drain` com `active_gpu_calls == 0`, zero OOM.
  3. Rejeição `HTTP 401` confirmada ao enviar `X-M8-Scheduler-Lease` sem `X-API-Key` válida.
  4. Zero lixo residual em `C:\Users\Havenox\aplicacoes\m8-voicebox\data\generations` após gerações efêmeras da engine.
- [x] **Decisão baseada em medição (Fase 4B — ATIVADA):** na medição pré-reciclagem após uso contínuo da RTX 5070, o contexto CUDA primário retido pelo processo `uvicorn` manteve `~780 MiB` via CUDA / `~1.021 MiB` via `nvidia-smi` (`2398 -> 3419 MiB`) mesmo com `loaded_models == []`. Foi implementada a **Fase 4B** (`m8_satellite/supervisor.py`, commit `d803aef1` em `m8-voicebox`), reciclando o worker filho CUDA apenas quando `cuda_context_active == true` no drain e lendo `nvidia-smi` sem inicializar CUDA. Na revalidação real pós-Fase 4B: `2633 MiB` baseline → `4584 MiB` warm → **`2603 MiB` pós-drain** (`9341 MiB` livres, `0 MiB` CUDA residual, `drain_sec=7.39s`, `7/7` satélites e LAN UI `200 OK`).

### Fase 5 — Cliente `media8-engine-client 1.6.0` e Skill `editar-video-m8`
- [x] Iniciar somente após `media8-engine 1.9.0` validada em produção; atualizar `version.json` (`1.6.0`, `min_server_version="1.9.0"`).
- [x] Implementar comandos `m8.py voice ...` via módulo `voice_cli.py` (Plano 017: `request_id` idempotente, async/polling transparente + `Ctrl+C` seguro) e suporte a `7/7` satélites em `m8.py check`.
- [x] Atualizar a skill `editar-video-m8` em `G:\DEV\Media8\media8-engine-client`, rodar `unittest` (`43 passed in 29.35s`) + `m8.py check` ao vivo contra `:8780`, confirmar `G:\media8-engine-client` intocado e fazer commit + push em `G:\DEV\Media8\media8-engine-client`.

### Fase 6 — Fechamento, Purga e Documentação Canônica
- [x] Purgar artefatos/projetos temporários de teste e confirmar zero resíduos (`generations_disk_mb: 0.0`, `profiles: 0`, `176` projetos HOT intactos, `G:\DEV\AI\voicebox` intocado).
- [x] Atualizar documentação canônica na engine: `docs/architecture.md`, `docs/api-and-mcp.md`, `docs/README.md`, `docs/implementations/README.md`, estudo de caso `docs/implementations/plano-019-satelite-m8-voicebox.md` e sincronizar docs de produção.
- [x] Atualizar documentação operacional no `Havenox-PC`: `servicos/m8-voicebox.md`, `servicos/media8-engine.md`, `README.md`, `docs/00-save-state.md` e `docs/logs/action-log.md`.
- [x] Auditar links locais com Python (`0` links quebrados) e validar 100% dos critérios de aceite da Seção 8.

---

## 8. Critérios de Aceite (Definition of Done) e Rollback

### Critérios de Aceite
1. `GET http://localhost:8780/v1/satellites` e `m8.py check` reportam **`7/7` satélites saudáveis**.
2. UI Web do `m8-voicebox` opera 100% standalone em `http://192.168.18.18:8795` (LAN) e todos os perfis/presets criados nela ficam imediatamente disponíveis na engine e via MCP.
3. Geração via engine + entrega na Portaria (FLAC em `inbox` / Opus em `hf_assets` + `media_identity.json`) com **0 arquivos residuais** em `data/generations/` do `m8-voicebox` após o término.
4. Teste de estresse concorrente (`bgremover`/`whisperx` + `m8-voicebox` via UI e via engine) concluído com **zero CUDA OOM**, **zero deadlock** e **drenagem de VRAM confirmada**.
5. Volume compartilhado `m8_hf_cache` (`external: true`) operacional com permissões compatíveis multi-container, dados/perfis em bind local de `C:\Users\Havenox\aplicacoes\m8-voicebox\data\`, e `G:\DEV\AI\voicebox` preservado sem alterações.
6. Suíte de testes automatizados 100% verde tanto no `m8-voicebox` quanto na `media8-engine` e no `media8-engine-client`.

### Plano de Rollback
- **`m8-voicebox`:** `docker compose down` em `C:\Users\Havenox\aplicacoes\m8-voicebox` remove o satélite imediatamente sem afetar nenhum dos 6 satélites existentes (dados e modelos permanecem intactos nas pastas locais).
- **`media8-engine`:** restaurar checkout da revisão `6200766` (`1.8.1`), restaurar imagem `m8-media8-engine:rollback-pre-plano019` e snapshot do SQLite se necessário, voltando integralmente para `6/6` satélites e `42` tools MCP.
