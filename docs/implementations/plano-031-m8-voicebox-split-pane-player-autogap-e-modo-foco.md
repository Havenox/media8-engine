# Estudo de Caso — Plano 031: Split-Pane Timeline, Barra Spotify, UX de Blocos, Auto-Gap e Modo Foco Cooperativo (`m8-voicebox 0.4.0`)

- **Data:** 2026-12-26 (BRT)
- **Versão publicada:** **`m8-voicebox 0.4.0`** (`fc848e69`, anterior `a7180fa4` `0.3.4`)
- **Plano de referência:** [Plano 031](../plans/031-m8-voicebox-split-pane-player-autogap-e-modo-foco.md)
- **Impacto em outros serviços:** Zero (`media8-engine 1.14.0` e `hf-renderer` com render ativo `render:games8-project-tw-devlog` permaneceram intactos durante todo o deploy).

---

## 1. Resumo Executivo

Corrigidos de forma integrada a usabilidade da tela **História Estruturada (`/scripts`)** e o gerenciamento cooperativo de VRAM na RTX 5070:

1. **Split-Pane docked + Barra Spotify (`~52px`) + scroll contido:** `StoryTrackEditor` deixou de usar `fixed bottom-0` em `/scripts`, eliminando a sobreposição sobre a sidebar e os balões inferiores; `scrollIntoView()` foi substituído por `scrollBlockIntoContainer()` dentro de `listScrollRef`. A timeline recolhe para uma barra compacta estilo Spotify (com scrub, Play/Pause/Stop, bloco ativo, velocidade, `Seguir`, `Auto-Gap` e botão expandir) e limita altura expandida a `45%vh` (arrastar abaixo de `90px` recolhe automaticamente).
2. **Play/Pause direto no card + edição por Lápis / clique duplo:** clicar em qualquer área neutra do bloco alterna Play/Pause no ponto atual (sem reiniciar do início); controles interativos usam `data-no-block-play="true"`. A edição de texto acontece via ícone **`Pencil`** ou **clique duplo**.
3. **Highlight persistente sob a agulha:** o bloco sob `currentTimeMs` permanece destacado mesmo pausado ou em `t=0` (`Tocando` quando reproduzindo, `Na agulha` quando pausado).
4. **Auto-Gap no recorte manual e na exclusão:** aplicado tanto em `PUT /stories/{id}/items/{item_id}/trim` quanto em `DELETE /stories/{id}/items/{item_id}?auto_gap=...&gap_ms=...`, configurável globalmente (`/settings/structured-stories`), por roteiro (`ScriptSettingsPopover`) e via toggle rápido `Auto-Gap` na timeline.
5. **Modo Foco Cooperativo (`m8_satellite/focus_mode.py` + `/settings/gpu`):** mantém o modelo selecionado na VRAM por até **`30 min`** sem gerações; desliga automaticamente ao fechar a última aba (`sendBeacon` + TTL de heartbeat `45s`) ou ao expirar o tempo sem geração (heartbeats **não** reiniciam o relógio). Em `/settings/gpu` (liberado para Web/Docker, com downloads desktop guardados por `isTauri`), o usuário ajusta timeout, modelo padrão, `auto-rest`, auto-desligamento e preempção cooperativa. Quando outro serviço da `media8-engine` precisa da placa e o Modo Foco está ocioso (`not has_gpu_work` e `queue_depth == 0`), a VRAM é cedida com status **`Foco em espera (GPU em uso por <serviço>)`** (inclusive em `/internal/drain` externo) e reaquece na próxima geração.

---

## 2. Revisões e Ajustes Pré-Deploy

Durante a revisão do código antes do cutover foram aplicados 3 ajustes críticos:

1. **Renumeração `030` → `031`:** evitou colisão com o `Plano 030` (Onda 1 Observador Global de GPU).
2. **Sincronização de preempção em `/internal/drain` (`health_ext.py`):** quando a `media8-engine` drena o satélite externamente (ex.: `reason=preempt_for_hf-renderer`), o estado do Modo Foco transiciona imediatamente para `preempted` (`preempted_by="hf-renderer"`).
3. **Persistência do modelo no `FocusModeControl.tsx` com Modo Foco desligado:** selecionar um modelo no popover agora chama `PUT /focus/settings` (`default_model_name`) quando desligado, refletindo imediatamente antes mesmo de ativar o toggle.

