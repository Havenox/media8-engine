# Estudo de Caso — Plano 027: Playback em `/scripts`, Timeline Ultraleve & Fila Fidedigna (`m8-voicebox 0.3.1`)

- **Data:** `2026-12-19`
- **Status:** Concluído e implantado em produção
- **Plano canônico:** [`plans/027-m8-voicebox-escalabilidade-timeline-e-fila-roteiros-longos.md`](../plans/027-m8-voicebox-escalabilidade-timeline-e-fila-roteiros-longos.md)
- **Commit de código (`m8-voicebox`):** `c1edae9b` (`0.3.0` → **`0.3.1`**)
- **Backup & rollback pré-cutover:**
  - `C:\Users\Havenox\backups\media8\plano-027-20261219-084826` (`.env` + snapshot online `voicebox.db`)
  - Tag Docker: `m8-voicebox:rollback-pre-plano027`

---

## 1. Problemas Corrigidos

1. **`P0` Bloqueante — Playback mudo em `/scripts`:** `useStoryPlayback(story?.items)` só estava montado em `StoryContent.tsx:119` (rota `/stories`). Corrigido montando `useStoryPlayback(isScriptsRoute ? story?.items : undefined)` em `AppFrame.tsx` + adicionando `syncStoryItems()` e `playFrom()` em `storyStore.ts` (zero `AudioContext` duplicado e `StoryContent.tsx` 100% intocado).
2. **`P0` Performance — `557 requests / 98,2 MB / 179 MB` na timeline de 80 blocos:** substituído `ClipWaveform` (`WaveSurfer` + `<audio>` + `206 Partial Content` por clipe) por:
   - Endpoint **`GET /stories/{story_id}/peaks?bins=96`** (`m8_satellite/structured_stories/peaks.py`) com cache LRU em memória `(resolved_path, mtime_ns, bins)` — **`47,2 KB` em `1` único GET** para todos os 80 clipes do `"Código da IA"` (**~2.100× menos dados transferidos**).
   - **`CanvasClipWaveform`** puro em `<canvas>` 2D (zero `WaveSurfer`, zero `<audio>`, redesenho instantâneo em zoom/trim).
   - **Virtualização horizontal** (`scrollLeft` via `rAF`, overscan `±400 px`) em `StoryTrackEditor.tsx`.
3. **`P1` Áudio ao vivo & RAM:** singleton `app/src/lib/audio/storyAudioCache.ts` (fila persistente `4×` que nunca aborta decodes no re-render, prioridade *playhead-first* + próximos 3 clipes, callback `onBufferReady` e teto LRU de `24` buffers).
4. **`P1` Polling & Re-render:** deduplicado `invalidateQueries(['stories', backing_story_id])` por assinatura real da timeline em `useStructuredStories.ts` (`syncBackingStory: false` em `AppFrame.tsx`) + `React.memo` em `ScriptBlockRow.tsx`.
5. **`P1` Status de fila fidedigno:** `_sync_block_live_status()` mantém `status = "queued"` sempre que `q_pos > 0`; apenas `q_pos == 0` vira `generating` ou `waiting_gpu`.
6. **`P2` Coerência `/health`:** `health_ext.py` passa a reportar `model_loaded: bool(base.get("model_loaded") or loaded)`.
7. **`P2` Chunker PT-BR (`:`):** `chunker.py` evita fechar parágrafo terminado em `:` quando o próximo parágrafo é do mesmo falante e cabe em `soft_max_chars + 120`.

---

## 2. Evidências de Verificação

- **Docker frontend build (`Dockerfile.cuda --target frontend`):** `vite build` concluído em `3.81s` (`index-C5AvvpEa.js`, `0` erros).
- **`pytest` pré-cutover:** **36/36** (`22.83s`).
- **`pytest` em produção (`m8-voicebox 0.3.1`):** **34/34** (`21.72s`).
- **Verificação ao vivo (`verify_plano027.py`, sem alterar `"Código da IA"`):**
  - `GET /health` → `version=0.3.1`, `status=healthy`.
  - `GET /` → bundle `index-C5AvvpEa.js` confirmado.
  - `GET /stories/{backing_story_id}/peaks?bins=96` no **`"Código da IA"` (80 clipes)** → **`47,2 KB`**, `cache_hits=80/80`.
  - `POST /scripts/preview-split` com parágrafo terminado em `:` → mantido em **`1` único bloco**.
  - Mini-lote temporário de 3 blocos → `rendered=3/3`, **`saw_queued_with_pos=True`**, **`saw_model_loaded_coherent=True`**.
  - Limpeza + `POST /internal/drain?reason=verify_plano027` → **`VRAM=2.536 MiB` usados / `9.408 MiB` livres**.
