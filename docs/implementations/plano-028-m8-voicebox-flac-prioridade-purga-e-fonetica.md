# Plano 028 — FLAC Lossless, Fila de Prioridade, Auto-Purga, Fonética Pré-TTS e Padrões `100/2/150/250` (`m8-voicebox 0.3.2`)

**Data:** `2026-12-19`
**Versão em produção:** `m8-voicebox 0.3.2` (`8d722759`) · `media8-engine 1.13.0` (sem restart)
**Plano:** [028-m8-voicebox-flac-prioridade-purga-e-fonetica.md](../plans/028-m8-voicebox-flac-prioridade-purga-e-fonetica.md)

## 1. Resumo das Alterações

- **FLAC lossless interno (`PCM_16`) com compatibilidade WAV transparente:**
  - `backend/utils/audio.py` (`save_audio` + `audio_file_to_wav_bytes`), `backend/services/generation.py` (`_generation_audio_ext` default `.flac`), `backend/routes/audio.py` (serve `audio/flac` ao navegador e converte para `audio/wav` `RIFF` quando `?format=wav` ou `X-API-Key` está presente) e `backend/routes/history.py` (`_EXPORT_MIME["flac"]`).
- **Fila de prioridade (`PriorityQueue`):**
  - `backend/services/task_queue.py` convertido para `asyncio.PriorityQueue` (`(priority, seq, job)`, `priority=0` manual/urgente vs `priority=10` lote), com `get_queue_position()` ordenado por prioridade e chegada.
  - `m8_satellite/gpu_coordinator.py` atualizado para repassar `*args, **kwargs` em `wrapped_enqueue`.
  - `regenerate_block()` em `m8_satellite/structured_stories/service.py` passa `priority=0`.
- **Auto-purga imediata:**
  - `_purge_orphan_generations()` apaga imediatamente linhas `Generation`, `GenerationVersion` e arquivos no disco em `split(mode="replace")`, `delete_block` e `delete_script`, protegendo favoritos, `/stories` tradicional e referências em outros roteiros. Regeneração unitária preserva takes anteriores para A/B.
- **Normalizador fonético pré-TTS + Glossário:**
  - Criado `m8_satellite/structured_stories/phonetics.py` (`normalize_text_for_tts()`), aplicado exclusivamente no texto enviado ao TTS (mantendo o texto exibido limpo).
  - Migração aditiva idempotente (`PRAGMA table_info`) adicionando `normalize_acronyms` e `phonetic_glossary_json` em `structured_story_settings`.
  - Editor de glossário e toggle adicionados em `StructuredStoriesSettingsPage.tsx`.
- **Defaults `100/2/150/250`, sliders relaxados e polimento de travessão (`—`/`–`):**
  - Padrões atualizados para `min_chars=100` (`20..600`), `max_sentences=2`, `soft_max_chars=150` (`50..1200`), `hard_max_chars=250` (`80..2000`), step `10`.
  - `_CLAUSE_BREAK_RE` em `chunker.py` recua **antes** de `—`/`–` sem deixar travessão solto.
- **Fix de commit prematuro no Auto-Ripple (descoberto pelos testes):**
  - `init_structured_stories_db(db)` em `m8_satellite/structured_stories/db.py` executava `db.commit()` incondicionalmente mesmo dentro de `get_global_settings(db)` chamado por `recalculate_script_timeline(..., commit=False)`, expondo brevemente `status='rendered'` com `start_time_ms=0` durante o callback. Corrigido com rastreamento `changed` e parâmetro `commit=commit` propagado apenas em `recalculate_script_timeline`.

## 2. Pré-cutover, Backup e Rollback

- **Ociosidade confirmada:** `m8-voicebox` (`queue_depth=0`, `active_gpu_calls=0`, `loaded_models=[]`) e 2 verificações consecutivas (`10s`) na `media8-engine` (`idle=True`, `active=[]`, `waiting=0`, `jobs_running=0`).
- **Backup:** `C:\Users\Havenox\backups\media8\plano-028-20261219-092530` (`.env` `919` bytes + snapshot online `voicebox.db` `749.568` bytes).
- **Tag de rollback:** `m8-voicebox:rollback-pre-plano028`.
- **Deploy:** `git pull --ff-only` (`c1edae9b..8d722759`) + `docker compose up -d --build` em `C:\Users\Havenox\aplicacoes\m8-voicebox` (`17s`). `media8-engine 1.13.0` não precisou de alteração nem reinício.

## 3. Verificações e Métricas Reais (RTX 5070)

- **Suíte em desenvolvimento:** `41 passed, 0 failed` (`24.40s`, `m8_satellite/tests` + `backend/tests/test_history_queue_position.py`).
- **Build frontend (`Dockerfile.cuda --target frontend`):** aprovado (`dist/assets/index-BWuUz2f6.js`); componentes tradicionais de `/stories` (`StoriesTab.tsx`, `StoryContent.tsx`, `StoryChatItem.tsx`, `StoryList.tsx`) 100% intocados.
- **Suíte em produção (`docker exec m8-voicebox pytest -v m8_satellite/tests`):** `39 passed, 0 failed` (`20.99s`).
- **Health pós-deploy:** `m8_satellite_version: "0.3.2"`, `status: "healthy"`, `media8-engine: "1.13.0"` intacta.
- **Padrões globais aplicados ao vivo (`PUT /scripts/settings`):** `min_chars=100`, `max_sentences=2`, `soft_max_chars=150`, `hard_max_chars=250`, `normalize_acronyms=true`.
- **Validação E2E ao vivo (`verify_plano028.py` em roteiro temporário `__verify_plano028__`):**
  - **Roteiro real `"Código da IA"`:** preservado antes e depois (`b1177094-328e-4cb2-91d3-213580ea7844`, `115/115` blocos).
  - **Texto exibido:** manteve `VPS`, `MCP`, `DNS` limpos (sem pontos inseridos na UI).
  - **FLAC vs WAV real RTX 5070 (3 blocos):** `545.466` bytes (`.flac`, `fLaC`, `audio/flac`) vs `961.092` bytes (`.wav`, `RIFF`, `audio/wav`) → **`43,2%` de economia lossless real** nos clipes de teste.
  - **Compatibilidade WAV:** `GET /audio/{id}` com `X-API-Key` e `?format=wav` retornaram `200`, `audio/wav`, cabeçalho `RIFF`.
  - **Peaks em FLAC:** `GET /stories/821d3970-4d29-46e8-bd50-46c525323d2c/peaks?bins=96` decodificou `3/3` clipes `.flac`.
  - **Auto-purga:** `split(mode="replace")` removeu imediatamente `3/3` gerações antigas (`404` no REST e arquivos `.flac` ausentes em `/app/data/generations/`).
  - **Limpeza e drain:** roteiro temporário deletado (`HTTP 200`); `POST /internal/drain?reason=verify_plano028` concluiu com `vram_used_mb=8.125`, `model_loaded=false`, `queue_depth=0`, `active_gpu_calls=0`, `loaded_models=[]`.
