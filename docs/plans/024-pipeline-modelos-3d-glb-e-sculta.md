# Plano 024 — Pipeline de Modelos 3D (`.glb`), Portaria 3D e Gerador Procedural `sculta`

- **Status:** Backlog (`Planejado — Onda 2, após a fundação do Plano 025`)
- **Data:** `2026-12-16`
- **Backlog & Fundação:** [`docs/backlog.md`](../backlog.md) · [Plano 025 — Asset Library, Overlay Profiles e Voice Envelope](025-biblioteca-central-assets-overlay-profiles-e-voice-envelope.md)
- **Base da engine:** `media8-engine 1.11.2` · `HyperFrames 0.10.21` · `Three.js r186` · `hf-renderer` Windows nativo (`:9847`, RTX 5070 12 GB, `1×4` chunk-workers)
- **Subplanos executáveis:**
  - **Fase 1 (`024.A`):** [Suporte Nativo a `.glb` no `skill_registry`, Skill `threejs-gltf-stage@1.0.0` e Motion Module `model-3d@1.0.0`](024.A-suporte-nativo-glb-skill-registry-e-motion-module.md)
  - **Fase 2 (`024.B`):** [Portaria de Mídia 3D, Catálogo e Otimização Automática de `.glb`](024.B-portaria-midia-3d-catalogo-e-otimizacao-glb.md)
  - **Fase 3 (`024.C`):** [Integração do `sculta` como Gerador Procedural *Hard-Surface*](024.C-integracao-sculta-gerador-procedural-3d.md)

---

## 1. Contexto e Diagnóstico do Estado Atual

