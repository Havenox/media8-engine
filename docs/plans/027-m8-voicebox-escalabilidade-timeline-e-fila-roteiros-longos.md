# Plano 027 — Playback em `/scripts`, Timeline Ultraleve (Peaks + Canvas + Virtualização) e Fila Fidedigna no `m8-voicebox`

- **Status:** Concluído (`2026-12-19`) · [Estudo de Caso](../implementations/plano-027-m8-voicebox-escalabilidade-timeline.md)
- **Prioridade:** `P0` (playback mudo em `/scripts` + `557 requests / 179 MB` na timeline) / `P1` (fila, health e polimento PT-BR)
- **Data:** `2026-12-19`
- **Repositório afetado:** `G:\DEV\Media8\m8-voicebox` (`0.3.0` → **`0.3.1`**, `PATCH` — correção de bug e escalabilidade; **sem alterações necessárias na `media8-engine`**)
- **Pré-requisito de cutover:** duas checagens consecutivas de ociosidade (`10s`) em `GET http://localhost:8780/v1/scheduler`, backup de `.env`/`voicebox.db` e tag `m8-voicebox:rollback-pre-plano027`.

---

## 1. Diagnóstico Comprovado em Produção (Roteiro `"Código da IA"` — `20.518` chars / `80` blocos / `20:44`)

No teste real de **80 blocos** (`20m44s`, `0` erros de GPU, Auto-Ripple exato com `gap = 200 ms`, `3.341/3.341` palavras preservadas), a auditoria de código + DevTools comprovou **7 causas reais**:

| # | Severidade | Sintoma observado | Causa raiz exata no código |
| :---: | :---: | :--- | :--- |
| **1** | **`P0`** | Clicar em **Play** na timeline ou `▶` no bloco muda o ícone para Pause em `0:00 / 20:44`, mas **nenhum áudio toca** (mesmo após `80/80` prontos). | `useStoryPlayback(story?.items)` é montado **apenas** em `app/src/components/StoriesTab/StoryContent.tsx:119` (rota `/stories`). Na rota **`/scripts`**, nenhum `AudioContext` existe para reagir a `storyStore.play()` — o console mostra `[StoryStore] Play called` com **zero** logs `[StoryPlayback]`. |
| **2** | **`P0`** | Aba extremamente pesada: **`557` requests · `98,2 MB` transferidos · `179 MB` de recursos** apenas para abrir o roteiro. | `ClipWaveform` em `app/src/components/StoriesTab/StoryTrackEditor.tsx:46-138` instancia **1 `WaveSurfer` + 1 `<audio>` + múltiplos `GET 206 Partial Content` por clipe** (80 simultâneos, fora do limite de 6), e tem `fullWaveformWidth` nas dependências do `useEffect` (zoom/resize destrói e recria todos). |
| **3** | **`P1`** | Ouvir ao vivo durante a geração aborta o preload em loop contínuo e 80–150 `AudioBuffer`s pressionam RAM (`170–300 MB`). | `useStoryPlayback.ts` executa `cancelled = true` no cleanup toda vez que `items` muda de referência (a cada bloco novo a cada `2s`), abortando `fetch`/`decodeAudioData` em andamento e sem prioridade no playhead nem teto LRU. |
| **4** | **`P1`** | Refetch duplicado `GET /stories/{id}` e `playbackItems` congelado durante geração progressiva. | `useStructuredScript` é chamado em `AppFrame.tsx` e `StructuredStoriesTab.tsx`, disparando 2× `invalidateQueries(['stories', backing_story_id])` por `updated_at`; `storyStore.setActiveStory` ignora updates quando `playbackStoryId === storyId` (travando seek em blocos recém-gerados); `ScriptBlockRow` re-renderiza todas as 80 linhas a cada tick de `2s`. |
| **5** | **`P1`** | Todos os blocos pendentes aparecem como `"generating"` em vez de `"queued"` (`Fila #2..#38`). | `_enqueue_single_block()` grava `Generation.status='loading_model'` e `_sync_block_live_status()` (`m8_satellite/structured_stories/service.py:393-414`) promove `loading_model` → `'generating'` mesmo quando `queue_position >= 1`. |
| **6** | **`P2`** | `GET /health` retorna `model_loaded: false` com `loaded_models: ["tts:omnivoice"]`. | `m8_satellite/health_ext.py:61-85` mistura `_collect_health()` upstream sem considerar `list_loaded_models()` do overlay. |
| **7** | **`P2`** | Bloco `#78` terminou em `:` no fim de parágrafo antes da pergunta do `#79`. | `chunker.py` fecha bloco no `\n\n` com `respect_paragraphs=True` assim que atinge `min_chars`, mesmo quando a frase termina em dois-pontos. |

