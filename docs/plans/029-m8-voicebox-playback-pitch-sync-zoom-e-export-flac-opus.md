# Plano 029 — Pitch Preservado na Aceleração, Sincronismo Bidirecional Timeline ↔ Roteiro, Zoom Encaixar e Exportação `MP3 > FLAC > Opus > M4B > WAV` (`m8-voicebox 0.3.3` + `media8-engine 1.13.1`)

**Status:** Concluído (`2026-12-19`)
**Repositórios afetados:** `m8-voicebox` (`0.3.2` → `0.3.3`, commit `9642267c`) · `media8-engine` (`1.13.0` → `1.13.1`, commit `5fb97ac`)

## 1. Contexto e Requisitos

Durante a revisão ao vivo da História Estruturada (`/scripts`) e da reprodução/exportação, foram solicitadas cinco entregas em `/goal`:

1. **Aceleração sem distorção de pitch:** ao alterar velocidade (`0.5x–3x`), `AudioBufferSourceNode.playbackRate` na Web Audio API alterava velocidade **e** pitch (efeito esquilo/grave). Deve alterar **apenas** a velocidade.
2. **Sincronismo bidirecional Timeline ↔ Roteiro com trava de foco:**
   - Clicar em um segmento de áudio na timeline leva até a caixa de texto correspondente, aplica highlight e trava o auto-follow (`followPlayback=false`) para inspeção.
   - Durante o play sem interação manual, tanto a timeline quanto a lista do roteiro avançam automaticamente destacando o bloco em reprodução.
   - Clicar em Play numa caixa de bloco move a agulha e foca o viewport da timeline naquele segmento.
   - Rolar manualmente a timeline/roteiro ou iniciar edição durante o play pausa o auto-follow; botão **`Seguir`** reativa.
3. **Zoom Fit-to-Screen:** botão extra ao lado de `-`/`+` na barra da timeline (`Encaixar timeline inteira na tela`) que ajusta a escala para caber 100% da duração sem scroll horizontal e adapta o espaçamento dos marcadores de tempo.
4. **Exportação com `FLAC` e `Opus` (UI + API + MCP):** adicionar `flac` e `opus` ao botão Exportar (História Estruturada e Histórico) e às rotas da `m8-voicebox` e `media8-engine`.
5. **Ordem e padrão de exportação `MP3 > FLAC > Opus > M4B > WAV`:** `mp3` passa a ser o formato padrão (fallback) em exportações de `/history`, `/stories` e `/scripts` (UI e API/MCP), com `wav` por último.

## 2. Escopo Implementado

- **`m8-voicebox 0.3.3` — Backend (`ffmpeg.py`, `stories.py`, `routes/stories.py`, `routes/history.py`, `structured_stories/routes.py`):**
  - `ENCODERS` expandido com `mp3` (`libmp3lame 160k`), `flac` (`compression_level 5`), `opus` (`libopus 96k vbr on`, `-f opus`), `m4b` (`aac 128k`, `-f ipod`); capítulos aplicados apenas em `mp3`/`m4b`.
  - Fast-path direto via `soundfile` (`save_audio`) para `export_story_audio(..., fmt="flac")` e `FileResponse` para `/history/{id}/export-audio?format=flac` quando o arquivo já é `.flac`.
  - Default `format="mp3"` em `/history/{id}/export-audio`, `/stories/{id}/export-audio` e `/scripts/{id}/export-audio`.
  - `tempfile.mkstemp(suffix=f".{fmt}")` corrigido em `backend/routes/history.py`.
- **`m8-voicebox 0.3.3` — Frontend (`storyAudioCache.ts`, `useStoryPlayback.ts`, `AudioPlayer.tsx`, `storyStore.ts`, `StoryTrackEditor.tsx`, `ScriptEditor.tsx`, `ScriptBlockRow.tsx`, `HistoryTable.tsx`, `types.ts`, `client.ts`, `useHistory.ts`):**
  - `storyAudioCache.ts` + `useStoryPlayback.ts` migrados para pool LRU persistente de `HTMLAudioElement` (`MAX_PRELOADED_MEDIA=24`) com `applyPreservesPitch()` (`preservesPitch`, `mozPreservesPitch`, `webkitPreservesPitch`), clock monotônico `performance.now()` e troca de velocidade in-place sem *stutter*.
  - `storyStore.ts`: `followPlayback`, `timelineFocusRequest`, `clipClickEvent`, `notifyClipClicked`, `requestTimelineFocus`.
  - `StoryTrackEditor.tsx`: botão `Maximize2` (`handleZoomFit`), `END_PADDING_PX=24`, marcadores adaptativos (`1s..5m`), botão `Seguir` quando `isCurrentlyPlaying && !followPlayback`, destaque do clipe em reprodução e guarda de movimento de drag (`dragMovedRef`).
  - `ScriptEditor.tsx` & `ScriptBlockRow.tsx`: highlight **`Tocando`** / destaque de foco clicado, auto-scroll com guarda `programmaticScrollUntilRef`, limpeza automática de filtro caso o clipe clicado esteja oculto e menu **Exportar** na ordem `MP3 (padrão) > FLAC > Opus > M4B > WAV`.
  - `HistoryTable.tsx`: menu de download ordenado em `MP3 (padrão) > FLAC > Opus > WAV`.
  - Componentes tradicionais de `/stories` (`StoriesTab.tsx`, `StoryContent.tsx`, `StoryChatItem.tsx`, `StoryList.tsx`) 100% intocados.
- **`media8-engine 1.13.1` (`__init__.py`, `voicebox_api.py`, `voicebox_client.py`, `voicebox_service.py`, `voicebox_mcp.py`):**
  - `VoiceStoryExportRequest.format: Literal["mp3", "flac", "opus", "m4b", "wav"] = "mp3"`.
  - `VoiceGenerateRequest.output_format: Literal["mp3", "flac", "opus", "wav"] = "wav"` (mantendo retrocompatibilidade para pipelines de vídeo).
  - `_AUDIO_MEDIA_TYPES` compartilhado e `open_audio_stream` suportando `mp3`/`flac`/`opus`.
  - Tools MCP `m8_voice_stories` e `m8_voice_scripts` com default `"mp3"`.

## 3. Critérios de Aceite

- [x] Frontend build (`Dockerfile.cuda --target frontend`) aprovado (`dist/assets/index-ctPCs4Zx.js`).
- [x] `71/71` testes backend em dev e `41/41` testes satélite em produção (`m8-voicebox 0.3.3`).
- [x] `14/14` testes `media8-engine 1.13.1` em ambiente limpo (`m8-media8-engine:cuda12.8`).
- [x] Backups + rollback tags `rollback-pre-plano029` e `7/7` satélites saudáveis.
- [x] Validação ao vivo em produção dos 4 formatos (`mp3`, `flac`, `opus`, `wav`) em `/history`, `/scripts` e `POST /v1/voice/scripts/{id}/export`, além dos marcadores no bundle SPA.
