# Backlog — Media8 Engine

Registro oficial de iniciativas planejadas, evoluções arquiteturais e pendências técnicas da `media8-engine` que ainda não entraram em execução.

- **Versão atual da engine em produção:** `1.13.0` ([`__init__.py`](../src/media8_engine/__init__.py))
- **Última atualização:** `2026-12-19`

---

## Convenções

| Campo | Valores | Significado |
| :--- | :--- | :--- |
| **Status** | `Backlog` | Especificado e aguardando priorização para iniciar |
| | `Planejado` | Aprovado ou em coordenação multi-repositório para próxima janela |
| | `Em progresso` | Em desenvolvimento ativo em `G:\DEV\Media8\media8-engine` |
| | `Bloqueado` | Aguardando dependência externa, decisão editorial ou pré-requisito |
| | `Concluído` | Implantado, validado e encerrado com estudo de caso em [`implementations/`](implementations/README.md) |
| **Prioridade** | `P0` | Crítico / corretivo imediato |
| | `P1` | Alto impacto / próxima onda recomendada |
| | `P2` | Médio impacto / evolutivo |
| | `P3` | Oportunidade / decisão opcional |

### Contrato Obrigatório de Reversibilidade em Produção
1. **Zero quebra de `Resolved(Closed)`:** [`editorial_schema.py`](../src/media8_engine/editorial_schema.py#L236-L256) usa `extra="forbid"` em `recipe/resolved-config.json`. Novos locks de biblioteca/overlay devem usar o sidecar aditivo `recipe/library-lock.json` para que um rollback para `1.11.2` não quebre projetos existentes.
2. **Armazenamento aditivo + Kill-switches:** toda nova fase dos Planos `025` e `024` mantém legados intactos, introduz feature flag própria no `.env` (~5 s) e exige snapshot pré-deploy (tag Docker `rollback-pre-planoXXX` + backup SHA-256 de `.env` e `engine_jobs.db`, rollback completo em ~25 s).
3. **Promoção e encerramento:** seguir [`AGENTS.md`](../AGENTS.md) (SemVer, deploy `--ff-only`, estudo de caso em `docs/implementations/` e registro de host em `G:\DEV\Havenox-PC\`).

---

## Iniciativas Planejadas (Backlog Ativo)

### Onda 1 — Fundação Multi-Cliente e Perfis Combináveis (`Plano 025`)

| ID | Prioridade | Status | SemVer | Iniciativa | Pré-requisitos | Plano Canônico |
| :--- | :---: | :--- | :---: | :--- | :--- | :--- |
| **025** | `P1` | Concluído (`1.12.0`) | `MINOR` | **Biblioteca Central de Assets, Overlay Profiles e Voice Envelope** *(Plano Mestre / ADRs)* · [Estudo de Caso](implementations/plano-025-biblioteca-central-assets-overlay-profiles.md) | Nenhum | [Plano 025](plans/025-biblioteca-central-assets-overlay-profiles-e-voice-envelope.md) |
| **025.A** | `P1` | Concluído (`1.12.0`) | `MINOR` | **Fase 1 — `Asset Library` Central:** dados puros versionados (`library/assets/`), promoção `from_project`, materialização SHA-256 e `library-lock.json` | Nenhum | [Plano 025.A](plans/025.A-asset-library-central-versionada-e-promocao.md) |
| **025.B** | `P1` | Concluído (`1.12.0`) | `MINOR` | **Fase 2 — `Overlay Profiles` Combináveis:** camada aditiva `overlay_profiles: [0..N]`, precedência não-destrutiva e descoberta por `aliases` (`popcine_ciclope`) | `025.A` | [Plano 025.B](plans/025.B-overlay-profiles-combinaveis-e-aliases.md) |
| **025.C** | `P1` | Concluído (`1.12.0`) | `MINOR` | **Fase 3 — `Voice Envelope` + `character-presenter-25d@1.0.0` + Piloto Real:** extração `voice-envelope.json`, runtime 2.5D offline e publicação `ciclope-professor@1.0.0` | `025.A` + `025.B` | [Plano 025.C](plans/025.C-voice-envelope-e-character-presenter-25d.md) |

### Onda 2 — Pipeline de Modelos 3D `.glb` e `sculta` (`Plano 024`)

| ID | Prioridade | Status | SemVer | Iniciativa | Pré-requisitos | Plano Canônico |
| :--- | :---: | :--- | :---: | :--- | :--- | :--- |
| **024** | `P1` | Backlog | `MINOR` | **Pipeline de Modelos 3D (`.glb`), Portaria 3D e Gerador Procedural `sculta`** *(Plano Mestre / ADRs)* | WebGL RTX + NVENC ([Plano 008](benchmarks/plano-008/README.md), [Plano 023](plans/023-blindagem-nvenc-fallback-libx264.md)) + `Plano 025` | [Plano 024](plans/024-pipeline-modelos-3d-glb-e-sculta.md) |
| **024.A** | `P1` | Backlog | `MINOR` | **Fase 1 — Suporte Nativo a `.glb`:** loaders Three.js r186 offline no `skill_registry`, `threejs-gltf-stage@1.0.0`, `model-3d@1.0.0` (com `Asset Library` e `voice-envelope`) | `025.A` *(e `025.C` p/ lip-sync 3D)* | [Plano 024.A](plans/024.A-suporte-nativo-glb-skill-registry-e-motion-module.md) |
| **024.B** | `P1` | Backlog | `MINOR` | **Fase 2 — Portaria de Mídia 3D e Catálogo:** `model3d_probe.py`, `kind="model3d"`, MIME `model/gltf-binary`, contact sheet 3D e compressão 4K → 2K WebP + Meshopt/Draco (projetos + `Asset Library`) | `024.A` + `025.A` | [Plano 024.B](plans/024.B-portaria-midia-3d-catalogo-e-otimizacao-glb.md) |
| **024.C** | `P2` | Backlog | `MINOR` | **Fase 3 — Integração `sculta`:** binário estático Rust (`~1,3–1,7 MB`, zero GPU) para *hard-surface* procedural (`text3d`, badges, mockups) com promoção p/ `Asset Library` | `024.A` *(e recomendável `024.B` / `025.A`)* | [Plano 024.C](plans/024.C-integracao-sculta-gerador-procedural-3d.md) |

### Outras Iniciativas Multi-Repositório

| ID | Prioridade | Status | SemVer | Iniciativa | Pré-requisitos | Plano Canônico |
| :--- | :---: | :--- | :---: | :--- | :--- | :--- |
| **022.B–D** | `P1` / `P2` | Planejado | `MINOR` | **Integração do satélite `m8-stems` (`1.12.0`):** 8º satélite, `ResidentGpuLane`, rotas `/v1/stems/*`, +2 tools MCP (`51` no total) e backend opcional Meta SAM-Audio Lite | `022.A` (`m8-stems` standalone em `:8796`) | [Plano 022](plans/022-satelite-m8-stems.md) |
| **VB-001** | `P1` | Concluído (`1.13.0` / `m8-voicebox 0.3.0`) · [Estudo de Caso](implementations/plano-026-m8-voicebox-historia-estruturada.md) | `MINOR` | **História Estruturada no `m8-voicebox` (`/scripts`):** menu lateral próprio sem alterar `/stories`, chunking PT-BR de roteiros `25k+` chars (gate `min_chars`, 2–3 frases, zero corte no meio, LLM opcional), troca de voz por avatar/em lote, fila server-side, Auto-Ripple e API/MCP (`m8_voice_scripts`) | `m8-voicebox 0.2.0` (Plano 020) | [Plano 026](plans/026-m8-voicebox-historia-estruturada-e-chunking-roteiro.md) · [`m8-voicebox` Backlog (`VB-001`)](../../m8-voicebox/docs/BACKLOG.md#vb-001--roteiro-em-lote-nas-histórias-script-to-story-chunker--pré-render-seleção-de-vozes-e-fila-sequencial) |

---

## Melhorias Técnicas e Pendências Conhecidas

| Origem | Prioridade | Status | Item | Contexto e Critério de Desbloqueio |
| :--- | :---: | :--- | :--- | :--- |
| [Incidente 2026-12-17](incidents/2026-12-17-cancelamento-fantasma-render-hf.md) | `P0` | Backlog | **Fix cancelamento real SSE (`clients.py`) + árvore Windows (`hf-renderer`) + bloqueio de fallback silencioso** | [`clients.py#L625-L631`](../src/media8_engine/clients.py#L625-L631) faz `await asyncio.shield(task)` em `except asyncio.CancelledError` sem chamar `task.cancel()`, mantendo `/render/stream`, workers e `gpu_lock` presos até `1800 s`; revisar também [`qa_gate.py#L106-L110`](../src/media8_engine/qa_gate.py#L106-L110), propagar o erro real do `HTTP 422` em `capture_checkpoints_via_hf`, bloquear fallback silencioso para `full_draft` em vídeos longos (`> 300 s`) e validar kill da árvore Windows (`entrypoint.mjs`). |
| [Incidente 2026-12-17](incidents/2026-12-17-cancelamento-fantasma-render-hf.md) | `P1` | Backlog | **Suporte estrutural a vídeos longos (20–60 min): modo *audio-only*, extração escalável e QA `portao.py` em blocos/dedup** | Remover `<video id="cam">` artificial em composições 100% gráficas ([`scene_builder.py#L654-L662`](../src/media8_engine/scene_builder.py#L654-L662)); otimizar extração e cache entre chunk-workers; deduplicar frames estáticos no `RapidOCR` + unificar passadas FFmpeg no `portao.py` com timeout dinâmico/heartbeat; adicionar telemetria de subfases (`video_extract`) e preflight para vídeos de até 60 min (`2.002 s` no `ai-x-3d` como critério de aceite). |
| [Plano 023 §3.1](plans/023-blindagem-nvenc-fallback-libx264.md) | `P3` | Backlog | **Alinhamento `quality="delivery"` vs `ENCODER_PRESETS`** | `clients.py` envia `quality="delivery"`, que cai no default `-cq 23` em vez de `standard` (`-cq 18`) em `@hyperframes/engine`. Alterar exige decisão editorial explícita sobre bitrate e tamanho final dos MP4s. |
| [Benchmarks do Plano 008](benchmarks/plano-008/README.md) | `P2` | Backlog | **Calibração fina de VRAM/RAM `webgl-heavy` no renderer Windows** | Ensaio completo mediu delta de `2.764 MiB` VRAM e `5.724,7 MiB` RSS na árvore nativa Windows. Calibrar reserva inicial (`3.500 MB` VRAM / `6.144 MiB` RAM) e validar métrica de admissão contra memória do host Windows em conjunto com o `Plano 024.A`/`024.B`. |

---

## Sequência Recomendada de Execução (Onda 1 → Onda 2)

```mermaid
flowchart LR
    subgraph Onda1["Onda 1 · Fundação (Plano 025)"]
        P25A["025.A<br/>Asset Library"] --> P25B["025.B<br/>Overlay Profiles"] --> P25C["025.C<br/>Voice Envelope + Ciclope"]
    end
    subgraph Onda2["Onda 2 · Modelos 3D (Plano 024)"]
        P24A["024.A<br/>GLB + model-3d@1.0.0"] --> P24B["024.B<br/>Portaria 3D 4K→2K"]
        P24A --> P24C["024.C<br/>Sculta Hard-Surface"]
        P24B -. "Otimiza e cataloga" .-> P24C
    end
    P25A --> P24A
    P25C -. "Lip-sync 3D" .-> P24A
```
