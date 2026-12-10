# Plano 007 — Fluxo Projeto-Cêntrico em 2 Macro-Fases, Brand Kits Vivos & Resource Scheduler para Lotes

**Data:** 08/12/2026\
**Autor:** Eduardo Nascimento (Havenox)\
**Status:** **Concluído (08/12/2026) — Validado em Produção & Benchmark Real (`Estudo de Caso 013`)**\
**Relacionados:** [`Plano 003`](../../../../Havenox-PC/docs/plans/003-ecossistema-producao-edicao-video.md) · [`Plano 004`](004-evolucao-media8-engine-e-client.md) · [`Plano 005`](../../../../Havenox-PC/docs/plans/005-m8-media-downloader-e-ingestao-url.md) · [`Plano 006`](../../../../Havenox-PC/docs/plans/006-higiene-e-retencao-bgremover-e-satelites.md) · [`servicos/media8-engine.md`](../../../../Havenox-PC/servicos/media8-engine.md) · [`servicos/hyperframes.md`](../../../../Havenox-PC/servicos/hyperframes.md) · [`AGENTS.md (Havenox-PC)`](../../../../Havenox-PC/AGENTS.md)

---

## 1. Motivação & Avaliação de Engenharia Sênior

A revisão operacional após os Planos 004–006 (confrontada com a experiência real das Rodadas 1–5 da conversa *Edição De 6 Cortes Podcast 1* e com as medições de hardware do `Havenox-PC`) identificou **4 limitações estruturais** que impedem a operação em escala de agência (10+ projetos em um único lote):

1. **Modelo de pastas errado no cliente (`Entrada` / `Saída` únicas + `M8_DEFAULT_BRAND_KIT` global):**
   - Mistura brutos de clientes distintos na mesma pasta e empurra um único estilo global. Na prática, a instalação configura **apenas a máquina** (`URL` + `M8_PROJECTS_ROOT`), enquanto **brutos, assets, referências (arquivos ou links) e identidade visual pertencem a cada projeto**.
2. **Ausência de "Brand Kit Vivo" (Feedback Loop Estruturado):**
   - Na edição original do Podcast 1, as 5 rodadas de correção do editor (*headline no lugar das legendas*, *manter microfone na máscara*, *split só na metade superior*, *coerência literal fala↔mídia*, *sem zoom out e zoom in suave >= 450 ms*) ficaram espalhadas no histórico do chat e precisaram ser consolidadas manualmente dias depois.
   - O sistema precisa **registrar cada rodada de ajuste** e **evoluir incrementalmente o Brand Kit do cliente** (`v1 → v2 → v3`, com `changelog[]`) à medida que modificações são pedidas — além de permitir construir um kit do zero via `rea-video` + briefing do prompt.
3. **Ausência de Checkpoint Visual Obrigatório antes do Render GPU:**
   - O fluxo padrão deve operar em **2 Macro-Fases explícitas**:
     - **Macro-Fase 1 (Pré-Produção → Preview Interativo no `hf-studio` `:3010`):** corta, transcreve, analisa referência, escolhe B-rolls, recorta 2.5D e compila no HyperFrames — **e PARA aqui por padrão**, entregando o(s) link(s) clicáveis do Studio para revisão antes de gastar GPU renderizando.
     - **Macro-Fase 2 (Aprovação → Render GPU + QA OCR + Entrega):** roda apenas após aprovação humana (ou direto sem pausa se o usuário pedir modo **`autopilot`** no prompt inicial).
