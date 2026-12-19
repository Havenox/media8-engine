# Estudo de Caso — Plano 026: História Estruturada no `m8-voicebox` (`0.3.0`) & `media8-engine` (`1.13.0`)

- **Data:** `2026-12-19`
- **Status:** Concluído e validado em produção na RTX 5070
- **Plano canônico:** [`plans/026-m8-voicebox-historia-estruturada-e-chunking-roteiro.md`](../plans/026-m8-voicebox-historia-estruturada-e-chunking-roteiro.md)
- **Commits de código:**
  - `m8-voicebox`: `7e126c77` (`0.2.0` → **`0.3.0`**)
  - `media8-engine`: `44f0326` (`1.12.1` → **`1.13.0`**)
- **Backup & rollback pré-cutover:**
  - `C:\Users\Havenox\backups\media8\plano-026-20261219-082316` (`.env` + snapshot online `voicebox.db` `405.504 B` + `engine_jobs.db` `28.856.320 B`)
  - Tags Docker: `m8-voicebox:rollback-pre-plano026` e `m8-media8-engine:rollback-pre-plano026`

---

## 1. Resumo da Entrega

Entregue de ponta a ponta o novo fluxo **História Estruturada** (`/scripts`) para roteiros longos (**25.000+ caracteres**), mantendo a tela tradicional **Histórias** (`/stories`) 100% preservada (`StoriesTab.tsx`, `StoryContent.tsx`, `StoryChatItem.tsx` e `StoryList.tsx` intocados):

1. **Tabelas estritamente aditivas + *Backing Story* `1:1` (`m8_satellite/structured_stories/db.py`):**
   - `structured_story_settings` (singleton `id = 1`, herda `generation_settings.default_language` / `pt-BR`),
   - `structured_scripts` (`backing_story_id UNIQUE` oculto de `list_stories()`),
   - `structured_script_blocks` (índices `idx_ssb_script_pos`, `idx_ssb_generation`, protegido contra GC no `idle_reaper.py`).
2. **Chunker PT-BR/EN com gate mínimo + LLM janelado opcional (`chunker.py`):**
   - Proteção de abreviações PT-BR/EN (`Dr.`, `Sra.`, `Av.`, `p.ex.`, `cap.`, `nº.`, `E.U.A.`, etc.), decimais, siglas e `[tags]`, com tratamento correto de `etc.` seguido de nova frase em maiúscula.
   - Gate `min_chars = 160` (frases muito curtas acumulam além de `3`), `max_sentences = 3`, `soft_max_chars = 360`, fallback `hard_max_chars = 750`, detecção de falantes (`Nome: fala`) e *tail-merge* anti-órfão.
   - Modo opcional LLM em janelas de `~1.500 chars` com validação lexical `>= 0.96` (fallback determinístico automático) e `unload_llm_model()` em `finally`.
3. **Auto-Ripple atômico & fila 100% server-side (`service.py`, `routes.py`):**
   - Orquestração sobre `task_queue.py` existente (herdando a blindagem FIFO/`waiting_gpu`/heartbeat do Plano 020).
   - **Correção encontrada em teste de integração:** `_apply_generation_result_to_block()` inicialmente comitava `status='rendered'` e `DBStoryItem(start_time_ms=0)` antes de chamar `recalculate_script_timeline()`. Corrigido para `cb_db.flush()` → `recalculate_script_timeline(..., commit=False)` → `cb_db.commit()` atômico, eliminando qualquer janela de corrida em polling.
   - `startup_recover_structured_blocks()` recupera blocos deixados ativos em restart do container.
4. **UI de alta densidade & Configurações em 2 níveis (`app/src/`):**
   - Novo menu **`História Estruturada`** (`/scripts`, ícone `ScrollText`) com linhas compactas (`ScriptBlockRow`), `VoiceAvatarPicker`, edição inline (`Ctrl+Enter` / `Ctrl+Shift+Enter`), `ScriptSplitDrawer` com preview ao vivo, `ScriptSettingsPopover` (badge `Personalizada` + reset em 1 clique) e `StoryTrackEditor` reaproveitado em `AppFrame.tsx`.
   - Nova subpágina **`Configurações → Histórias Estruturadas`** (`/settings/structured-stories`).
   - `useStoryPlayback.ts`: preload limitado a **`6` fetches simultâneos** e suporte a `playbackRate` (`1x / 1.5x / 1.75x / 2x / 3x / 0.5x`) no `StoryTrackEditor.tsx`.
5. **Paridade REST + Tool MCP dedicada (`media8-engine 1.13.0`):**
   - Rotas `/v1/voice/scripts/*` (`wait=true`, `async_job=true`, `request_id` idempotente e export via Portaria de Mídia).
   - Nova tool MCP **`m8_voice_scripts`** (19 ações; total de tools MCP: `55` → **`56`**).
   - Polling no backend da engine (`wait_for_script_idle`) sem segurar `ResidentGpuLane`, permitindo preempção justa entre blocos.

---

## 2. Evidências de Verificação

### Testes automatizados
| Escopo | Comando / Ambiente | Resultado |
| :--- | :--- | :--- |
| `m8-voicebox` Fase 1 (chunker) | `pytest -v m8_satellite/tests/test_structured_stories_chunker.py` | **8/8** (`0.91s`) |
| `m8-voicebox` Fase 2 (service + satélite) | `pytest -v m8_satellite/tests backend/tests/test_history_queue_position.py` | **31/31** (`22.80s`) |
| `m8-voicebox` Fase 3 (frontend bundle) | `docker build --target frontend -f Dockerfile.cuda` | **`vite build` OK** (`3.70s`, `0` erros) |
| `m8-voicebox` produção | `docker exec m8-voicebox pytest -v m8_satellite/tests` | **29/29** (`21.12s`) |
| `media8-engine` produção (clean env) | `docker exec media8-engine env -i ... pytest -q` | **253/253** (`72.86s`) |

### Ensaio E2E ao vivo na RTX 5070 (`media8-engine 1.13.0` ↔ `m8-voicebox 0.3.0`)
- Duas checagens de ociosidade consecutivas (10s) antes do cutover: `active=[]`, `waiting=0`, `jobs_running=0`.
- `GET/PUT /v1/voice/scripts/settings` round-trip OK (`default_gap_ms=200` restaurado).
- `POST /v1/voice/scripts/preview-split` com **26.091 chars PT-BR**: `150` blocos (`avg=173.9`, `min=166`, `max=182`), `0` cortes no meio de frase, `100%` preservação lexical.
- Script de 4 blocos / 2 vozes (`The Computer Guy`, `Stefan3D`): `backing_story_id` oculto de `GET /v1/voice/stories`, troca individual + troca em lote OK.
- `POST /v1/voice/scripts/{id}/render?wait=true`: **4/4** renderizados — `durs_ms=[3960, 2370, 4200, 3310]`, `starts=[0, 4160, 6730, 11130]` (`gap = 200 ms` exato).
- `POST /v1/voice/scripts/{id}/blocks/{b2}/regenerate?wait=true` (texto mais longo + voz trocada): bloco `#2` passou de `2370 ms` → `13870 ms` (**`+11.500 ms`**), empurrando exatamente `#3` (`6730` → **`18230 ms`**) e `#4` (`11130` → **`22630 ms`**).
- Export WAV: **`25.94 s` @ `24.000 Hz`** (exatamente igual a `total_duration_ms=25940`).
- Limpeza + `POST /internal/drain?reason=e2e_plano026`: scheduler ocioso (`active=[]`, `waiting=0`), VRAM **`2.026 MiB` usados / `9.918 MiB` livres** (baseline restaurado).