---

## 3. Evidências de Build, Testes e Cutover

| Etapa | Resultado |
| :--- | :--- |
| **TypeScript (`tsc --noEmit`)** | `APP_TSC_EXIT=0` · `WEB_TSC_EXIT=0` |
| **Build Vite (produção)** | `3710` módulos · `dist/assets/index-BWJaaV6f.js` (`4,93 s`) |
| **Pytest pré-deploy** | **`74 passed, 0 failed`** (`38,50 s`), incluindo `test_plano031_autogap_and_focus.py` (`3/3`) |
| **Arquivos legados `/stories`** | `StoriesTab.tsx`, `StoryContent.tsx`, `StoryChatItem.tsx`, `StoryList.tsx` **100% intocados** |
| **Commit & Push (`m8-voicebox`)** | `fc848e69` (`31 files changed, 2630 insertions(+), 129 deletions(-)`) |
| **Gate de ociosidade (`:8795`)** | 2 checagens (`10 s`): `queue_depth=0`, `active_gpu_calls=0`, `pending_gpu_calls=0`, `loaded_models=[]` |
| **Backup pré-cutover** | `C:\Users\Havenox\backups\media8\plano-031-20261226-073707` (`.env.bak`, `voicebox.db.bak` online via `sqlite3.backup`, `prod-voicebox-head.txt`, `sha256.txt`) |
| **Tag de rollback** | `m8-voicebox:rollback-pre-plano031` (`a7180fa4`) |
| **Deploy** | `git pull --ff-only && docker compose up -d --build` em `C:\Users\Havenox\aplicacoes\m8-voicebox` (`23 s`) |

### Verificação ao Vivo Pós-Deploy

- `GET http://localhost:8795/health`: HTTP `200`, `m8_satellite_version: "0.4.0"`, `status: "healthy"`, `focus_mode.state: "off"`, `loaded_models: []`, `worker_active: false`.
- `docker exec m8-voicebox pytest -v m8_satellite/tests`: **`44 passed, 0 failed`** (`30,37 s`).
- Smoke ao vivo das rotas `/focus/*` (usando `kokoro` CPU-only para **zero** contenção com o `hf-renderer` ativo na RTX 5070):
  - `GET / PUT /focus/settings` round-trip (`restored_timeout=30`) OK.
  - `POST /focus/enable` (`kokoro`, `verify-tab`) → `enabled=True`, `state=warming`, `clients=1`.
  - `POST /focus/heartbeat` → `enabled=True`, `clients=1`.
  - `POST /focus/release` (`Content-Type: text/plain` simulando `sendBeacon`) → `enabled=False`, `state=off`, `clients=0`.
  - `POST /focus/disable` cleanup OK.
- Marcadores no bundle SPA servido em `:8795`: `Modo Foco`, `Auto-Gap`, `Na agulha`, `Expandir timeline` — **4/4 presentes**.
- Integridade dos roteiros reais (`GET /scripts`): **7/7 intactos** (`mmo games8-2` `13/13`, `mmo havenox` `107/107`, `mmo1` `215/215`, `mixer8` `282/282`, `Parecer tecnico` `151/151`, `Parecer-gamedev` `155/155`, `Código da IA` `125/125`).
- `GET http://localhost:8780/v1/satellites`: **`7/7` satélites `reachable: true`, HTTP `200`** (`bgremover`, `whisperx`, `rea_video`, `hf_studio`, `hf_renderer`, `downloader`, `voicebox`).

---

## 4. Procedimento de Rollback

Se necessário reverter apenas o `m8-voicebox`:

```powershell
Push-Location C:\Users\Havenox\aplicacoes\m8-voicebox
docker tag m8-voicebox:rollback-pre-plano031 m8-voicebox:cuda12.8
git checkout a7180fa49a54de26d6651b0f0d4d86c3ba396833
docker compose up -d --no-build --force-recreate m8-voicebox
Pop-Location
```

*(Backup do banco e `.env` disponível em `C:\Users\Havenox\backups\media8\plano-031-20261226-073707`.)*
