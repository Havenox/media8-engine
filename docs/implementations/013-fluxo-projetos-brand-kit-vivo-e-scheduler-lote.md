# Estudo de Caso 013 — Fluxo por Projeto, Brand Kits Vivos, `ResourceScheduler` & Lotes em Paralelo (`Plano 007`)

- **Data:** 08/12/2026
- **Escopo:** Evolução arquitetural de ponta a ponta entre `media8-engine`, `hyperframes`, WSL2 e `media8-engine-client` para suportar: descoberta centrada em pastas de projeto (`scan`/`upload-project`), **2 Macro-Fases** (*prévia no Studio antes do render* vs *autopilot*), **Brand Kits vivos/versionados** retroalimentados por **Feedback Ledger**, **`ResourceScheduler`** com orçamento VRAM + RAM WSL2 e fila SQLite persistente (`--async`/`--batch`), além de **2× renders simultâneos** no `hf-renderer`.
- **Repositórios envolvidos:**
  - `media8-engine` ([dev](../../AGENTS.md) · `c2f90de` sincronizado via `git pull --ff-only` em produção)
  - `media8-engine-client` ([repo](file:///G:/DEV/Media8/media8-engine-client/README.md) · `ff3e568`)
  - `hyperframes` ([compose](file:///C:/Users/Havenox/aplicacoes/hyperframes/docker-compose.yml)) · WSL2 ([`.wslconfig`](file:///C:/Users/Havenox/.wslconfig))

---

## 1. Problema Resolvido

1. **Fluxo rígido na instalação:** `M8_INPUT_DIR` / `M8_OUTPUT_DIR` / `M8_DEFAULT_BRAND_KIT` globais pressupunham uma pasta única de brutos e um kit padrão fixo para todos os clientes, quando cada projeto possui seus próprios `brutos/`, `assets/`, `referencias/` (arquivos ou URLs), identidade visual (existente ou criada via `rea-video` + briefing) e `prontos/`.
2. **Desperdício de tempo de GPU & ausência de revisão contínua:** renderizar diretamente no início impedia revisão barata no `hf-studio` (`:3010`), e pedidos de ajuste em chat se perdiam sem evoluir o `Brand Kit` do cliente.
3. **Concorrência cega em lotes (`10+` projetos):** submeter 10 cargas de IA (`whisperx`, `bgremover`, `rea-video`) ao mesmo tempo saturava os `12 GB` da RTX 5070 ou causava timeouts HTTP, enquanto operações leves em NVENC e múltiplos renders HyperFrames ficavam ociosos em fila única.

---

## 2. O Que Foi Implementado (5 Fases do Plano 007)

### Fase 1 — Brand Kits Vivos & Feedback Ledger (`media8-engine`)
- Criado [`brand_kits.py`](../../src/media8_engine/brand_kits.py) (`DEFAULTS_PADRAO_OURO_V2`, `deep_merge`, criação com versionamento `v1`, evolução `v1 → v2` com `changelog[]` auditável, proteção de `padrao-ouro-v2` contra mutações acidentais e `record_project_feedback`).
- Novas rotas HTTP: `POST /v1/library/brand-kits`, `PATCH /v1/library/brand-kits/{kit_id}`, `GET /v1/projects/{id}/feedback`, `POST /v1/projects/{id}/feedback` (com `scope: project | brand_kit | house` e promoção direta para um Brand Kit).
- Adicionadas 3 tools MCP (`m8_brand_kit_save`, `m8_brand_kit_evolve`, `m8_project_feedback_log`: **`20 → 23`** tools).

### Fase 2 — `ResourceScheduler` Dual (VRAM + RAM) & Fila SQLite (`?async_job=true`)
- Criado [`scheduler.py`](../../src/media8_engine/scheduler.py) sobre o `GpuLockManager` legado com `asyncio.Condition`, orçamento simultâneo de **VRAM (`10.500 MB`)** + **RAM WSL2 (`13.500 MB`)**, pools dedicados (`ai_heavy=1`, `ai_light_gpu=2`, `render_hf=2`, `nvenc_fast=4`) e afinidade de modelo quente com limite anti-inanição.
- Criado [`job_queue.py`](file:///G:/DEV/Media8/media8-engine/src/media8_engine/job_queue.py) persistido em `/app/data/state/engine_jobs.db` (expurgo automático >7 dias e recuperação de jobs interrompidos no restart).
- Suporte a `?async_job=true&batch_id=...` (`202 Accepted`) em `wave-cut`, `transcribe`, `assets/slice-broll`, `cutout`, `ingest-url`, `rea/analyze`, `render` e `qa`, além de `GET /v1/scheduler`, `GET /v1/jobs`, `GET /v1/jobs/{job_id}`, `GET /v1/batches/{batch_id}`, `POST /v1/jobs/{id}/cancel` e +2 tools MCP (`m8_job_status`, `m8_batch_status`: **`23 → 25`** tools).

### Fase 3 — Tuning WSL2 (`16 GB` RAM / `6 GB` Swap) & Benchmark Empírico `1×` vs `2×`
- Atualizado `C:\Users\Havenox\.wslconfig` (`memory=16GB`, `swap=6GB`) e `C:\Users\Havenox\aplicacoes\hyperframes` (`HF_RENDERER_SHM_SIZE=4gb`, `PRODUCER_MAX_CONCURRENT_RENDERS=2`), confirmado dentro do container `hf-renderer` via `free -m` (**`15.992 MiB` RAM · `6.144 MiB` swap**).
- **Benchmark real na RTX 5070** comparando `2` renders HyperFrames (`1080×1920 @ 30fps`, ~`8 s` cada, sem QA):
  - **Round A (`1×` sequencial):** **`30,18 s`** totais (`13,88 s` + `12,19 s` no producer).
  - **Round B (`2×` paralelo via `bench_2x`):** **`20,95 s`** totais (**speedup real de `30,6%`**, `2/2` concluídos, `0` falhas, espera em fila `0,019–0,021 s`, pico `hf-renderer` em **`6,988 GiB / 15,62 GiB`**).
- Como `2×` paralelo foi `30,6%` mais rápido mantendo mais de `8,6 GiB` de folga em RAM no WSL2, ficou travado em produção `PRODUCER_MAX_CONCURRENT_RENDERS=2` + `SCHEDULER_MAX_RENDER_HF=2`.

### Fase 4 — `media8-engine-client` Projeto-Cêntrico & Playbook em 2 Macro-Fases
- `m8.py` e `.env.example`: substituído fluxo rígido por `M8_PROJECTS_ROOT` + `M8_EXPORTS_ROOT` opcional (com retrocompatibilidade `M8_INPUT_DIR`/`M8_OUTPUT_DIR` e sem Brand Kit forçado globalmente).
- Novos comandos: `scan`, `upload-project`, `brand-kit-save`, `brand-kit-evolve`, `feedback`, `scheduler`, `job`, `jobs`, `batch-wait`, suporte a `--async`/`--batch` nos endpoints pesados e `--out-dir` (padrão `<projeto>/prontos/final.mp4`).
- Reescritos `AGENTS.md`, `README.md`, `.agents/skills/editar-video-m8/SKILL.md` e expandido `tests/test_m8_cli.py` (**`4/4`** aprovados).

### Fase 5 — Teste E2E Real na LAN (Lote 3 Projetos + Kit Vivo) & Limpeza
- Executado lote ponta a ponta contra `http://192.168.18.18:8780` com 3 projetos efêmeros (`_m8_b7_p1`, `_m8_b7_p2`, `_m8_b7_p3`) e kit vivo `test-kit-p007`:
  1. `scan` + `upload-project` em todos os 3 projetos;
  2. `brand-kit-save test-kit-p007` (`v1`);
  3. Lote `wave-cut --async --batch` (`3/3` em paralelo no pool `nvenc_fast`, `5,78–6,21 s` cada, `0` falhas);
  4. `compile` inicial + `feedback --scope brand_kit --promote-kit test-kit-p007` evoluindo **`v1 → v2`** com `changelog[]` rastreado em `_m8_b7_p1` + recompile;
  5. Macro-Fase 2: `render --async --batch` (`3/3` concluídos, `0` falhas — `p1` e `p2` renderizaram simultaneamente em `17,22 s` e `16,68 s` no `hf-renderer`, `p3` entrou em seguida em `12,15 s`, e `media8-qa` GPU validou em `ai_light_gpu` com máximo `2` simultâneos), entregando `final.mp4` (`~11,7–12,3 MB`) em `<projeto>/prontos/` e `portao.png` (`~1,4–1,56 MB`) de cada projeto.
- Pós-validação: `PURGE_TOTAL` nos 3 projetos + remoção de `test-kit-p007.json` e arquivos temporários, deixando `D:\M8StudioData\projects` exclusivamente com `podcast-corte-1`, `podcast-corte-2`, `podcast-corte-6` e `D:\M8StudioData\library\brand-kits` com `consultorio-elegancia.json` e `padrao-ouro-v2.json`.

---

## 3. Verificações Finais

- **`media8-engine` (`docker exec media8-engine pytest -v`):** **`36/36 passed`** em **`6,39 s`**.
- **`media8-engine-client` (`python -m unittest discover -s G:\DEV\Media8\media8-engine-client\tests -v`):** **`4/4 OK`** em **`0,579 s`**.
- **Standby pós-lote:** RTX 5070 **`2.090 MiB`** usados / **`9.854 MiB`** livres; containers saudáveis (`media8-engine` `767,6 MiB`, `hf-renderer` `589,1 MiB`, `hf-studio` `268,7 MiB`, `whisperx` `75,16 MiB`, `rea-video` `122,4 MiB`, `bgremover` `155,9 MiB`, `m8-media-downloader` `88,29 MiB` sobre `15,62 GiB` WSL2).

---

## 4. Documentação Relacionada

- [Plano 007 — Fluxo Projeto-Cêntrico, Brand Kit Vivo & `ResourceScheduler`](../plans/007-fluxo-projetos-brand-kit-vivo-e-scheduler-lote.md)
- [Ficha `servicos/media8-engine.md`](../../../../Havenox-PC/servicos/media8-engine.md) · [Ficha `servicos/hyperframes.md`](../../../../Havenox-PC/servicos/hyperframes.md)
- [Save State Atual](../../../../Havenox-PC/docs/00-save-state.md) · [Action Log (`[016]`)](../../../../Havenox-PC/docs/logs/action-log.md)
