# Plano 029 — Pitch Preservado, Sincronismo Bidirecional, Zoom Fit e Exportação `MP3 > FLAC > Opus > M4B > WAV` (`m8-voicebox 0.3.3` + `media8-engine 1.13.1`)

**Data:** `2026-12-19`
**Versões em produção:** `m8-voicebox 0.3.3` (`9642267c`) · `media8-engine 1.13.1` (`5fb97ac`)
**Plano:** [029-m8-voicebox-playback-pitch-sync-zoom-e-export-flac-opus.md](../plans/029-m8-voicebox-playback-pitch-sync-zoom-e-export-flac-opus.md)

## 1. Mudanças Implementadas

- **Velocidade sem alterar pitch:** `storyAudioCache.ts` e `useStoryPlayback.ts` substituíram `AudioBufferSourceNode` (Web Audio API, que altera pitch) por pool LRU persistente de `HTMLAudioElement` (`MAX_PRELOADED_MEDIA=24`) com `applyPreservesPitch()` (`preservesPitch`, `mozPreservesPitch`, `webkitPreservesPitch`), clock monotônico `performance.now()` e atualização de `playbackRate` in-place sem *stutter*. `AudioPlayer.tsx` também aplica as flags cross-browser.
- **Sincronismo bidirecional Timeline ↔ Roteiro:**
  - `storyStore.ts` ganhou `followPlayback`, `timelineFocusRequest`, `clipClickEvent`, `notifyClipClicked` e `requestTimelineFocus`.
  - Clicar em um clipe na timeline destaca a caixa correspondente em `/scripts`, rola até ela (limpando filtro se oculta) e trava `followPlayback=false` (`dragMovedRef` evita falso clique após arraste).
  - Durante o play sem trava manual, timeline e lista do roteiro avançam automaticamente com destaque **`Tocando`**.
  - Clicar Play em um bloco move a agulha e foca o viewport da timeline no segmento; rolagem manual ou edição travam o auto-follow e exibem o botão **`Seguir`** na barra da timeline.
- **Zoom encaixar na tela:** adicionado botão `Maximize2` (`handleZoomFit`) em `StoryTrackEditor.tsx`, `END_PADDING_PX=24`, ajuste de `minPps` e marcadores adaptativos (`1s..5m`).
- **Exportação `MP3 > FLAC > Opus > M4B > WAV`:**
  - `m8-voicebox 0.3.3`: `ffmpeg.py` (`libmp3lame 160k`, `flac compression_level 5`, `libopus 96k vbr on`, `aac 128k ipod`), fast-path `soundfile` para `flac` em `stories.py`, default `mp3` em `/history`, `/stories` e `/scripts` e menus `ScriptEditor.tsx`/`HistoryTable.tsx` reordenados (`MP3` padrão primeiro, `WAV` por último).
  - `media8-engine 1.13.1`: `VoiceStoryExportRequest.format` default `"mp3"`, `VoiceGenerateRequest.output_format` aceitando `mp3|flac|opus|wav`, `_AUDIO_MEDIA_TYPES` compartilhado e tools MCP `m8_voice_stories`/`m8_voice_scripts` atualizadas.

## 2. Pré-cutover, Backup e Rollback

- **Ociosidade confirmada:** `m8-voicebox` (`queue_depth=0`, `active_gpu_calls=0`, `loaded_models=[]`) e dupla checagem (`10s`) na `media8-engine` (`idle=True`, `active=[]`, `waiting=0`, `jobs_running=0`).
- **Backup:** `C:\Users\Havenox\backups\media8\plano-029-20261219-095943` (`voicebox.env` `919 B`, `engine.env` `2.547 B`, `voicebox.db` `782.336 B`, `engine_jobs.db` `28.856.320 B`).
- **Tags de rollback:** `m8-voicebox:rollback-pre-plano029` e `m8-media8-engine:rollback-pre-plano029`.
- **Deploy:** `m8-voicebox` (`git pull --ff-only` + `docker compose up -d --build`, `18s`) e `media8-engine` (`git pull --ff-only` + `docker compose up -d --no-deps --force-recreate media8-engine`).

## 3. Verificações e Medições Reais

- **Build frontend (`Dockerfile.cuda --target frontend`):** aprovado (`dist/assets/index-ctPCs4Zx.js`); componentes tradicionais de `/stories` intocados.
- **Testes automatizados:**
  - `m8-voicebox 0.3.3` dev: `71 passed, 0 failed` (`33.00s`).
  - `m8-voicebox 0.3.3` prod (`docker exec m8-voicebox pytest -v m8_satellite/tests`): `41 passed, 0 failed` (`22.55s`).
  - `media8-engine 1.13.1` clean env (`m8-media8-engine:cuda12.8`): `14 passed, 0 failed` (`8.51s`).
- **Health & satélites:** `m8-voicebox 0.3.3` (`healthy`), `media8-engine 1.13.1` (`ok`), `7/7` satélites `200 OK`.
- **Bundle SPA servido (`/assets/index-ctPCs4Zx.js`):** 7/7 marcadores presentes (`preservesPitch`, `Encaixar timeline inteira na tela`, `MP3 (compacto · padrão)`, `FLAC (sem perdas)`, `Opus (alta eficiência)`, `WAV (PCM sem compressão)`, `Seguir`).
- **Tamanhos reais de exportação (somente leitura):**
  - **Clipe único (`/history/5891f1fe.../export-audio` de `"Código da IA"`):**
    - `opus`: `116.257 B` (`audio/opus`, `OggS`) → **`-72,0%`** vs WAV (`2,16s`)
    - `mp3` (padrão): `174.285 B` (`audio/mpeg`, `ID3\x04`) → **`-58,0%`** vs WAV (`2,14s`)
    - `flac`: `255.223 B` (`audio/flac`, `fLaC`) → **`-38,5%`** vs WAV (`2,09s`)
    - `wav`: `414.764 B` (`audio/wav`, `RIFF`) (`2,11s`)
  - **Roteiro completo `"Código da IA"` (`125/125` blocos, ~20 min):** `flac` = `35.820.361 B` (`34,2 MB`, `fLaC`, `58,50s`).
  - **Roteiro `"Parecer-gamedev"` (direto `m8-voicebox /scripts/{id}/export-audio`):**
    - `opus`: `1.654.792 B` (`audio/opus`, `OggS`) → **`-73,8%`** vs WAV (`3,30s`)
    - `mp3` (padrão): `2.156.685 B` (`audio/mpeg`, `ID3`) → **`-65,8%`** vs WAV (`5,87s`)
    - `flac`: `3.478.328 B` (`audio/flac`, `fLaC`) → **`-44,9%`** vs WAV (`5,65s`)
    - `wav`: `6.312.044 B` (`audio/wav`, `RIFF`) (`21,30s`)
  - **Proxy `media8-engine 1.13.1` (`POST /v1/voice/scripts/{id}/export`):** `mp3` (`2.867.085 B`, `7,40s`), `flac` (`4.398.869 B`, `6,74s`), `opus` (`2.097.702 B`, `3,76s`), `wav` (`7.765.484 B`, `24,92s`) — todos com headers e magic bytes válidos (crescimento entre medições decorreu de novos blocos de `"Parecer-gamedev"` sendo renderizados ativamente pelo usuário sem interrupção).
