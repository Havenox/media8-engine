# Plano 031 — Split-Pane Timeline, Barra Spotify, UX de Blocos, Auto-Gap e Modo Foco Cooperativo (`m8-voicebox 0.4.0`)

- **Status:** Concluído e em produção (`m8-voicebox 0.4.0` · commit `fc848e69` · 2026-12-26)
- **Escopo:** Satélite **`m8-voicebox`** (`:8795`) — sem alterações de código em `media8-engine`, `hf-renderer` ou na UI legada de `/stories` (`StoriesTab.tsx`, `StoryContent.tsx`, `StoryChatItem.tsx`, `StoryList.tsx`).
- **Nota de numeração:** Renumerado de `030` → **`031`** porque `030` já estava ocupado pelo [Plano 030 — Onda 1: Observador Global de GPU e Higiene de Conexões](030-onda1-observador-gpu-global-e-higiene-conexoes.md).

---

## 1. Problemas Diagnosticados

1. **Timeline sobreposta aos balões e rolagem errática (`/scripts`):** `StoryTrackEditor` usava `fixed bottom-0 left-0 right-0 z-50`, cobrindo a sidebar e os balões inferiores da História Estruturada. Além disso, `el.scrollIntoView({ block: 'center' })` deslocava ancestrais externos e fazia a página "sumir" para cima ou para baixo.
2. **Play/Pause e edição de texto confusos em cada bloco:** clicar no texto abria edição imediatamente e clicar em *Play* novamente reiniciava do início do bloco em vez de pausar no lugar.
3. **Perda de contexto quando pausado:** o highlight do bloco só existia enquanto `isPlaying === true`. Ao pausar ou no intervalo entre clipes, não ficava claro qual balão estava sob a agulha.
4. **Ausência de modo compacto na timeline:** não havia opção para recolher a timeline para uma barra de reprodução compacta no rodapé estilo Spotify.
5. **Ausência de Auto-Gap no recorte/exclusão manual:** ao aparar manualmente ou excluir um clipe da timeline, o espaço remanescente precisava ser ajustado à mão.
6. **Falta de Modo Foco cooperativo para sessões interativas de GPU:** durante revisão e re-geração contínua, o `idle_reaper` descarregava o modelo após `45s`, gerando recargas repetidas. Por outro lado, manter VRAM travada permanentemente prejudicaria outros serviços da `media8-engine`.

---

## 2. Decisões Aprovadas

- **Edição de texto:** botão dedicado de **Lápis (`Pencil`)** + **clique duplo no texto**; clique simples em qualquer parte do card alterna Play/Pause (ignorando botões, checkboxes, avatares e controles interativos).
- **Auto-Gap:** opcional e ativo por padrão (`auto_gap_on_trim=true`), aplicado tanto no **recorte manual** (`trim`) quanto na **exclusão de clipe** (`delete`) usando `default_gap_ms` / `pause_after_ms` configurados.
- **Modo Foco cooperativo seguro:** mantém o modelo selecionado aquecido na RTX 5070 por até **`30 min`** (configurável `5–60 min` na UI / `5–120 min` na API) sem gerações.
  - Desliga automaticamente ao fechar a última aba do navegador (`sendBeacon` + TTL de heartbeat `45s`).
  - Heartbeats de presença **nunca** reiniciam o relógio de inatividade de geração.
  - **Regra pétrea de preempção:** cede VRAM cooperativamente **apenas quando ocioso** (`not has_gpu_work` e `queue_depth == 0`), exibindo **`Foco em espera`**, e reaquece na próxima geração. **Nunca corta uma geração ativa nem uma fila em andamento.**

---

## 3. Checklist de Execução

### Fase 1 — Backend Auto-Gap
- [x] Colunas `auto_gap_on_trim` e `default_timeline_collapsed` em `structured_story_settings` + `auto_gap_on_trim` anulável em `structured_scripts` (`db.py`, `schemas.py`, `service.py`).
- [x] Parâmetros opcionais `auto_gap` e `gap_ms` em `StoryItemTrim` (`backend/models.py`) e `DELETE /stories/{id}/items/{item_id}` (`backend/routes/stories.py`).
- [x] `_repack_track_items()` e `_apply_auto_gap_after_edit()` aplicados **somente** em `remove_item_from_story()` e `trim_story_item()` (`backend/services/stories.py`), limpando `story_item_id = NULL, status = 'draft'` no bloco excluído antes do repack.

