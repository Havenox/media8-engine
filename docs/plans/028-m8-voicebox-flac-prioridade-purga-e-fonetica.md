# Plano 028 — Armazenamento FLAC Lossless, Fila de Prioridade, Auto-Purga, Fonética Pré-TTS e Padrões `100/2/150/250` (`m8-voicebox 0.3.2`)

**Status:** Concluído (`2026-12-19`)
**Repositório afetado:** `m8-voicebox` (`0.3.1` → `0.3.2`, commit `8d722759`)
**Compatibilidade:** `media8-engine 1.13.0` (sem alteração ou reinício necessário)

## 1. Contexto e Motivação

Após o uso real da História Estruturada (`/scripts`) em roteiros longos (`"Código da IA"`, `115` blocos), o editor identificou cinco melhorias de armazenamento, latência operacional e qualidade de síntese PT-BR:

1. **Purga imediata em re-segmentação e exclusões:** re-segmentar (`split` `mode="replace"`), excluir bloco (`delete_block`) ou excluir roteiro (`delete_script`) deixava gerações órfãs e áudios antigos no disco até um GC manual.
2. **Armazenamento interno lossless otimizado:** gerações `.wav` ocupavam ~`2×` mais disco e banda de preview do que o necessário sem ganho de qualidade. A escolha aprovada foi **FLAC (`PCM_16`, lossless)** com compatibilidade transparente `WAV` para a `media8-engine`.
3. **Limites de segmentação menores e corte de travessão:** chunks acima de ~`150`–`250` caracteres aumentavam risco de alucinação no TTS; o padrão solicitado foi **`min_chars=100`, `max_sentences=2`, `soft_max_chars=150`, `hard_max_chars=250`**, com sliders relaxados e polimento de corte **antes** de travessão (`—`/`–`).
4. **Regeneração manual furando a fila:** durante renders em lote de 100+ blocos, uma regeneração manual caía no fim da fila FIFO em vez de saltar para **`Fila #1`**.
5. **Normalização fonética pré-TTS de siglas e glossário:** siglas soletradas (`VPS`, `MCP`, `DNS`, `SSH`, `API`, `IA`, `GPU`, etc.) soam melhor separadas por pontos (`V.P.S.`) apenas na entrada do motor TTS, mantendo o texto exibido limpo na interface e preservando siglas pronunciáveis (`PIX`, `RAM`, `APP`, `JSON`), palavras de ênfase (`NUNCA`, `SEMPRE`) e `[tags]`.

## 2. Escopo Implementado

- **FLAC lossless interno (`backend/utils/audio.py`, `backend/services/generation.py`, `backend/routes/audio.py`, `backend/routes/history.py`):**
  - `_generation_audio_ext()` usa `.flac` por padrão (`M8_GENERATION_AUDIO_FORMAT`, `PCM_16`).
  - Navegadores recebem `audio/flac` nativo em `GET /audio/{id}`.
  - Requisições com `?format=wav` ou cabeçalho `X-API-Key` (caminho da `media8-engine 1.13.0`) recebem conversão transparente `audio/wav` (`RIFF`), mantendo compatibilidade zero-downtime sem reiniciar a engine.
- **Fila de prioridade (`backend/services/task_queue.py`, `m8_satellite/gpu_coordinator.py`, `service.py`):**
  - `asyncio.PriorityQueue` com tupla `(priority, seq, job)` (`priority=0` manual/urgente, `priority=10` lote).
  - `get_queue_position()` ordena itens aguardando por prioridade e chegada.
  - `regenerate_block()` envia `priority=0` para furar a fila interna mantendo o `ResourceScheduler` externo FIFO justo.
  - `GpuCoordinator.install_hooks` repassa `*args, **kwargs` no `wrapped_enqueue`.
- **Auto-purga imediata (`m8_satellite/structured_stories/service.py`):**
  - `_purge_orphan_generations()` remove imediatamente linhas `Generation`, `GenerationVersion` e arquivos no disco quando não favoritados e sem referência em `StoryItem` (`/stories` tradicional) ou `structured_script_blocks`.
  - Disparado em `split(mode="replace")`, `delete_block` e `delete_script`; preservado em `regenerate` unitário (histórico de takes A/B).
- **Normalizador fonético pré-TTS (`m8_satellite/structured_stories/phonetics.py`, `db.py`, `schemas.py`, `StructuredStoriesSettingsPage.tsx`):**
  - `normalize_text_for_tts()` aplicado apenas ao texto enviado ao TTS em `_enqueue_single_block()`.
  - Migração aditiva idempotente (`PRAGMA table_info`) adicionando `normalize_acronyms` e `phonetic_glossary_json` em `structured_story_settings`.
  - UI de configurações com toggle e editor chave→valor para glossário fonético.
- **Defaults `100/2/150/250`, sliders relaxados e polimento de `—`/`–` (`chunker.py`, `schemas.py`, `db.py`, UI):**
  - Defaults de fábrica: `min_chars=100` (`20..600`), `max_sentences=2`, `soft_max_chars=150` (`50..1200`), `hard_max_chars=250` (`80..2000`), step `10`.
  - Corte de emergência (`_CLAUSE_BREAK_RE`) recua **antes** de `—`/`–` e limpa travessão solto no início do chunk seguinte.
- **Correção transacional descoberta nos testes (`db.py`, `service.py`):**
  - `init_structured_stories_db(db, commit=...)` passou a checar `changed` e respeitar `commit=False` dentro de `recalculate_script_timeline(..., commit=False)`, eliminando um commit prematuro no meio de `_apply_generation_result_to_block` que expunha `status='rendered'` com `start_time_ms=0` em leituras concorrentes.

## 3. Critérios de Aceite

- [x] `41/41` testes verdes em desenvolvimento e `39/39` verdes dentro do container de produção `m8-voicebox 0.3.2`.
- [x] Build frontend (`Dockerfile.cuda --target frontend`) limpo e componentes tradicionais de `/stories` intocados.
- [x] Backup `.env` + snapshot online de `voicebox.db` + tag `m8-voicebox:rollback-pre-plano028`.
- [x] Validação ao vivo na RTX 5070: `.flac` real (`fLaC`), economia medida vs `.wav`, compatibilidade `audio/wav` (`RIFF`) via `X-API-Key` e `?format=wav`, `/stories/{id}/peaks?bins=96` decodificando `.flac`, auto-purga `3/3` imediata em `replace`, `"Código da IA"` (`115/115`) intacto e drain completo.