Uma auditoria técnica da `media8-engine` (`1.11.2`), do `hf-studio` / `hf-renderer` e do repositório [`G:\DEV\3D\sculta`](file:///G:/DEV/3D/sculta/README.md) confirmou que a infraestrutura pesada de GPU para WebGL já opera em produção, mas a engine **não está pronta hoje para ingerir, catalogar, otimizar e compor modelos 3D externos** (`.glb` / `.fbx` oriundos do Tripo 3D, Blender ou geradores procedurais).

### 1.1 O que já está pronto e validado em produção
1. **Renderização WebGL em hardware (RTX 5070 + NVENC):** validada nos [Benchmarks do Plano 008](../benchmarks/plano-008/README.md) (**8,17× mais rápida** no renderer nativo Windows `:9847` do que no container Linux software), com blindagem NVENC ativa pelo [Plano 023](023-blindagem-nvenc-fallback-libx264.md).
2. **Orçamento e exclusividade de GPU (`webgl-heavy`):** [`config.py`](../../src/media8_engine/config.py) e `ResourceScheduler` já aplicam reserva extra (`SCHEDULER_WEBGL_EXTRA_VRAM_MB=1500`, `SCHEDULER_WEBGL_EXTRA_RAM_MB=2048`, `SCHEDULER_WEBGL_TIMEOUT_SEC=3600`) e serialização `SCHEDULER_MAX_RENDER_HF=1` ([Plano 021](021-serializacao-render-hf-4-workers.md)).
3. **Three.js r186 offline no `Skill Registry`:** [`skill_registry.py`](../../src/media8_engine/skill_registry.py) já fixa os hashes SHA-256 de `three.core.js` e `three.module.js` na skill curada `threejs-scene-motion@1.0.1` (`render_profile: "webgl-heavy"`).
4. **Checkpoints diretos para WebGL:** [`checkpoint_plan.py`](../../src/media8_engine/checkpoint_plan.py) já aplica preroll de `2,0 s` (`threejs_or_webgl`) em cenas WebGL.
5. **Persistência segura de `.glb`:** [`media_portaria.py`](../../src/media8_engine/media_portaria.py) faz `pass_through` quando o `ffprobe` falha em arquivos que não são vídeo/imagem/áudio, e [`composition.py`](../../src/media8_engine/composition.py) inclui automaticamente qualquer arquivo dentro de `hf/` no `composition_hash` e no tiering S3 WARM v2.

### 1.2 Os 5 gargalos identificados na auditoria
| # | Gargalo | Local no código | Consequência prática hoje |
| :-: | :--- | :--- | :--- |
| **1** | **Ausência de loaders Three.js offline** | [`skill_registry.py`](../../src/media8_engine/skill_registry.py) (`VENDOR`) | Só existem `three.core.js` e `three.module.js`. Faltam `GLTFLoader.js`, `DRACOLoader.js`, `draco_decoder.wasm`, `meshopt_decoder` e `RoomEnvironment.js`. |
| **2** | **Trava de `BANNED` regex, extensões e CSP** | [`skill_registry.py`](../../src/media8_engine/skill_registry.py) (`BANNED`, `CSP`, `validate()`) | `runtime_files` não aceita `.glb`/`.wasm`, e o verificador bloqueia `fetch`/`Worker` mesmo para loaders locais offline, além da CSP usar `connect-src 'none'; worker-src 'none'`. |
| **3** | **Falta de Motion Module 3D e contrato `buildReady`** | [`motion_modules.py`](../../src/media8_engine/motion_modules.py) e [`scene_templates.py`](../../src/media8_engine/scene_templates.py) | Não há primitiva declarativa (`model-3d@1.0.0`) nem padronização de `window.__hf.buildReady`, `AnimationMixer.setTime(t)` determinístico ou fundo transparente para ocluir com recortes `bgremover`. |
| **4** | **Catálogo, MIME e contact sheet cegos para 3D** | [`asset_curator.py`](../../src/media8_engine/asset_curator.py) e [`transfer.py`](../../src/media8_engine/transfer.py) | `.glb` não entra em `assets_catalog.json` (`kind="other"`), não gera card no contact sheet e não retorna MIME `model/gltf-binary` explícito em `/download`. |
| **5** | **Risco de VRAM com `.glb` 4K em `1×4` workers** | [`media_portaria.py`](../../src/media8_engine/media_portaria.py) + `hf-renderer` (`4` chunk-workers) | Um `.glb` 4K bruto exportado do Tripo 3D é carregado **4× simultaneamente** na GPU/RAM durante o render paralelo, arriscando estourar o budget de `9500 MB` VRAM da RTX 5070. |

---

## 2. Decisões Arquiteturais (ADRs do Pipeline 3D)

### ADR-024.1 — `.glb` (glTF 2.0 binário) é o único formato de runtime 3D na Media8
- **Decisão:** A `media8-engine` e o `hf-renderer` adotam **exclusivamente `.glb`** (glTF 2.0 binário autocontido) para composição em vídeo. Formatos `.fbx`, `.blend` e `.obj` **não** devem ser carregados no Three.js em tempo de render.
- **Justificativa técnica:**
  1. **Autocontido:** geometria, UVs, normais, mapas PBR, esqueleto e animações residem em um único blob binário — eliminando quebra de caminhos externos no `composition_hash`, upload LAN e WARM v2.
  2. **Alinhado à GPU / WebGL:** buffers glTF mapeiam diretamente para WebGL/Three.js (`MeshStandardMaterial`, PBR Metallic-Roughness 1:1 com *Principled BSDF* do Blender e Tripo 3D), sem tradução pesada e inconsistente como ocorre no `FBXLoader`.
  3. **Compressão nativa:** suporta Meshopt / Draco na malha e WebP / KTX2 nas texturas dentro do próprio `.glb`.

### ADR-024.2 — Pipeline "Melhor dos 2 Mundos" (Master vs. Delivery para Games e Vídeo)
Para reaproveitar ativos entre **desenvolvimento de jogos** (Unreal Engine, Unity, Godot) e **edições de vídeo na Media8**, o fluxo separa a **fonte de autoria (Master)** dos **derivados de runtime (Delivery)**:

```mermaid
flowchart TD
    T["Tripo 3D (Geração Inicial)"]
    T -->|"Props / Arquitetura / Objetos<br/>Exportar GLB 4K"| B["Blender (Master .blend)<br/>Retopologia, pivô na base, NLA, PBR"]
    T -->|"Personagens p/ Mixamo<br/>Exportar FBX (preset Mixamo) 4K"| M["Mixamo (Rig & Animações)"] --> B

    B -->|"Godot / Props UE5 & Unity"| G1["Export Games: GLB (2K–4K)"]
    B -->|"Personagens Rigged UE5 / Unity"| G2["Export Games: FBX"]
    B -->|"Media8 Engine (Entrega WebGL)"| M8["Export Delivery: GLB Otimizado<br/>1K–2K WebP · ≤100k tris · Meshopt/Draco"]

    S["Sculta (G:\DEV\3D\sculta)<br/>Hard-Surface Procedural (Rust, Zero GPU)"] -->|"text3d, badges, engrenagens, placas"| M8
```

### ADR-024.3 — Fronteira Rígida do `sculta` (`G:\DEV\3D\sculta`)
Auditoria direta de [`sculta/docs/reference/language-and-formats.md`](file:///G:/DEV/3D/sculta/docs/reference/language-and-formats.md#L170-L200) e [`sculta/ROADMAP.md`](file:///G:/DEV/3D/sculta/ROADMAP.md):
- **Onde o `sculta` é excelente:** modelagem paramétrica *hard-surface* por agente de IA (`text3d`, moedas, troféus, engrenagens, caixas/mockups, diagramas 3D, vistas explodidas) e preview PNG transparente em ~3 ms usando **0 GPU** (~1,3–1,7 MB nativo, ~6–14 MB RAM).
- **Onde o `sculta` é PROIBIDO:** otimizar, decimar ou converter modelos orgânicos do Tripo 3D ou personagens do Blender. No round-trip `.glb`, o `sculta` **descarta** `normalMap`, `metallicRoughnessMap`, `occlusionMap`, skinning (`JOINTS_0`/`WEIGHTS_0`), morph targets e animações, não lê `.fbx` e limita imports a 32 MB / 200.000 faces.
- **Ferramenta correta para otimizar `.glb` de Tripo/Blender:** `@gltf-transform/cli` na Portaria 3D ([Plano 024.B](024.B-portaria-midia-3d-catalogo-e-otimizacao-glb.md)), que redimensiona texturas para WebP 2K e aplica Meshopt/Draco preservando 100% dos mapas PBR, esqueletos e animações.

### ADR-024.4 — Sem novo serviço permanente por padrão para o `sculta`
Na Fase 3 ([Plano 024.C](024.C-integracao-sculta-gerador-procedural-3d.md)), o `sculta` entra como **binário estático embutido** na imagem da `media8-engine` (mesmo padrão do `ffmpeg` no `Dockerfile`), evitando um 8º container/porta no `Havenox-PC`. Só será promovido a satélite `sculta-server` se houver demanda explícita de outros serviços na LAN consumindo geração procedural via HTTP.

### ADR-024.5 — Reversibilidade Total em Produção (`Zero-Breaking Rollback`)
Toda a onda do Plano 024 segue estritamente o mesmo contrato de reversibilidade do [Plano 025](025-biblioteca-central-assets-overlay-profiles-e-voice-envelope.md#adr-0252--reversibilidade-total-em-produ%C3%A7%C3%A3o-zero-breaking-rollback):
1. **`recipe/resolved-config.json` intacto:** nenhum campo novo é gravado em `Resolved(Closed)` (`extra="forbid"`); referências a `.glb` da biblioteca usam o sidecar `recipe/library-lock.json`.
2. **Feature flags dedicadas (Kill-Switch ~5 s via `.env`):** `MODEL3D_ENABLED` (`024.A`), `MEDIA_PORTARIA_GLB_ENABLED` (`024.B`) e `SCULTA_ENABLED` (`024.C`).
3. **Preservação absoluta do legado:** `threejs-scene-motion@1.0.0` / `1.0.1`, `engine_jobs.db` e receitas 2D/WebGL existentes não sofrem mutação estrutural.
4. **Snapshot pré-deploy e `Rollback Drill`:** tag Docker `media8-engine:rollback-pre-plano024*` + backup `.env` e `engine_jobs.db` antes de cada deploy, garantindo retorno completo à versão anterior em ~25 s para não interromper produções ativas.

---

## 3. Mapa das Fases e Dependências

| Fase | Plano | Escopo Resumido | Módulos Principais Atingidos | Pré-requisito | SemVer |
| :-: | :--- | :--- | :--- | :--- | :---: |
| **1** | [`024.A`](024.A-suporte-nativo-glb-skill-registry-e-motion-module.md) | Desbloqueia `.glb` offline no Three.js r186 + `model-3d@1.0.0` (integrado à `Asset Library` e `voice-envelope.json`) + `buildReady` + `webgl-heavy` | `skill_registry.py`, pacote `threejs-gltf-stage@1.0.0`, `motion_modules.py`, `scene_builder.py`, `checkpoint_plan.py`, `hf-studio` | [`025.A`](025.A-asset-library-central-versionada-e-promocao.md) *(e [`025.C`](025.C-voice-envelope-e-character-presenter-25d.md) p/ lip-sync 3D)* | `MINOR` |
| **2** | [`024.B`](024.B-portaria-midia-3d-catalogo-e-otimizacao-glb.md) | Inspeção binária glTF 2.0, MIME/catálogo 3D, contact sheet e compressão automática 4K → 2K WebP + Meshopt/Draco (projetos + `Asset Library`) | `model3d_probe.py` *(novo)*, `transfer.py`, `asset_curator.py`, `media_portaria.py`, `asset_library.py`, `config.py`, `Dockerfile` | `024.A` + `025.A` | `MINOR` |
| **3** | [`024.C`](024.C-integracao-sculta-gerador-procedural-3d.md) | Gerador procedural *hard-surface* zero-GPU com `sculta`, presets `Brand-Kit`, promoção p/ `Asset Library`, rota REST e tool MCP | `sculta_service.py` *(novo)*, `api.py`, `mcp_gateway.py`, `config.py`, `Dockerfile` | `024.A` *(e recomendável `024.B` / `025.A`)* | `MINOR` |

---

## 4. Critérios Globais de Conclusão e Governança

1. **Conformidade `AGENTS.md`:** toda implementação ocorre em `G:\DEV\Media8\media8-engine`, com bump SemVer adequado em `src/media8_engine/__init__.py`, publicação em `main`, e deploy em `C:\Users\Havenox\aplicacoes\media8-engine` via `git pull --ff-only`.
2. **Isolamento e Segurança Offline:** `hf/index.html` e skills continuam **100% offline-first**, sem acesso a CDNs ou rede externa na renderização.
3. **Preservação de NVENC e GPU Lock:** qualquer render WebGL gerado por `024.A`–`024.C` deve respeitar `SCHEDULER_MAX_RENDER_HF=1`, concluir com `encoder_mismatch == false` (`4/4` `h264_nvenc`), e `sculta` nunca adquire `gpu-lock`.
4. **Encerramento:** ao finalizar cada fase, executar `pytest -v` completo, validar render real no `:9847`, criar o estudo de caso em `docs/implementations/`, atualizar [`docs/backlog.md`](../backlog.md) e registrar eventuais mudanças de host/Dockerfile/`.env` em `G:\DEV\Havenox-PC\`.