### Fase 2 — Backend Modo Foco Cooperativo
- [x] Novo módulo `m8_satellite/focus_mode.py` (SQLite `m8_focus_settings` + `m8_focus_state`) com rotas `/focus/{status,settings,enable,disable,heartbeat,release}` (aceita body bruto de `sendBeacon`).
- [x] Integração com `gpu_coordinator.py`, `idle_reaper.py`, `health_ext.py` (incluindo sincronização de `preempted_by` em `/internal/drain` externo) e `app.py`.
- [x] Bump `M8_SATELLITE_VERSION = "0.4.0"`.

### Fase 3 — Frontend Split-Pane, UX de Blocos, Auto-Gap e `/settings/gpu`
- [x] Tipos (`types.ts`), métodos API (`client.ts`), invalidações `['structured-scripts']` (`useStories.ts`), estado (`storyStore.ts`), hooks (`useFocusMode.ts`) e componente `FocusModeControl.tsx` (persistindo `default_model_name` quando desligado).
- [x] `AppFrame.tsx` monta `useFocusModeLifecycle()` e restringe overlay fixo apenas a `/stories`.
- [x] `StructuredStoriesTab.tsx` em flex split-pane com `<StoryTrackEditor layoutMode="docked" />`.
- [x] `StoryTrackEditor.tsx` com modo docked (limite `45%vh`, snap colapso `< 90px`), **barra compacta Spotify (`~52px`)** com scrub/velocidade/`Seguir`/`Auto-Gap`/expandir e envio de `auto_gap`+`gap_ms` em trim/delete.
- [x] `ScriptEditor.tsx` com `scrollBlockIntoContainer()` contido, `playheadBlockId` persistente mesmo pausado/em `t=0`, `handleBlockTogglePlay` inteligente e `<FocusModeControl />` no cabeçalho.
- [x] `ScriptBlockRow.tsx` com clique no card para Play/Pause, `data-no-block-play="true"`, botão `Pencil` + clique duplo para editar e badges **`Tocando`** / **`Na agulha`** + ícone `Pause`.
- [x] `ScriptSettingsPopover.tsx`, `StructuredStoriesSettingsPage.tsx`, `ServerTab.tsx`, `Sidebar.tsx` e `GpuPage.tsx` (liberando `/settings/gpu` em Web/Docker e isolando downloads desktop com `platform.metadata.isTauri`).
- [x] Arquivos legados de `/stories` (`StoriesTab.tsx`, `StoryContent.tsx`, `StoryChatItem.tsx`, `StoryList.tsx`) 100% preservados.

### Fase 4 — Testes, Deploy Seguro e Aceite
- [x] Suíte `m8_satellite/tests/test_plano031_autogap_and_focus.py` criada e validada.
- [x] TypeScript `tsc --noEmit` (`app` e `web` = exit `0`) + build Vite + `pytest` (`74 passed` pré-deploy, `44 passed` em `m8_satellite/tests` dentro do container vivo).
- [x] Commit `fc848e69` enviado para `origin/main` de `m8-voicebox`.
- [x] Backup verificado (`C:\Users\Havenox\backups\media8\plano-031-20261226-073707`) + tag `m8-voicebox:rollback-pre-plano031`.
- [x] Deploy exclusivo de `m8-voicebox` (sem tocar `media8-engine` nem `hf-renderer` em render ativo).
- [x] Validação ao vivo (`:8795/health` `0.4.0`, round-trip `/focus/*`, 4 marcadores na SPA, 7/7 roteiros reais intactos, `7/7` satélites `200 OK` após recycle).
- [x] Documentação canônica e registro operacional fechados.

---

## 4. Referências

- [Estudo de Caso 031](../implementations/plano-031-m8-voicebox-split-pane-player-autogap-e-modo-foco.md)
- [Plano 029 — Pitch Preservado, Sync, Zoom Fit e Exportação](029-m8-voicebox-playback-pitch-sync-zoom-e-export-flac-opus.md)
- [Plano 030 — Onda 1: Observador Global de GPU](030-onda1-observador-gpu-global-e-higiene-conexoes.md)