> *Observação de console:* os erros `Unchecked runtime.lastError: Could not establish connection` vêm de extensão do navegador do usuário e não pertencem ao `m8-voicebox`. O `404` em `/vite.svg` é apenas favicon ausente.

---

## 2. Arquitetura Alvo & Decisões (`ADRs 027.1–027.7`)

```mermaid
flowchart TD
    UI["/scripts (AppFrame + StructuredStoriesTab)"] --> PB["useStoryPlayback(story.items)<br/>(montado em AppFrame só p/ /scripts)"]
    PB --> CACHE["storyAudioCache.ts (singleton)<br/>Fila persistente 4× · Prioridade playhead · LRU 24 buffers"]
    UI --> TL["StoryTrackEditor.tsx<br/>Virtualização horizontal (±400px overscan)"]
    TL --> CW["CanvasClipWaveform (&lt;canvas&gt; 2D)<br/>Redesenho &lt; 0,1ms no zoom/trim · zero WaveSurfer/&lt;audio&gt;"]
    CW -->|"1 único GET JSON (~15–20 KB)"| PK["GET /stories/{id}/peaks?bins=96<br/>Leitura direta de WAV em disco · Cache LRU"]
    CACHE -->|"fetch/decode apenas do playhead + 3 próximos"| WAV["GET /audio/{generation_id}"]
```

### ADR-027.1 (`P0` Bloqueante) — Montar `useStoryPlayback` em `/scripts` + Sincronização Viva de `playbackItems`
- **Decisão:** montar `useStoryPlayback(isScriptsRoute ? story?.items : undefined)` diretamente em `app/src/components/AppFrame/AppFrame.tsx`, mantendo `StoryContent.tsx` (`/stories`) 100% intocado e sem duplicar `AudioContext`.
- **Sincronização de store (`app/src/stores/storyStore.ts`):**
  - Adicionar `syncStoryItems(storyId, items, totalDurationMs)` — atualiza `playbackItems` e `totalDurationMs` in-place quando novos blocos chegam durante a geração, **preservando** `isPlaying` e `currentTimeMs`.
  - Adicionar `playFrom(storyId, items, startTimeMs)` — garante que clicar em `▶` de qualquer bloco em `ScriptEditor.tsx` atualize `playbackItems`, posicione o playhead em `startTimeMs` e inicie a reprodução imediatamente.

### ADR-027.2 (`P0` Performance) — Peaks no Servidor + `CanvasClipWaveform` + Virtualização Horizontal
- **Backend (`m8_satellite/structured_stories/peaks.py` + rota em `routes.py`):**
  - Expor **`GET /stories/{story_id}/peaks?bins=96`** (registrado **antes** do catch-all SPA; serve tanto `/scripts` via `backing_story_id` quanto `/stories`!).
  - Extrai `bins` (`16..256`, padrão `96`) picos normalizados (`0.00..1.00`) diretamente do WAV em disco (`wave`/`soundfile`), com cache LRU em memória chaveado por `(generation_id, version_id, mtime_ns, bins)`.
  - **Ganho estimado:** em 80 blocos, sai de **`557` requests / `98,2 MB` transferidos / `179 MB` de recursos** para **`1` único GET JSON de `~15–20 KB` em `< 30 ms`** (~`5.000×` menos tráfego).
- **Frontend (`app/src/components/StoriesTab/StoryTrackEditor.tsx`):**
  - Substituir `ClipWaveform` (`WaveSurfer` + `<audio>`) por **`CanvasClipWaveform`** puro em `<canvas>` 2D (zero `<audio>`, zero Shadow DOM, redesenho em `< 0,1 ms` ao mudar zoom ou trim usando os picos já em cache; fallback suave a picos extraídos do `AudioBuffer` ou barra placeholder enquanto o pico chega).
  - **Virtualização horizontal:** acompanhar `scrollLeft` (via `requestAnimationFrame`) + `containerWidth` com overscan `±400 px`, renderizando DOM/Canvas **apenas dos clipes visíveis no viewport horizontal** (~8–15 clipes mesmo em roteiros de 300 blocos), preservando drag, trim, split, volume e zoom em `/stories` e `/scripts`.

### ADR-027.3 — Cache de Áudio Persistente, Prioridade no Playhead & LRU (`storyAudioCache.ts`)
- Criar singleton `app/src/lib/audio/storyAudioCache.ts` fora do ciclo de re-render do React:
  - Fila persistente (`MAX_CONCURRENCY = 4`): novos blocos chegando a cada `2s` **nunca** cancelam `fetch`/`decodeAudioData` já em andamento.
  - **Prioridade *playhead-first* (`prioritizeAt(items, storyTimeMs)`):** ao clicar em Play ou Seek (ex.: bloco `#01`, `#40` ou `#79`), o clipe sob o playhead + próximos 3 clipes vão para o topo da fila. Assim que o buffer do playhead fica pronto (`< 150 ms`), o callback `onBufferReady` acorda `useStoryPlayback` e inicia o áudio sem esperar os outros 75 clipes.
  - **LRU limitado (`MAX_AUDIO_BUFFERS = 24`, ~50–60 MB RAM máx.):** evicta os buffers mais distantes do playhead mantendo os `peaks` (`~200 B/clipe`) residentes.

