# Documentação do Media8 Engine

| Seção | Conteúdo |
| --- | --- |
| [Arquitetura](architecture.md) | Perfis, resolução da receita, execução e armazenamento |
| [API e MCP](api-and-mcp.md) | Catálogo REST, autenticação e tools MCP |
| [Backlog](backlog.md) | Iniciativas planejadas (Onda 1 `Plano 025` Asset Library/Overlay Profiles, Onda 2 `Plano 024` 3D, `m8-stems`, otimizações de memória/GPU/polling com Onda 1 concluída no `Plano 030` `1.14.0` + Ondas 2–4 `OPT-07`–`OPT-17`) e pendências |
| [Planos](plans/README.md) | Evolução técnica da engine (Planos 004 a 030, incluindo `render_hf`, NVENC, Asset Library/Overlays, pipeline 3D e Onda 1 `Plano 030`) |
| [Implantações](implementations/README.md) | Estudos de caso 007, 009, 010 e 013 e comutação do Plano 008 |
| [Benchmarks do Plano 008](benchmarks/plano-008/README.md) | Validação Blue/Green, RustFS, WebGL e NVENC |
| [Regras de desenvolvimento e deploy](../AGENTS.md) | Fluxo de contribuição e contratos operacionais |
| [Inventário da migração](migracao-documental.md) | Destino dos documentos trazidos do Havenox-PC |
| [Estabilização pós-deploy](implementations/plano-008-estabilizacao-pos-deploy.md) | Renderer Windows, reserva de VRAM e Starter Pack 1.0.1 |
| [Plano 009](implementations/plano-009-gpu-first-download-fhd-paralelo.md) | GPU-first, Full HD e download paralelo |
| [Plano 010](implementations/plano-010-cancelamento-e-ref-profile-serie.md) | Cancelamento por job/lote e ref-profile por série |
| [Plano 011](implementations/plano-011-semver-autoupdate-e-trava-aprovacao.md) | SemVer, atualização do cliente e aprovação de entrega |
| [Plano 012](implementations/plano-012-rea-otimizacao-gpu-e-lote-por-estagio.md) | Medições do REA e processamento por estágio |
| [Plano 013A](implementations/plano-013a-observabilidade-ocr-quente-e-whisperx.md) | Telemetria, OCR quente e janelas do WhisperX |
| [Plano 013B](implementations/plano-013b-checkpoints-diretos-e-renderer.md) | Piloto de checkpoints diretos, workers e extração de vídeo |
| [Plano 014](implementations/plano-014-storage-warm-fiel-e-cas.md) | Storage WARM integral, CAS, restauração e coleta de blobs |
| [Plano 018](implementations/plano-018-remocao-limites-midia-e-resolucao-downloader.md) | Seleção de resolução e ingestão limitada pelo espaço livre |
| [Plano 019](implementations/plano-019-satelite-m8-voicebox.md) | Sétimo satélite `m8-voicebox` (:8795), 49 tools MCP, `Brand-Kit.voice` e reciclagem CUDA (Fase 4B) |
| [Plano 020](implementations/plano-020-m8-voicebox-fila-integrada-e-blindagem-gpu.md) | Fila integrada `m8-voicebox` ↔ `media8-engine`, status `waiting_gpu`, heartbeat `90s`/`25s`, fix `IdleReaper` e blindagem contra leases fantasmas |
| [Plano 021](implementations/plano-021-serializacao-render-hf-4-workers.md) | Serialização do `render_hf` (`SCHEDULER_MAX_RENDER_HF=1` + `PRODUCER_MAX_CONCURRENT_RENDERS=1`) com `4` GPU chunk-workers dedicados e `nvenc_fast=4` |
| [Plano 023](implementations/plano-023-blindagem-nvenc-fallback-libx264.md) | Pré-validação NVENC no boot (`nvencGuardProtocol: 1`), `nvenc-guard.mjs` via `registerHooks`, `HF_REQUIRE_NVENC=true` e telemetria por chunk |
| [Plano 025](implementations/plano-025-biblioteca-central-assets-overlay-profiles.md) | `Asset Library` versionada (`library/assets/`), `Overlay Profiles` combináveis (`popcine_ciclope`), `voice-envelope.json`, skill `character-presenter-25d@1.0.0` e trava aditiva `library-lock.json` (`1.12.0`) |
| [Plano 026](implementations/plano-026-m8-voicebox-historia-estruturada.md) | História Estruturada (`/scripts`) no `m8-voicebox 0.3.0`: chunking PT-BR `25k+` chars, configurações globais/personalizadas, Auto-Ripple atômico, preload `6×`, velocidade na timeline e tool MCP `m8_voice_scripts` (`1.13.0`, `56` tools) |
| [Plano 027](implementations/plano-027-m8-voicebox-escalabilidade-timeline.md) | Playback em `/scripts`, `GET /stories/{id}/peaks` (`47,2 KB` / 80 clipes), `CanvasClipWaveform`, virtualização horizontal, `storyAudioCache` LRU e status de fila fidedigno (`m8-voicebox 0.3.1`) |
| [Plano 028](implementations/plano-028-m8-voicebox-flac-prioridade-purga-e-fonetica.md) | Armazenamento `FLAC` lossless (`-43,2%` medido, WAV transparente via API), fila de prioridade (`PriorityQueue`), auto-purga imediata, fonética pré-TTS (`phonetics.py`) e defaults `100/2/150/250` (`m8-voicebox 0.3.2`) |
| [Plano 029](implementations/plano-029-m8-voicebox-playback-pitch-sync-zoom-e-export-flac-opus.md) | Velocidade sem alterar pitch (`HTMLAudioElement` `preservesPitch`), sincronismo bidirecional Timeline ↔ Roteiro + botão `Seguir`, zoom encaixar na tela e exportação `MP3 > FLAC > Opus > M4B > WAV` (`m8-voicebox 0.3.3` + `media8-engine 1.13.1`) |
| [Plano 030](implementations/plano-030-onda1-observador-gpu-global-e-higiene-conexoes.md) | Onda 1 concluída (`media8-engine 1.14.0` + `media8-dashboard 1.1.0` + 4 satélites GPU): observador global de GPU em `media8-observer:8791` (zero `nvidia-smi`), ticks `100ms`–`1min`, 3 camadas NVML, `SatelliteProber` cacheado, fechamento imediato SQLite (`delta_fd=0`, `+0,02 MB`) e `GET /v1/projects` default `tier="hot"` com clientes S3 fechados |
| [Plano 031](implementations/plano-031-m8-voicebox-split-pane-player-autogap-e-modo-foco.md) | Timeline docked split-pane + barra compacta Spotify (`~52px`), Play/Pause no card + edição via Lápis/duplo clique, highlight persistente **`Na agulha`**, **Auto-Gap** no recorte/exclusão e **Modo Foco cooperativo** (`/focus/*` + `/settings/gpu` liberado na Web) (`m8-voicebox 0.4.0`) |