4. **Semáforo Global Binário (`gpu_lock` `1` por vez) + Risco de Timeout HTTP em Lotes de 10 Projetos:**
   - A auditoria real de [`gpu_lock.py`](../../src/media8_engine/gpu_lock.py), [`C:\Users\Havenox\.wslconfig`](file:///C:/Users/Havenox/.wslconfig) e [`hyperframes/renderer/entrypoint.mjs`](file:///C:/Users/Havenox/aplicacoes/hyperframes/renderer/entrypoint.mjs) revelou o mapa real de recursos da máquina:

### 1.1 Mapa Real de Hardware & Gargalos Medidos no `Havenox-PC`
- **CPU:** Intel Core i5-14400F (**10C / 16T**: 6 P-cores + 4 E-cores).
- **RAM Host Windows:** `31,83 GB` · **Limite atual do Docker/WSL2 (`.wslconfig`):** **`memory=12GB` + `swap=4GB`** *(principal teto oculto para paralelismo simultâneo de containers!)*.
- **GPU:** NVIDIA GeForce RTX 5070 (**`12.227 MiB` VRAM**, ~`9.800–10.100 MiB` livres em repouso; **8 sessões NVENC simultâneas**).
- **`hf-renderer` hoje:** `PRODUCER_MAX_CONCURRENT_RENDERS=1`, `shm_size: 2gb`, `h264_nvenc` (`encoderWaitAvgMs: 2 ms`, ~`0,3–0,6 GB` VRAM), captura Chromium em `software` com `3 workers` (`captureAvgMs: 69 ms`, ~`2,0–3,5 GB` RAM e `~3–5` threads por render).

### 1.2 Matriz de Concorrência Inteligente por Pool de Recursos

| Pool / Classe | Operações | VRAM Pico | RAM WSL2 Pico | CPU | Paralelismo Seguro (`WSL2 12GB`) | Paralelismo Recomendado (`WSL2 16–18GB`) |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: |
| **`ai_heavy`** *(Exclusivo)* | `bgremover` (SAM 3 + MatAnyone 2)<br>`whisperx` (`large-v3-turbo` + `wav2vec2`) | `6,5–8,5 GB`<br>`4,5–4,6 GB` | `4,5–8,0 GB`<br>`2,8–5,3 GB` | Baixa–Média | **1 por vez** *(nunca 2 modelos pesados juntos: `8,5 + 4,6 > 12 GB VRAM`)* | **1 por vez** *(com **afinidade de fila** p/ drenar o mesmo modelo enquanto quente na VRAM, economizando `~15–17s`/vídeo)* |
| **`ai_light_gpu`** *(ONNX/OCR)* | `rea-video` (`UVR` CUDA + RapidOCR)<br>`qa-gate` (`portao.py` RapidOCR CUDA) | `0,8–1,5 GB`<br>`0,5–1,2 GB` | `1,5–1,8 GB`<br>`0,5–1,0 GB` | Média | **Até 2** em paralelo *(ou 1 junto com `render_hf` / `nvenc_fast`, bloqueado só durante `bgremover`)* | **Até 2–3** em paralelo |
| **`render_hf`** *(Chromium + NVENC)* | `hf-renderer` (`@hyperframes/producer`) | **`0,3–0,6 GB`** *(NVENC leve!)* | **`2,0–3,5 GB`** *(Chromium)* | **Alta (`3–5T`)** | **1 seguro** *(ou **2** somente se `ai_heavy` ocioso e `PRODUCER_MAX_CONCURRENT_RENDERS=2`)* | **2 simultâneos** (`PRODUCER_MAX_CONCURRENT_RENDERS=2`, `shm_size: 4gb`) — validado por benchmark na Fase 3 |
| **`nvenc_fast`** *(Encode puro)* | `wave-cut` (`render_cut` NVENC)<br>`slice-broll` / `prepare_broll_asset` (`-g 12`) | **`0,2–0,4 GB`** | `0,2–0,4 GB` | Baixa | **Até 3–4 em paralelo** *(e concorre tranquilamente com `render_hf`, `qa-gate`, `rea-video` e `whisperx`)* | **Até 4 em paralelo** |
| **`cpu_io`** *(Zero GPU)* | `upload`, `download`, `noise-check`, `word-timing`, `contact-sheet`, `scene-compile`, `m8-media-downloader` (`Semaphore(2)`) | **0 MB** | `0,05–0,3 GB` | Baixa | **Livre (`4–6` em paralelo; downloader max `2` p/ proteger IP)** | **Livre (`6+` em paralelo; downloader max `2`)** |

---

## 2. Arquitetura Alvo (Visão Consolidada)

```mermaid
flowchart TD
    USR["Prompt do Usuario\n(1 projeto ou lote de 10 projetos;\nmodo review padrao ou autopilot)"]
    CLI["media8-engine-client (m8.py + SKILL.md)\nInstalacao: URL + M8_PROJECTS_ROOT\nComandos: scan, brand-kit-save/evolve, feedback, batch-wait"]

    subgraph ENG["media8-engine (:8780 + 25 Tools MCP)"]
        BK["Living Brand Kits & Feedback Ledger\nPOST/PATCH /v1/library/brand-kits\nPOST/GET /v1/projects/id/feedback\n(Escopos: project | brand_kit | house)"]
        JQ["Async Job & Batch Queue\nPOST ...?async_job=true -> 202 job_id\nGET /v1/jobs/id · GET /v1/batches/id\n(Zero Timeout HTTP em lotes 10-20x)"]
        SCH["Resource-Aware Scheduler\nOrcamento VRAM (10.5 GB) + RAM WSL2 (9.5-14.5 GB)\nPools: ai_heavy(1) | render_hf(1-2) | ai_light(2) | nvenc(3-4)\n+ Afinidade de Modelo Quente (Batch Grouping)"]
    end

    ST["Checkpoint Visual (Macro-Fase 1)\nhf-studio (:3010) - Tabela com N links\nAjustes -> feedback_log -> evolui Brand Kit"]
    OUT["Entrega (Macro-Fase 2)\n<projeto>/prontos/final.mp4 + portao.png"]

    USR --> CLI
    CLI --> BK
    CLI --> JQ --> SCH
    SCH -->|"Fim da Macro-Fase 1"| ST
    ST -->|"Modificacoes"| BK
    ST -->|"Aprovacao (ou autopilot)"| JQ
    SCH -->|"Fim da Macro-Fase 2"| OUT
```

---

## 3. Fases de Implementação (Sequência 1 a 1)

### Fase 1 — Brand Kits Vivos & Feedback Loop Incremental (`G:\DEV\Media8\media8-engine`)

1. **Schema Evoluído de Brand Kit (`D:\M8StudioData\library\brand-kits\*.json`):**
   - Mantém 100% compatibilidade com os kits existentes (`padrao-ouro-v2.json` e `consultorio-elegancia.json`).
   - Novos campos opcionais padronizados:
     - `version`: inteiro auto-incrementado (`1, 2, 3...`);
     - `updated_at`: timestamp ISO UTC;
     - `editorial_directives: list[str]`: regras aprendidas do estilo (ex.: *"Headline animada palavra a palavra nos 3s iniciais sem legenda simultânea"*);
     - `avoid_rules: list[str]`: proibições específicas do cliente (ex.: *"Não usar trilha eletrônica agitada"*, *"Evitar fontes condensadas em telas claras"*);
     - `reference_sources: list[dict]`: links/análises `rea-video` que originaram o kit (`url`, `summary`, `created_at`);
     - `changelog: list[dict]`: histórico auditável `{ version, timestamp, source_project, reason, patch_summary }`.
2. **Novos Endpoints HTTP & Módulo `brand_kits.py` (extraído de `scene_builder.py` para manter arquivos coesos):**
   - `POST /v1/library/brand-kits`: cria um novo Brand Kit (validando `id` seguro `[a-z0-9-]`, herança válida ex.: `"padrao-ouro-v2"`, bloqueando `409` se já existir salvo `overwrite=true`, iniciando `version: 1` + `changelog`).
   - `PATCH /v1/library/brand-kits/{kit_id}`: aplica *deep-merge* incremental em `colors`, `fonts`, `rules`, `third_party_voice`, `grade_preset`, acrescenta/deduplica `editorial_directives` e `avoid_rules`, incrementa `version` e grava entrada no `changelog[]`. Proteção de segurança: bloqueia edição direta do kit-base `padrao-ouro-v2` com `403` salvo `allow_base_edit=true` (exigindo aprovação explícita do usuário).
   - `POST /v1/projects/{project_id}/feedback` e `GET /v1/projects/{project_id}/feedback`:
     - Persiste cada pedido de modificação em `projects/<id>/recipe/feedback_log.jsonl` (`round`, `scope: "project" | "brand_kit" | "house"`, `note`, `rule_patch`, `promoted_to_kit`, `timestamp`).
     - Se `apply_override=true`, faz merge em `projects/<id>/recipe/overrides.json` para não regredir em recompilações.
     - Se `promote_to_brand_kit` for informado (`kit_id`), já aciona `PATCH /v1/library/brand-kits/{kit_id}` atomicamente!
3. **Gateway MCP (`20 → 23` tools):**
   - `m8_brand_kit_save` (cria novo kit a partir de `rea-video` + briefing)
   - `m8_brand_kit_evolve` (incrementa kit existente com lições da revisão)
   - `m8_project_feedback_log` (registra/consulta feedback da rodada e aplica override/promoção)
4. **Testes (`tests/test_brand_kits_and_feedback.py`):**
   - Criação, deep-merge incremental com bump de versão + changelog, proteção do `padrao-ouro-v2`, dedup de diretivas, gravação de `feedback_log.jsonl` + `overrides.json` e verificação de que o `scene_builder` herda as evoluções imediatamente.

---

### Fase 2 — Resource-Aware Scheduler (VRAM + RAM WSL2 + Afinidade) & Fila Assíncrona (`G:\DEV\Media8\media8-engine`)

1. **Novo Módulo `src/media8_engine/scheduler.py` (`ResourceScheduler`):**
   - Evolui o `GpuLockManager` mantendo compatibilidade total com `GET /v1/gpu-lock`, `POST /v1/gpu-lock/{acquire,release}` e `data/state/gpu_lock_state.json`.
   - **Controle de Orçamento Duplo + Slots por Pool (`.env` configurável):**
     - `SCHEDULER_VRAM_BUDGET_MB=10500`
     - `SCHEDULER_RAM_BUDGET_MB=9500` *(padrão seguro para `.wslconfig` 12 GB; editável para `14500` caso `.wslconfig` suba para `18 GB`)*
     - `SCHEDULER_MAX_AI_HEAVY=1`
     - `SCHEDULER_MAX_AI_LIGHT=2`
     - `SCHEDULER_MAX_RENDER_HF=1` *(passa a `2` após benchmark da Fase 3)*
     - `SCHEDULER_MAX_NVENC_FAST=3`
   - **Perfis de Custo Determinísticos por Operação:**
     - `bgremover`: pool `ai_heavy` (`vram=8000`, `ram=6500`)
     - `whisperx`: pool `ai_heavy` (`vram=4800`, `ram=4500`)
     - `rea-video`: pool `ai_light_gpu` (`vram=1500`, `ram=1800`)
     - `qa-gate`: pool `ai_light_gpu` (`vram=1200`, `ram=1000`)
     - `hf-renderer`: pool `render_hf` (`vram=600`, `ram=3200`)
     - `nvenc_fast` (`wave-cut`, `slice-broll`, `prepare_broll_asset`): pool `nvenc_fast` (`vram=400`, `ram=400`)
   - **Afinidade de Modelo Quente (*Warm-Model Affinity*):**
     - O scheduler mantém `last_heavy_service` (`"background-remover"` ou `"whisperx"`) e `last_heavy_released_at`.
     - Quando um job pesado libera o pool `ai_heavy` e há fila mista aguardando, o próximo job selecionado prioriza quem usa o **mesmo serviço pesado** ainda carregado na VRAM (dentro de um limite anti-starvation de `max_streak=5`), evitando recarregar SAM 3/MatAnyone 2 ou WhisperX a cada alternância!
   - **Telemetria em `GET /v1/scheduler` e `GET /health`:** mostra VRAM/RAM reservadas vs. livres, leases ativos por pool, fila aguardando por pool e histórico recente.

2. **Novo Módulo `src/media8_engine/job_queue.py` (Fila Assíncrona de Jobs & Lotes — Zero Timeout HTTP):**
   - Banco SQLite leve em `data/state/engine_jobs.db` (com retenção automática de metadados antigos `> 7 dias`, zero mídia pesada armazenada).
   - Qualquer rota pesada passa a aceitar query opcional `?async_job=true&batch_id=<id>`:
     - `POST /v1/projects/{id}/wave-cut`
     - `POST /v1/projects/{id}/transcribe`
     - `POST /v1/projects/{id}/cutout`
     - `POST /v1/projects/{id}/render`
     - `POST /v1/projects/{id}/qa`
     - `POST /v1/rea/analyze`
     - `POST /v1/ingest-url` *(exceto `return`, que é streaming HTTP)*
   - Com `async_job=false` (padrão): comportamento 100% retrocompatível.
   - Com `async_job=true`: retorna **`202 Accepted`** imediato `{ job_id, batch_id, status: "queued", project_id, operation }` e executa em *background task* sob o `ResourceScheduler` **sem timeout curto de fila** (espera limpa na fila interna do servidor).
   - **Novas Rotas de Consulta & Controle:**
     - `GET /v1/jobs?batch_id=...&project_id=...&status=...&limit=50`
     - `GET /v1/jobs/{job_id}` (retorna `status`, `stage`, `created_at`, `started_at`, `finished_at`, `wait_sec`, `run_sec`, `result`, `error`)
     - `GET /v1/batches/{batch_id}` (resumo consolidado: `total`, `queued`, `running`, `completed`, `failed`, `items[]`)
     - `POST /v1/jobs/{job_id}/cancel` (cancela job ainda em `queued`)
   - **Gateway MCP (`23 → 25` tools):**
     - `m8_job_status(job_id)` e `m8_batch_status(batch_id)` (além de parâmetro `async_job: bool = False` e `batch_id: str | None = None` nas tools pesadas).
3. **Testes (`tests/test_scheduler_and_queue.py`):**
   - Verifica que `nvenc_fast` (`3` concorrentes) e `ai_light_gpu` (`2` concorrentes) rodam em paralelo simultâneo;
   - Verifica que `bgremover` bloqueia `whisperx` e `2× hf-renderer` quando estouraria VRAM ou RAM budget;
   - Verifica afinidade de modelo quente (3 `bgremover` + 1 `whisperx` na fila drenam os `bgremover` juntos respeitando anti-starvation);
   - Verifica `POST ...?async_job=true&batch_id=b1` → `202` → `GET /v1/batches/b1` consolidando sucesso + falha isolada sem afetar demais itens.

---

### Fase 3 — Benchmark Empírico de Render Paralelo no `hyperframes` (`1×` vs `2×`) & Ajuste Seguro de Recursos

> **Regra de engenharia:** não chutar se `2× hf-renderer` simultâneos são mais rápidos que `1×` em WSL2 (`12 GB` RAM + Chromium software capture) — **medir na máquina real!**

1. Atualizar `C:\Users\Havenox\aplicacoes\hyperframes\docker-compose.yml` e `.env.example` para parametrizar:
   - `PRODUCER_MAX_CONCURRENT_RENDERS=${PRODUCER_MAX_CONCURRENT_RENDERS:-2}`
   - `shm_size: "${HF_RENDERER_SHM_SIZE:-4gb}"`
2. **Benchmark controlado na RTX 5070 + i5-14400F:**
   - Disparar 2 renders curtos reais (`podcast-corte-1` e `podcast-corte-6` em `draft` ou `delivery`):
     - **Rodada A (sequencial, `MAX_CONCURRENT=1`):** medir wall-clock total, pico de RAM/CPU (`docker stats`) e `vram_free_mb`.
     - **Rodada B (paralelo, `MAX_CONCURRENT=2`):** medir wall-clock total, pico de RAM/CPU (`docker stats`), `vram_free_mb` e checar ausência de OOM/swap thrash no WSL2.
3. **Decisão guiada pelos dados reais:**
   - Se **Rodada B** ganhar tempo real (`>= 15%`) ficando dentro do orçamento de RAM do WSL2 (`<= 9,5 GB` usados sem swap thrashing): fixar `PRODUCER_MAX_CONCURRENT_RENDERS=2` e `SCHEDULER_MAX_RENDER_HF=2` em produção!
   - Caso a RAM de `12 GB` do `.wslconfig` seja o gargalo observado, manter `SCHEDULER_MAX_RENDER_HF=1` como padrão seguro em `12 GB` e documentar o ganho exato caso o usuário aprove subir `memory=16GB` em `C:\Users\Havenox\.wslconfig`.

---

### Fase 4 — Reestruturação Projeto-Cêntrica, 2 Macro-Fases & Protocolo de Lote no `media8-engine-client`

1. **Nova Configuração de Instalação (`m8.py config` + `.env.example`):**
   - Trocar o foco de instalação para:
     - `M8_ENGINE_URL=http://192.168.18.18:8780`
     - `M8_API_KEY=`
     - `M8_PROJECTS_ROOT=` *(pasta-mãe onde residem as subpastas de projetos, ex.: `D:\Edicoes\Projetos`)*
     - `M8_EXPORTS_ROOT=` *(opcional; quando vazio, entregas vão para `<pasta_do_projeto>/prontos/`)*
   - Manter retrocompatibilidade silenciosa se alguém ainda tiver `M8_INPUT_DIR`/`M8_OUTPUT_DIR` em `.env` antigo.
   - Remover `M8_DEFAULT_BRAND_KIT` obrigatório da instalação (estilo passa a ser escolhido ou construído **por projeto**).

2. **Novos Subcomandos & Melhorias no [`m8.py`](file:///G:/DEV/Media8/media8-engine-client/m8.py):**
   - **`m8 scan [caminho]`:**
     - Sem argumento: lista os projetos encontrados dentro de `M8_PROJECTS_ROOT`.
     - Apontando para 1 projeto ou pasta-mãe: classifica automaticamente os arquivos locais em `brutos` (`inbox`), `assets` (`brolls`/`fotos`), `referencias` (`references`), `briefing` (`briefing.md`/`.txt`) e pasta de saída (`prontos/`), retornando JSON limpo pronto para o agente processar 1 ou 10 projetos sem desperdício de tokens.
   - **`m8 upload-project <slug> <pasta_local>`:** envia de uma vez `brutos/`, `assets/` e `referencias/` da pasta do projeto para seus respectivos alvos no servidor (`inbox`, `references`) com streaming SHA-256 + deduplicação.
   - **`m8 brand-kit-save --id <slug> --file <kit.json>`** e **`m8 brand-kit-evolve <kit_id> --patch <patch.json> --reason "..." [--project <slug>]`:** cria ou evolui Brand Kits diretamente pela CLI.
   - **`m8 feedback <slug> --note "..." --scope <project|brand_kit|house> [--patch <json>] [--promote-kit <id>]`:** registra ajustes da revisão.
   - **Suporte `--async` + `--batch <id>`** em `wave-cut`, `transcribe`, `cutout`, `render`, `qa`, `rea-analyze`, `ingest-url` + novos comandos **`m8 job <job_id>`**, **`m8 jobs [--batch <id>]`** e **`m8 batch-wait <batch_id>`** (polling leve e resiliente sem timeout HTTP!).
   - **`m8 render <slug> --out-dir <pasta_prontos_do_projeto>`:** baixa `final.mp4` direto para `<pasta_do_projeto>/prontos/` (ou `M8_EXPORTS_ROOT/<slug>/`).

3. **Nova Skill [`.agents/skills/editar-video-m8/SKILL.md`](file:///G:/DEV/Media8/media8-engine-client/.agents/skills/editar-video-m8/SKILL.md), [`AGENTS.md`](file:///G:/DEV/Media8/media8-engine-client/AGENTS.md) e [`README.md`](file:///G:/DEV/Media8/media8-engine-client/README.md):**
   - **Prompt de Instalação (1ª vez):** pede apenas URL do servidor (`Havenox-PC` vs. LAN) e `M8_PROJECTS_ROOT` (+ `M8_EXPORTS_ROOT` opcional).
   - **Descoberta de Projeto / Lote:**
     - Se o prompt não informar projeto/caminho: roda `m8 scan` em `M8_PROJECTS_ROOT` e pergunta via `ask_question` qual projeto (ou caminho personalizado) e se vai usar um Brand Kit existente ou criar estilo novo (`rea-video` + briefing).
     - Se o prompt já trouxer 1 ou N projetos (caminhos + links de referência + briefing): parte direto para a execução sem perguntas redundantes.
   - **Protocolo Oficial em 2 Macro-Fases:**
     - **Macro-Fase 1 (`review`, padrão):** executa até `compile` no HyperFrames e **PARA obrigatoriamente**, apresentando tabela com o(s) link(s) clicáveis do `hf-studio` (`http://<host>:3010/#project/<slug>`), Brand Kit usado/criado e resumo das cenas.
     - **Ciclo de Revisão & Brand Kit Vivo:** a cada pedido de alteração do usuário, o agente registra com `m8 feedback`, aplica override no projeto e — quando for uma preferência recorrente de estilo/cliente — propõe/salva evolução no Brand Kit (`m8 brand-kit-evolve`) para tornar os próximos vídeos mais assertivos.
     - **Macro-Fase 2 (`deliver`):** só dispara após aprovação humana (**ou** imediatamente após Macro-Fase 1 se o prompt inicial pediu modo **`autopilot`** / "sem parar para aprovação"), usando `--async --batch <id>` + `m8 batch-wait` em lotes, auditando `portao.png` e entregando em `<projeto>/prontos/final.mp4`.
   - **Protocolo de Lote (Multi-Projeto):**
     - Usa subagentes isolados por projeto (ou enfileiramento assíncrono em `batch_id` no servidor, respeitando o `ResourceScheduler`) garantindo que erro em 1 projeto (`AUTH_REQUIRED`, áudio ruim, etc.) **nunca** derrube os demais `N-1` projetos.

---

### Fase 5 — Validação E2E de Lote Multi-Projeto, Feedback Vivo & Documentação Família 8

1. **Testes Unitários:**
   - `docker exec media8-engine pytest -v` (todos os `30` existentes + `test_brand_kits_and_feedback.py` + `test_scheduler_and_queue.py`).
   - `python -m unittest discover -s G:\DEV\Media8\media8-engine-client\tests -v` (incluindo `scan`, `upload-project`, `brand-kit-save`/`evolve`, `feedback`, `batch-wait`).
2. **Validação E2E Real pela LAN (`http://192.168.18.18:8780`) com Lote de 3 Projetos Efêmeros (`_m8_b7_p1`, `_m8_b7_p2`, `_m8_b7_p3`):**
   - Criar Brand Kit novo (`_test-kit-p007`) via `m8 brand-kit-save`, rodar Macro-Fase 1 dos 3 projetos usando fila assíncrona (`--async --batch b7_phase1`), confirmar paralelismo real de `nvenc_fast` + serialização segura de `ai_heavy` no `/v1/scheduler`.
   - Simular rodada de feedback (`m8 feedback ... --scope brand_kit --promote-kit _test-kit-p007`), confirmar bump `v1 → v2` + `changelog` + recompilação refletindo a regra nova.
   - Disparar Macro-Fase 2 em lote (`--async --batch b7_phase2`) + `m8 batch-wait`, validar `portao.png` e entrega em `<projeto>/prontos/final.mp4`.
   - Remover todos os projetos efêmeros (`PURGE_TOTAL`) e o Brand Kit de teste (`_test-kit-p007.json`), deixando `D:\M8StudioData` 100% limpo.
3. **Publicação & Governança Família 8 (`G:\DEV\Havenox-PC\`):**
   - `git commit` + `git push` em `media8-engine` e `media8-engine-client` + `git pull --ff-only` em `C:\Users\Havenox\aplicacoes\media8-engine`.
   - Criar Estudo de Caso [`docs/implementations/013-fluxo-projetos-brand-kit-vivo-e-scheduler-lote.md`](../implementations/013-fluxo-projetos-brand-kit-vivo-e-scheduler-lote.md), atualizar `servicos/media8-engine.md`, `servicos/hyperframes.md`, `docs/00-save-state.md`, `docs/logs/action-log.md` e `README.md`.

---

## 4. Checklist Executável do Plano 007

- [x] **Fase 1:** Implementar `brand_kits.py`, `POST/PATCH /v1/library/brand-kits`, `POST/GET /v1/projects/{id}/feedback`, 3 novas tools MCP (`20 → 23`) e `tests/test_brand_kits_and_feedback.py` no `media8-engine`.
- [x] **Fase 2:** Implementar `scheduler.py` (`ResourceScheduler` VRAM + RAM WSL2 + afinidade de modelo quente) e `job_queue.py` (fila assíncrona `?async_job=true`, `GET /v1/jobs`, `GET /v1/batches/{id}`, `23 → 25` tools MCP) + `tests/test_scheduler_and_queue.py`.
- [x] **Fase 3:** Parametrizar `PRODUCER_MAX_CONCURRENT_RENDERS` + `shm_size` no `hyperframes`, rodar benchmark real `1×` vs `2×` renders simultâneos na RTX 5070 + WSL2 e fixar o ótimo empírico.
- [x] **Fase 4:** Reestruturar `media8-engine-client` (`M8_PROJECTS_ROOT`, `m8 scan`, `upload-project`, `brand-kit-save`/`evolve`, `feedback`, `--async`/`batch-wait`, skill em 2 Macro-Fases `review` vs `autopilot`, protocolo de lote com subagentes) + testes unitários.
- [x] **Fase 5:** Executar E2E real pela LAN com lote de 3 projetos + evolução de Brand Kit + limpeza total dos artefatos de teste, fazer deploy/push e atualizar a documentação Família 8 (Estudo de Caso `013`).
