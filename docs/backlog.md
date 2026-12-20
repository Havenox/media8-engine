# Backlog — Media8 Engine

Registro oficial de iniciativas planejadas, evoluções arquiteturais e pendências técnicas da `media8-engine` que ainda não entraram em execução.

- **Versão atual da engine em produção:** `1.14.0` ([`__init__.py`](../src/media8_engine/__init__.py))
- **Última atualização:** `2026-12-19`

---

## Convenções

| Campo | Valores | Significado |
| :--- | :--- | :--- |
| **Status** | `Backlog` | Especificado e aguardando priorização para iniciar |
| | `Planejado` | Aprovado ou em coordenação multi-repositório para próxima janela |
| | `Em progresso` | Em desenvolvimento ativo em `G:\DEV\Media8\media8-engine` |
| | `Bloqueado` | Aguardando dependência externa, decisão editorial ou pré-requisito |
| | `Concluído` | Implantado, validado e encerrado com estudo de caso em [`implementations/`](implementations/README.md) |
| **Prioridade** | `P0` | Crítico / corretivo imediato |
| | `P1` | Alto impacto / próxima onda recomendada |
| | `P2` | Médio impacto / evolutivo |
| | `P3` | Oportunidade / decisão opcional |

### Contrato Obrigatório de Reversibilidade em Produção
1. **Zero quebra de `Resolved(Closed)`:** [`editorial_schema.py`](../src/media8_engine/editorial_schema.py#L236-L256) usa `extra="forbid"` em `recipe/resolved-config.json`. Novos locks de biblioteca/overlay devem usar o sidecar aditivo `recipe/library-lock.json` para que um rollback para `1.11.2` não quebre projetos existentes.
2. **Armazenamento aditivo + Kill-switches:** toda nova fase dos Planos `025` e `024` mantém legados intactos, introduz feature flag própria no `.env` (~5 s) e exige snapshot pré-deploy (tag Docker `rollback-pre-planoXXX` + backup SHA-256 de `.env` e `engine_jobs.db`, rollback completo em ~25 s).
3. **Promoção e encerramento:** seguir [`AGENTS.md`](../AGENTS.md) (SemVer, deploy `--ff-only`, estudo de caso em `docs/implementations/` e registro de host em `G:\DEV\Havenox-PC\`).

---

## Iniciativas Planejadas (Backlog Ativo)

### Onda 1 — Fundação Multi-Cliente e Perfis Combináveis (`Plano 025`)

| ID | Prioridade | Status | SemVer | Iniciativa | Pré-requisitos | Plano Canônico |
| :--- | :---: | :--- | :---: | :--- | :--- | :--- |
| **025** | `P1` | Concluído (`1.12.0`) | `MINOR` | **Biblioteca Central de Assets, Overlay Profiles e Voice Envelope** *(Plano Mestre / ADRs)* · [Estudo de Caso](implementations/plano-025-biblioteca-central-assets-overlay-profiles.md) | Nenhum | [Plano 025](plans/025-biblioteca-central-assets-overlay-profiles-e-voice-envelope.md) |
| **025.A** | `P1` | Concluído (`1.12.0`) | `MINOR` | **Fase 1 — `Asset Library` Central:** dados puros versionados (`library/assets/`), promoção `from_project`, materialização SHA-256 e `library-lock.json` | Nenhum | [Plano 025.A](plans/025.A-asset-library-central-versionada-e-promocao.md) |
| **025.B** | `P1` | Concluído (`1.12.0`) | `MINOR` | **Fase 2 — `Overlay Profiles` Combináveis:** camada aditiva `overlay_profiles: [0..N]`, precedência não-destrutiva e descoberta por `aliases` (`popcine_ciclope`) | `025.A` | [Plano 025.B](plans/025.B-overlay-profiles-combinaveis-e-aliases.md) |
| **025.C** | `P1` | Concluído (`1.12.0`) | `MINOR` | **Fase 3 — `Voice Envelope` + `character-presenter-25d@1.0.0` + Piloto Real:** extração `voice-envelope.json`, runtime 2.5D offline e publicação `ciclope-professor@1.0.0` | `025.A` + `025.B` | [Plano 025.C](plans/025.C-voice-envelope-e-character-presenter-25d.md) |

### Onda 2 — Pipeline de Modelos 3D `.glb` e `sculta` (`Plano 024`)

| ID | Prioridade | Status | SemVer | Iniciativa | Pré-requisitos | Plano Canônico |
| :--- | :---: | :--- | :---: | :--- | :--- | :--- |
| **024** | `P1` | Backlog | `MINOR` | **Pipeline de Modelos 3D (`.glb`), Portaria 3D e Gerador Procedural `sculta`** *(Plano Mestre / ADRs)* | WebGL RTX + NVENC ([Plano 008](benchmarks/plano-008/README.md), [Plano 023](plans/023-blindagem-nvenc-fallback-libx264.md)) + `Plano 025` | [Plano 024](plans/024-pipeline-modelos-3d-glb-e-sculta.md) |
| **024.A** | `P1` | Backlog | `MINOR` | **Fase 1 — Suporte Nativo a `.glb`:** loaders Three.js r186 offline no `skill_registry`, `threejs-gltf-stage@1.0.0`, `model-3d@1.0.0` (com `Asset Library` e `voice-envelope`) | `025.A` *(e `025.C` p/ lip-sync 3D)* | [Plano 024.A](plans/024.A-suporte-nativo-glb-skill-registry-e-motion-module.md) |
| **024.B** | `P1` | Backlog | `MINOR` | **Fase 2 — Portaria de Mídia 3D e Catálogo:** `model3d_probe.py`, `kind="model3d"`, MIME `model/gltf-binary`, contact sheet 3D e compressão 4K → 2K WebP + Meshopt/Draco (projetos + `Asset Library`) | `024.A` + `025.A` | [Plano 024.B](plans/024.B-portaria-midia-3d-catalogo-e-otimizacao-glb.md) |
| **024.C** | `P2` | Backlog | `MINOR` | **Fase 3 — Integração `sculta`:** binário estático Rust (`~1,3–1,7 MB`, zero GPU) para *hard-surface* procedural (`text3d`, badges, mockups) com promoção p/ `Asset Library` | `024.A` *(e recomendável `024.B` / `025.A`)* | [Plano 024.C](plans/024.C-integracao-sculta-gerador-procedural-3d.md) |

### Outras Iniciativas Multi-Repositório

| ID | Prioridade | Status | SemVer | Iniciativa | Pré-requisitos | Plano Canônico |
| :--- | :---: | :--- | :---: | :--- | :--- | :--- |
| **022.B–D** | `P1` / `P2` | Planejado | `MINOR` | **Integração do satélite `m8-stems` (`1.12.0`):** 8º satélite, `ResidentGpuLane`, rotas `/v1/stems/*`, +2 tools MCP (`51` no total) e backend opcional Meta SAM-Audio Lite | `022.A` (`m8-stems` standalone em `:8796`) | [Plano 022](plans/022-satelite-m8-stems.md) |
| **VB-001** | `P1` | Concluído (`1.13.0` / `m8-voicebox 0.3.0`) · [Estudo de Caso](implementations/plano-026-m8-voicebox-historia-estruturada.md) | `MINOR` | **História Estruturada no `m8-voicebox` (`/scripts`):** menu lateral próprio sem alterar `/stories`, chunking PT-BR de roteiros `25k+` chars (gate `min_chars`, 2–3 frases, zero corte no meio, LLM opcional), troca de voz por avatar/em lote, fila server-side, Auto-Ripple e API/MCP (`m8_voice_scripts`) | `m8-voicebox 0.2.0` (Plano 020) | [Plano 026](plans/026-m8-voicebox-historia-estruturada-e-chunking-roteiro.md) · [`m8-voicebox` Backlog (`VB-001`)](../../m8-voicebox/docs/BACKLOG.md#vb-001--roteiro-em-lote-nas-histórias-script-to-story-chunker--pré-render-seleção-de-vozes-e-fila-sequencial) |

---

## Melhorias Técnicas e Pendências Conhecidas

| Origem | Prioridade | Status | Item | Contexto e Critério de Desbloqueio |
| :--- | :---: | :--- | :--- | :--- |
| [Incidente 2026-12-17](incidents/2026-12-17-cancelamento-fantasma-render-hf.md) | `P0` | Backlog | **Fix cancelamento real SSE (`clients.py`) + árvore Windows (`hf-renderer`) + bloqueio de fallback silencioso** | [`clients.py#L625-L631`](../src/media8_engine/clients.py#L625-L631) faz `await asyncio.shield(task)` em `except asyncio.CancelledError` sem chamar `task.cancel()`, mantendo `/render/stream`, workers e `gpu_lock` presos até `1800 s`; revisar também [`qa_gate.py#L106-L110`](../src/media8_engine/qa_gate.py#L106-L110), propagar o erro real do `HTTP 422` em `capture_checkpoints_via_hf`, bloquear fallback silencioso para `full_draft` em vídeos longos (`> 300 s`) e validar kill da árvore Windows (`entrypoint.mjs`). |
| [Incidente 2026-12-17](incidents/2026-12-17-cancelamento-fantasma-render-hf.md) | `P1` | Backlog | **Suporte estrutural a vídeos longos (20–60 min): modo *audio-only*, extração escalável e QA `portao.py` em blocos/dedup** | Remover `<video id="cam">` artificial em composições 100% gráficas ([`scene_builder.py#L654-L662`](../src/media8_engine/scene_builder.py#L654-L662)); otimizar extração e cache entre chunk-workers; deduplicar frames estáticos no `RapidOCR` + unificar passadas FFmpeg no `portao.py` com timeout dinâmico/heartbeat; adicionar telemetria de subfases (`video_extract`) e preflight para vídeos de até 60 min (`2.002 s` no `ai-x-3d` como critério de aceite). |
| [Plano 023 §3.1](plans/023-blindagem-nvenc-fallback-libx264.md) | `P3` | Backlog | **Alinhamento `quality="delivery"` vs `ENCODER_PRESETS`** | `clients.py` envia `quality="delivery"`, que cai no default `-cq 23` em vez de `standard` (`-cq 18`) em `@hyperframes/engine`. Alterar exige decisão editorial explícita sobre bitrate e tamanho final dos MP4s. |
| [Benchmarks do Plano 008](benchmarks/plano-008/README.md) | `P2` | Backlog | **Calibração fina de VRAM/RAM `webgl-heavy` no renderer Windows** | Ensaio completo mediu delta de `2.764 MiB` VRAM e `5.724,7 MiB` RSS na árvore nativa Windows. Calibrar reserva inicial (`3.500 MB` VRAM / `6.144 MiB` RAM) e validar métrica de admissão contra memória do host Windows em conjunto com o `Plano 024.A`/`024.B`. |

---

## Otimizações de Memória, GPU/WDDM e Polling Ocioso (Auditoria 2026-12-19)

Inventário consolidado a partir de medição ao vivo do host Windows / WSL2 / Docker e auditoria estática dos 54 módulos em `src/media8_engine/` e `vendor_helpers/` (10h–17h de uptime ocioso, `engine_version=1.13.1`).

### Evidências Medidas (2026-12-19)

- **`dwm.exe` (PID `1336`):** `3.450,5 MB` de VRAM dedicada (explica o engasgo de aceleração de hardware no Chrome, WhatsApp Web e apps JS).
- **`media8-dashboard` (`:8788`) / `media8-observer`:** `active_viewers=2` (aba local do Chrome + LAN `192.168.18.7`) em `tick_ms=100` (`601.339` snapshots em ~17h; ~90 chamadas NVML/s via ponte WSL2 `/dev/dxg` → `nvlddmkm`; 10 redraws/s de `<canvas>` + DOM no Chrome).
- **Spawns de `nvidia-smi` em 5 containers GPU ociosos:** `media8-engine` (`13` processos/10s, PID `33.969` em 10h), `m8-voicebox` (`13`/10s, PID `33.115`), `bgremover` (`7`/10s), `whisperx` (`7`/10s), `rea-video` (`7`/10s). Latência de `GET /health` da engine atingindo picos de `1.178–1.577 ms`.
- **`vmmemWSL` / Commit Windows:** `15.586,8 MB` comprometidos pelo WSL2 (com apenas `1,7 GB` de `AnonPages` e `10,55 GB` de `Cached` Linux retidos porque `load average` fica em `0.86 / 1.01 / 0.91`, impedindo `autoMemoryReclaim=gradual`), elevando commit do Windows a `36,66 GB / 48,83 GB (75%)` e `Memory Compression` a `7,19 GB`.
- **`media8-engine` (RSS interno):** `VmRSS = 238,9 MB` (`RssAnon = 196,6 MB`, `[heap] = 107,9 MB`, `VmHWM == VmRSS`, 17 threads, 16–20 FDs) vs. baseline limpo de `126,0 MB` (`+113 MB` retidos). Benchmarks isolados no container comprovaram retenção permanente pós-`gc.collect()`:
  - `500× sqlite3.connect()` sem `.close()`: **`+14,2 MB`**
  - `10× boto3.client("s3")` sem `.close()`: **`+13,2 MB`**
  - `200× httpx.AsyncClient()` em `probe_satellites`: **`+6,2 MB`**

### Decisões Arquiteturais Fechadas (Pré-Plano da Onda 1)

1. **`OPT-01` original removido — `100 ms` preservado + calibração sob demanda (`OPT-02`):** não impor piso maior que `100 ms` nem pausar na marra por `document.hidden`. O seletor é ampliado para **`100ms, 300ms, 500ms, 1s, 3s, 5s, 10s, 30s, 1min`**; com `0` viewers o observer fica em eco (`5–10 s`) e atende `/internal/gpu` sob demanda (a engine não precisa de tick contínuo); métricas secundárias (`NVENC/NVDEC`, `Clock SM`, `Watts`, `Temp`) têm teto de **`1 s` ativo / `5 s` ocioso**; `name`/`power_limit_w` são lidos 1× no boot; e o `web/app.js` só redesenha os 4 `<canvas>` quando entra ponto novo no histórico (1×/s).
2. **Observador Global de Hardware/GPU (`OPT-02` + `OPT-06`):** centralizar toda leitura/telemetria de GPU e hardware num único processo (`media8-observer`, via `pynvml`: `0 MB` VRAM, `~1–2 MB` RAM, zero subprocessos) servindo um snapshot em memória na rede interna Docker `m8-internal` para dashboard, engine, MCP e futuros serviços. Unifica apenas o **monitoramento/leitura**; workers **PyTorch/CUDA** continuam isolados por container para garantir drain e liberação total dos 12 GB de VRAM entre tarefas. O `gpu_lock` / scheduler continua 100% na engine.
3. **Padrão explícito `abre → opera → fecha` (`OPT-04` e `OPT-05`):** fechar imediatamente conexões SQLite (`finally: conn.close()`) no `EngineJobQueue` e clientes S3 (`try ... finally: client.close()` com `boto3.session.Session()` thread-safe) no `storage_manager`, reutilizando um único cliente dentro da mesma operação.
4. **`GET /v1/projects` focado no SSD local (`OPT-05`):** mudar o padrão de `tier="all"` para `tier="hot"` (S3 só é consultado quando pedido explicitamente via `?tier=warm|cold|all`; revisar cliente/MCP e testes como [`test_plano017_listing.py`](../tests/test_plano017_listing.py)).

### Onda 1 Consolidada — Alívio Crítico Imediato (Concluída em `1.14.0`)

> **Plano canônico:** [`Plano 030 — Observador Global de GPU (Zero nvidia-smi) e Higiene de Conexões HTTP/SQLite/S3`](plans/030-onda1-observador-gpu-global-e-higiene-conexoes.md) · **Estudo de Caso:** [`plano-030-onda1-observador-gpu-global-e-higiene-conexoes.md`](implementations/plano-030-onda1-observador-gpu-global-e-higiene-conexoes.md) *(concluído em `2026-12-19`).*

| Ordem / ID | Prioridade | Status | Escopo | Esforço / Risco | Otimização (em português direto) | O que acontece hoje → O que muda (e referências técnicas) |
| :--- | :---: | :--- | :--- | :---: | :--- | :--- |
| **OPT-02** | `P0` | Concluído (`1.14.0`) | `media8-engine` + `media8-observer` | P–M / Baixo | **Observador global de GPU (zero `nvidia-smi`), ticks `100ms`–`1min`, 3 camadas NVML e redraw inteligente** | **Concluído:** engine lê GPU do snapshot em memória do `media8-observer` em `m8-internal` (`:8791/internal/gpu`, timeout `300 ms`, cache `1,5 s`, `/health` em `5,5–9,7 ms`); observer amplia seletor para `100ms, 300ms, 500ms, 1s, 3s, 5s, 10s, 30s, 1min`, fica em eco (`5–10 s`) sem viewers (com leitura sob demanda em `/internal/gpu`), usa 3 camadas NVML (`CPU/RAM/VRAM/GPU%` no tick; `NVENC/NVDEC`, `Clock SM`, `Watts` e `Temp` em `1 s` ativo / `5 s` ocioso; `name`/`power_limit_w` 1× no boot), protege `stale`/healthcheck em `30s`/`1min`, e só redesenha `<canvas>`/tabelas quando há dado novo. Refs: [`Plano 030 §3.1`](plans/030-onda1-observador-gpu-global-e-higiene-conexoes.md) · [Estudo de Caso](implementations/plano-030-onda1-observador-gpu-global-e-higiene-conexoes.md). |
| **OPT-06** | `P0` | Concluído (`1.14.0`) | Satélites GPU (`bgremover 0.1.2`, `whisperx 0.2.1`, `rea-video 0.2.1`, `m8-voicebox 0.3.4`) | P / Baixo | **Arrancar o `nvidia-smi` do `/health` dos 4 serviços de GPU** | **Concluído:** os 4 satélites deixaram de chamar `nvidia-smi` em `GET /health` (retornam `gpu_name/vram_* = null`, mantendo `worker_active` e `queue_depth`; `query_nvidia_smi()` preservado só em `POST /internal/drain` no `m8-voicebox`). Zero spawns `nvidia-smi` em produção. Ref: [Estudo de Caso](implementations/plano-030-onda1-observador-gpu-global-e-higiene-conexoes.md). |
| **OPT-03** | `P0` | Concluído (`1.14.0`) | `media8-engine` | P / Mínimo | **Parar de recriar conexão de rede do zero a cada 5 s ao checar os satélites** | **Concluído:** `SatelliteProber` mantém um único `httpx.AsyncClient` compartilhado no `lifespan` (fechado no `finally`) com cache TTL `12 s` e lock anti-stampede em `probe_satellites()`. `GET /v1/satellites`: `2,6 ms` (hit) / `20,7 ms`, `7/7` saudáveis. Ref: [`clients.py`](../src/media8_engine/clients.py). |
| **OPT-04** | `P0` | Concluído (`1.14.0`) | `media8-engine` | P / Mínimo | **Fechar o banco `engine_jobs.db` logo após cada operação (`abre → opera → fecha`)** | **Concluído:** `_connect()` convertido para `@contextmanager` com `finally: conn.close()` em todos os 17 pontos de `EngineJobQueue`, e `_list_jobs_with_conn()` removeu a conexão aninhada em `get_batch_summary()`. Validado em 500× chamadas sobre cópia real: `delta_fd = 0`, **`+0,02 MB`** (vs **`+14,2 MB`** antes). Ref: [`job_queue.py`](../src/media8_engine/job_queue.py). |
| **OPT-05** | `P0` | Concluído (`1.14.0`) | `media8-engine` | P–M / Baixo | **`GET /v1/projects` só no SSD (`tier="hot"`) por padrão + cliente S3 único com fechamento imediato** | **Concluído:** default de `GET /v1/projects` e `project_catalog()` alterado para `tier="hot"` (`218` projetos em `201,9 ms` vs `12,8 s` em `?tier=all`); `list_all_projects()` mantém `tier="all"` explicitamente; `project_storage_status()` consulta `Catalog` local antes do S3; `_create_s3_client()` usa `boto3.session.Session().client(...)` (thread-safe) e `_managed_s3_client()` garante `close()` em `finally` com 1 cliente por operação. Ref: [`storage_manager.py`](../src/media8_engine/storage_manager.py). |

### Ondas Futuras (Preservadas em Backlog para Discussão Posterior)

#### Onda 2 — Limpeza de Vazamentos de Conexão, Formulários e Baseline de RAM (4 itens · `P1`)

| Ordem / ID | Prioridade | Status | Escopo | Esforço / Risco | Otimização (em português direto) | O que acontece hoje → O que muda (e referências técnicas) |
| :--- | :---: | :--- | :--- | :---: | :--- | :--- |
| **OPT-07** | `P1` | Backlog | `media8-engine` | P / Mínimo | **Fechar a conexão se der erro no meio de um áudio do Voicebox ou download de URL** | **Hoje:** se der erro de rede ou nome de arquivo inválido, a engine sai sem fechar o stream aberto (e num caso do Voicebox deixa áudio temporário sem apagar). **Muda:** validar `_safe_*_name` **antes** de abrir o stream, fechar `AsyncExitStack` em `except BaseException` e limpar geração efêmera no `m8-voicebox` se `open_audio_stream()` falhar com `return_audio=True`. Refs: [`voicebox_client.py#L130-L163`](../src/media8_engine/voicebox_client.py#L130-L163), [`url_ingest.py#L124-L131`](../src/media8_engine/url_ingest.py#L124-L131), [`voicebox_service.py#L317-L342`](../src/media8_engine/voicebox_service.py#L317-L342), `#L556-L618`, `#L873-L930`. |
| **OPT-08** | `P1` | Backlog | `media8-engine` | P / Mínimo | **Fechar arquivo temporário de upload de `.zip` e checar tamanho antes** | **Hoje:** no upload de asset, `request.form()` fica aberto sem fechar e o `.zip` é lido inteiro na RAM antes de checar o limite. **Muda:** usar `async with` no formulário e validar `library_asset_max_upload_mb` antes de `upload.read()`. Ref: [`api.py#L1164-L1173`](../src/media8_engine/api.py#L1164-L1173). |
| **OPT-09** | `P1` | Backlog | `media8-engine` | P / Baixo | **Arrumar quando a conexão com o `m8-voicebox` é fechada** | **Hoje:** se a engine desligar sem usar voz recentemente, não fecha `_client`; e quando a GPU do Voicebox descansa (15 s), fecha `_client` mesmo com leituras concorrentes. **Muda:** não derrubar a conexão de leitura no drain da GPU e sempre fechar no `lifespan`. Refs: [`voicebox_client.py#L50`](../src/media8_engine/voicebox_client.py#L50), `#L92-L95`, `#L181-L190`, [`api.py#L208`](../src/media8_engine/api.py#L208). |
| **OPT-10** | `P1` | Backlog | `media8-engine` | P / Mínimo | **Parar de reler o `.env` toda hora e não carregar `onnxruntime` à toa** | **Hoje:** `/health` abre e lê `.env` 2× do disco por poll e importa `onnxruntime` no processo principal (`~27 MB` fixos pra sempre), mesmo com o OCR rodando em subprocesso. **Muda:** cache por `mtime` na leitura do `.env` e consulta dos providers ONNX em subprocesso descartável no boot. Refs: [`api.py#L328-L346`](../src/media8_engine/api.py#L328-L346), [`drive_api.py#L71-L90`](../src/media8_engine/drive_api.py#L71-L90), [`media_portaria.py#L55-L71`](../src/media8_engine/media_portaria.py#L55-L71), [`gpu_lock.py#L51-L72`](../src/media8_engine/gpu_lock.py#L51-L72). |

#### Onda 3 — Eliminação de Picos Gigantes de RAM em Tarefas Pesadas e Resiliência de Drain (4 itens · `P2`)

| Ordem / ID | Prioridade | Status | Escopo | Esforço / Risco | Otimização (em português direto) | O que acontece hoje → O que muda (e referências técnicas) |
| :--- | :---: | :--- | :--- | :---: | :--- | :--- |
| **OPT-11** | `P2` | Backlog | `media8-engine` | M / Baixo | **Baixar vídeo recortado (`bgremover`) direto pro disco em vez de segurar na RAM** | **Hoje:** `dl.content` carrega vídeos ProRes4444/WebM-alpha inteiros na RAM (centenas de MB a `> 1 GB`), subindo o pico do `glibc`. **Muda:** usar `client.stream(...)` + `aiter_bytes()` gravando em pedaços no disco. Ref: [`clients.py#L469-L490`](../src/media8_engine/clients.py#L469-L490). |
| **OPT-12** | `P2` | Backlog | `media8-engine` | M / Baixo | **Salvar áudio de transcrição no disco enquanto espera a fila da GPU** | **Hoje:** vários áudios enviados para transcrever ficam presos na RAM dentro da closure da fila enquanto aguardam GPU. **Muda:** fazer spool em disco na entrada e colocar guardas de tamanho em leituras do `voicebox`. Refs: [`api.py#L774-L789`](../src/media8_engine/api.py#L774-L789), [`voicebox_api.py#L267`](../src/media8_engine/voicebox_api.py#L267), `#L327`, [`voicebox_mcp.py#L195-L199`](../src/media8_engine/voicebox_mcp.py#L195-L199). |
| **OPT-13** | `P2` | Backlog | `media8-engine` | M / Baixo | **Colocar limite de tentativas se um serviço satélite cair/travar no drain** | **Hoje:** loops `while True` ficam tentando liberar a GPU de 2 em 2 s para sempre se o satélite cair, segurando lease e travando shutdown gracioso. **Muda:** teto de retry / circuit-breaker preservando verificação de segurança de VRAM livre. Refs: [`resident_gpu.py#L152-L158`](../src/media8_engine/resident_gpu.py#L152-L158), [`clients.py#L697-L713`](../src/media8_engine/clients.py#L697-L713), [`rea_remote.py#L98-L121`](../src/media8_engine/rea_remote.py#L98-L121). |
| **OPT-14** | `P2` | Backlog | `media8-engine` | M / Médio | **Rodar o corte por onda (`wave_cutter`) em processo separado** | **Hoje:** `corte_por_onda.py` roda dentro da engine carregando o áudio inteiro em `float64` (`~2,1 GB/h` de vídeo), deixando a memória alta mesmo após terminar. **Muda:** isolar em subprocesso (ou janelamento `float32`) para devolver 100% da RAM ao terminar. Refs: [`wave_cutter.py#L62`](../src/media8_engine/wave_cutter.py#L62), `#L206`, [`corte_por_onda.py`](../vendor_helpers/corte_por_onda.py) (`L88-L90`). |

#### Onda 4 — Higiene de Longo Prazo para Uptimes de Semanas (3 itens · `P3`)

| Ordem / ID | Prioridade | Status | Escopo | Esforço / Risco | Otimização (em português direto) | O que acontece hoje → O que muda (e referências técnicas) |
| :--- | :---: | :--- | :--- | :---: | :--- | :--- |
| **OPT-15** | `P3` | Backlog | `media8-engine` | P / Mínimo | **Limpar tarefas antigas do `engine_jobs.db` automaticamente com a engine ligada** | **Hoje:** a purga de 7 dias só roda quando a engine reinicia (`28 MB`, `1.726` registros) e `engine_cancelled_batches` nunca expira. **Muda:** rodar retenção periódica em runtime. Ref: [`job_queue.py#L227-L237`](../src/media8_engine/job_queue.py#L227-L237). |
| **OPT-16** | `P3` | Backlog | `media8-engine` | P / Mínimo | **Limpar travas antigas da memória e arquivos `.lock` esquecidos** | **Hoje:** cada projeto editado cria uma trava no dict global `_PROJECT_LOCKS` e um arquivo `.lock`/`.sqlite` que nunca saem. **Muda:** usar `WeakValueDictionary` para `_PROJECT_LOCKS` e higiene de lock-files órfãos. Refs: [`recipe.py#L228-L235`](../src/media8_engine/recipe.py#L228-L235), [`storage_guard.py#L23`](../src/media8_engine/storage_guard.py#L23), [`ref_profiles.py#L126`](../src/media8_engine/ref_profiles.py#L126), [`transfer.py#L195`](../src/media8_engine/transfer.py#L195), [`asset_library.py#L148`](../src/media8_engine/asset_library.py#L148). |
| **OPT-17** | `P3` | Backlog | `media8-engine` | P / Mínimo | **Fechar imagens (`PIL`) e arquivo `.active` logo depois de usar** | **Hoje:** objetos `PIL.Image` e o marcador `.active` dependem do coletor de lixo para fechar. **Muda:** fechamento determinístico com `with`/`.close()`. Refs: [`media_staging.py#L49-L61`](../src/media8_engine/media_staging.py#L49-L61), [`asset_curator.py#L175`](../src/media8_engine/asset_curator.py#L175), `#L190`, [`visual_qa.py#L252`](../src/media8_engine/visual_qa.py#L252), `vendor_helpers/conferir_dados.py:293`, `portao.py:196-206`, `contact_sheet.py:116,183`. |

### Itens Auditados e Descartados (Sem Leak)

Para evitar retrabalho em auditorias futuras, os componentes abaixo foram verificados e não têm vazamento:

- **Gateway MCP** ([`api.py#L187-L193`](../src/media8_engine/api.py#L187-L193)): roda em modo sem estado (`stateless_http=True`), não acumula sessões.
- **`GpuLockManager` / `ResourceScheduler`** ([`gpu_lock.py#L95`](../src/media8_engine/gpu_lock.py#L95), [`scheduler.py#L137-L139`](../src/media8_engine/scheduler.py#L137-L139)): histórico travado em 25 itens, filas e leases limpos na saída/expiração, 3 chaves fixas.
- **`EngineJobQueue` em memória** ([`job_queue.py#L138-L139`](../src/media8_engine/job_queue.py#L138-L139), `#L477-L484`): `_tasks` e `_executions` sempre removidos ao terminar (`forget_task`).
- **`DriveIngestion`**, **`StorageV2` / `Catalog`** ([`storage_catalog.py#L44-L60`](../src/media8_engine/storage_catalog.py#L44-L60)) e **`ref_profiles.flight`** ([`ref_profiles.py#L123-L138`](../src/media8_engine/ref_profiles.py#L123-L138)): fecham conexões/streams/locks corretamente em `finally`.
- **`PortaoWorker` / RapidOCR CUDA** ([`qa_gate.py#L163-L232`](../src/media8_engine/qa_gate.py#L163-L232)): subprocesso isolado encerrado com `SIGKILL` quando ocioso, devolvendo 100% da VRAM e RAM do worker.
- **`media_portaria._run`** e helpers one-shot em `vendor_helpers/`: subprocessos descartáveis encerrados corretamente.

### Sequência de Ondas das Otimizações

1. **Onda 1 — Concluída ([`Plano 030`](plans/030-onda1-observador-gpu-global-e-higiene-conexoes.md) · [`Estudo de Caso`](implementations/plano-030-onda1-observador-gpu-global-e-higiene-conexoes.md) · `P0` · `1.14.0`):** `OPT-02` + `OPT-06` (Observador Global GPU / zero `nvidia-smi`), `OPT-03`, `OPT-04`, `OPT-05`
2. **Onda 2 — Discussão futura (`P1` · vazamentos de conexão, formulários e baseline de RAM):** `OPT-07` → `OPT-08` → `OPT-09` → `OPT-10`
3. **Onda 3 — Discussão futura (`P2` · picos pesados de RAM e resiliência de drain):** `OPT-11` → `OPT-12` → `OPT-13` → `OPT-14`
4. **Onda 4 — Discussão futura (`P3` · higiene de longo prazo):** `OPT-15` → `OPT-16` → `OPT-17`

---

## Sequência Recomendada de Execução (Onda 1 → Onda 2)

```mermaid
flowchart LR
    subgraph Onda1["Onda 1 · Fundação (Plano 025)"]
        P25A["025.A<br/>Asset Library"] --> P25B["025.B<br/>Overlay Profiles"] --> P25C["025.C<br/>Voice Envelope + Ciclope"]
    end
    subgraph Onda2["Onda 2 · Modelos 3D (Plano 024)"]
        P24A["024.A<br/>GLB + model-3d@1.0.0"] --> P24B["024.B<br/>Portaria 3D 4K→2K"]
        P24A --> P24C["024.C<br/>Sculta Hard-Surface"]
        P24B -. "Otimiza e cataloga" .-> P24C
    end
    P25A --> P24A
    P25C -. "Lip-sync 3D" .-> P24A
```