### ADR-027.4 — Eliminação de `GET /stories/{id}` Duplicado & `React.memo`
- Em `useStructuredScript(scriptId, { syncBackingStory?: boolean })`: ativar invalidação apenas em `StructuredStoriesTab` (`false` em `AppFrame.tsx`), e disparar `invalidateQueries(['stories', backing_story_id])` somente quando a assinatura real da timeline mudar (`rendered_count` + `total_duration_ms` + IDs/start times).
- Envolver `ScriptBlockRow` em `React.memo` para evitar re-render de 80–300 linhas a cada tick de polling de `2s`.

### ADR-027.5 — Status Fidedigno na Fila (`queued` vs `generating`)
- Em `m8_satellite/structured_stories/service.py` (`_sync_block_live_status`):
  - Quando `q_pos is not None and q_pos > 0`, manter **`status = "queued"`** (preservando `queue_position = q_pos`).
  - Promover para `"waiting_gpu"` ou `"generating"` **somente** quando `q_pos == 0` (job efetivamente ativo no worker).
  - UI passa a exibir exatamente `1` bloco em `Gerando...` (ou `GPU fila`) e os demais como `Fila #2`, `Fila #3`, ..., `Fila #N`.

### ADR-027.6 — Coerência de `model_loaded` em `GET /health`
- Em `m8_satellite/health_ext.py` (`collect_enriched_health`): definir `"model_loaded": bool(base.get("model_loaded") or loaded)`, evitando `model_loaded: false` quando `loaded_models` contém `["tts:omnivoice"]`.

### ADR-027.7 — Polimento PT-BR de Parágrafo Terminado em `:`
- Em `m8_satellite/structured_stories/chunker.py`: com `respect_paragraphs=True`, se o texto acumulado terminar em `:` (introdução de pergunta, citação ou lista), não fechar no `\n\n` quando o próximo parágrafo for do mesmo falante e a soma couber em `soft_max_chars + 120` (evitando blocos soltos como o `#78` do `"Código da IA"`).

---

## 3. Fases de Execução e Portões

### Fase 1 — Backend `m8-voicebox 0.3.1` (Peaks, Status de Fila, Health e Chunker)
**Arquivos:** `m8_satellite/structured_stories/peaks.py` (novo), `routes.py`, `service.py`, `chunker.py`, `m8_satellite/health_ext.py`, `m8_satellite/app.py`, `m8_satellite/__init__.py` (`0.3.1`), testes em `m8_satellite/tests/`.

- [x] **1.1** Implementar `peaks.py` + rota `GET /stories/{story_id}/peaks?bins=96` (com cache LRU por `(generation_id, version_id, mtime_ns, bins)` e leitura direta em disco sem travar event loop via `asyncio.to_thread`).
- [x] **1.2** Corrigir `_sync_block_live_status()` (`q_pos > 0` → `queued`).
- [x] **1.3** Corrigir `model_loaded` em `health_ext.py`.
- [x] **1.4** Aplicar regra anti-fechamento após `:` em `chunker.py`.
- [x] **1.5 Portão Fase 1:** `pytest -v m8_satellite/tests` 100% verde (incluindo testes de peaks/cache, status `Fila #2..#N`, `health` coerente e parágrafo terminado em `:`).

### Fase 2 — Frontend Audio Engine & Store
**Arquivos:** `app/src/lib/audio/storyAudioCache.ts` (novo), `app/src/lib/hooks/useStoryPlayback.ts`, `app/src/stores/storyStore.ts`, `app/src/components/AppFrame/AppFrame.tsx`, `app/src/lib/hooks/useStructuredStories.ts`, `app/src/components/StructuredStoriesTab/ScriptEditor.tsx`.

- [x] **2.1** Criar `storyAudioCache.ts` (fila persistente `4×`, prioridade no playhead, LRU `24` buffers, `onBufferReady`).
- [x] **2.2** Atualizar `storyStore.ts` (`syncStoryItems`, `playFrom`) e `useStoryPlayback.ts` (consumir `storyAudioCache`, sem cancelar decodes ativos no re-render, agendamento imediato assim que o buffer do playhead ficar pronto).
- [x] **2.3** Montar `useStoryPlayback(isScriptsRoute ? story?.items : undefined)` em `AppFrame.tsx` e ligar `ScriptEditor.tsx` (`playFrom`).
- [x] **2.4** Deduplicar invalidação de `['stories', backing_story_id]` em `useStructuredStories.ts` (`syncBackingStory`).

### Fase 3 — Frontend Timeline Ultraleve & Lista Memorizada
**Arquivos:** `app/src/components/StoriesTab/StoryTrackEditor.tsx`, `app/src/components/StructuredStoriesTab/ScriptBlockRow.tsx`, `app/src/lib/api/client.ts`, `app/src/lib/api/types.ts`.

- [x] **3.1** Adicionar `apiClient.getStoryPeaks(storyId, bins)` e hook `useStoryPeaks(storyId)`.
- [x] **3.2** Substituir `ClipWaveform` (`WaveSurfer` + `<audio>`) por `CanvasClipWaveform` em `StoryTrackEditor.tsx` (sem `WaveSurfer` nos clipes, redesenho instantâneo em zoom/trim).
- [x] **3.3** Implementar virtualização horizontal no container `tracksRef` (`scrollLeft` via `rAF` + overscan `±400 px`), mantendo drag/trim/split/volume/zoom intactos em `/stories` e `/scripts`.
- [x] **3.4** Aplicar `React.memo` em `ScriptBlockRow.tsx`.
- [x] **3.5 Portão Fase 3:** `docker build --target frontend -f Dockerfile.cuda` limpo (`0` erros) e `StoryContent.tsx` / `StoriesTab.tsx` / `StoryChatItem.tsx` / `StoryList.tsx` intocados.

### Fase 4 — Cutover Seguro & Validação Real no Roteiro `"Código da IA"` (80 Blocos)
- [x] **4.1** Duas checagens consecutivas de ociosidade (`10s`) em `GET http://localhost:8780/v1/scheduler` + backup (`.env` + `voicebox.db`) + tag `m8-voicebox:rollback-pre-plano027`.
- [x] **4.2** Deploy `m8-voicebox 0.3.1` (`git pull --ff-only`, `docker compose up -d --build`) + `docker exec m8-voicebox pytest -v m8_satellite/tests`.
- [x] **4.3** Validação ao vivo no roteiro **`"Código da IA"` (80 blocos / 20:44)**:
  1. Clicar em **Play** na timeline (`0:00`) e no botão `▶` dos blocos `#01`, `#40` e `#80` → áudio toca imediatamente (`< 150–300 ms`) com playhead sincronizado.
  2. Abrir DevTools Network → confirmar queda drástica de **`557` requests / `98,2 MB` / `179 MB`** para **`< 20` requests / `< 5 MB`** na abertura (com `GET /stories/{id}/peaks` único em `< 30 ms`).
  3. Testar zoom in/out e scroll horizontal fluido (60 FPS) + velocidade `1x / 1.5x / 2x`.
  4. Testar um mini-lote de 3 blocos → confirmar apenas `1` `Gerando...` e os demais `Fila #2`, `Fila #3` + `GET /health` com `model_loaded: true` enquanto carregado.
  5. Confirmar que `/stories` tradicional continua funcionando perfeitamente com `CanvasClipWaveform`.
- [x] **4.4** Fechar estudo de caso `docs/implementations/plano-027-m8-voicebox-escalabilidade-timeline.md`, atualizar índices e `Havenox-PC/servicos/m8-voicebox.md`.

---

## 4. Critérios de Aceite

- [x] Play na timeline e botão `▶` de qualquer bloco em `/scripts` reproduzem áudio real imediatamente (tanto após conclusão quanto durante geração progressiva).
- [x] Abertura do roteiro de 80 blocos (`20:44`) faz **`< 20` requests iniciais** (um único `GET /stories/{id}/peaks` de `47,2 KB` em cache), eliminando os `557` requests / `179 MB` causados por `WaveSurfer`.
- [x] Timeline virtualizada renderiza apenas clipes visíveis no viewport horizontal e redimensiona/dá zoom sem baixar áudio novamente.
- [x] `storyAudioCache` nunca cancela decodes em andamento ao receber novos blocos e mantém teto LRU (`24` buffers).
- [x] Fila exibe exatamente `1` bloco `Gerando...` (ou `GPU fila`) e os demais como `Fila #2..#N`.
- [x] `GET /health` reporta `model_loaded: true` sempre que `loaded_models` não estiver vazio.
- [x] Chunker PT-BR evita fechar bloco imediatamente após `:` no mesmo falante quando cabe no orçamento estendido.
- [x] `StoriesTab`, `StoryContent`, `StoryChatItem` e `StoryList` permanecem intocados e `/stories` ganha a melhoria de waveform leve sem regressão funcional.
