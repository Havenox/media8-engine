# Plano 025 — Biblioteca Central de Assets, Overlay Profiles e Voice Envelope

- **Status:** Concluído em produção (`media8-engine 1.12.0` — `2026-12-18`) · [Estudo de Caso](../implementations/plano-025-biblioteca-central-assets-overlay-profiles.md)
- **Prioridade:** `P1`
- **Data:** `2026-12-16`
- **Base da engine:** `media8-engine 1.11.2` (`__init__.py`) · `D:\M8StudioData\library`
- **Origem:** Caso real `popcine-shrek-brejo-fortaleza-v2` (personagem articulado *Ciclope Professor*, card final, fonte Sora e logo oficial) e parecer de consumo multi-cliente.
- **Backlog & Extensão 3D:** [`docs/backlog.md`](../backlog.md) · [Plano 024 — Pipeline de Modelos 3D](024-pipeline-modelos-3d-glb-e-sculta.md)
- **Subplanos executáveis:**
  - **Fase 1 (`025.A`):** [Asset Library Central Versionada, Promoção Server-Side e Lock Aditivo](025.A-asset-library-central-versionada-e-promocao.md)
  - **Fase 2 (`025.B`):** [Overlay Profiles Combináveis, Precedência e Descoberta por Aliases](025.B-overlay-profiles-combinaveis-e-aliases.md)
  - **Fase 3 (`025.C`):** [Voice Envelope, Skill `character-presenter-25d@1.0.0` e Piloto `popcine-ciclope`](025.C-voice-envelope-e-character-presenter-25d.md)

---

## 1. Contexto e Problema Real Identificado

Na produção de `popcine-shrek-brejo-fortaleza_v2`, o operador solicitou adicionar um personagem professor articulado (Ciclope 2.5D em SVG + JS) apontando com varinha para os acontecimentos do vídeo e com sincronia labial na narração, e em seguida pediu para **reutilizar esse personagem em vídeos futuros** como perfil complementar (`popcine_ciclope`) sem alterar o perfil tradicional `popcine`.

A auditoria na `media8-engine` (`1.11.2`) e em `D:\M8StudioData\library` confirmou três lacunas reais:

1. **Ausência de `Asset Library` versionada:** hoje `brand-kits`, `edit-presets`, `ref-profiles` e `skills` são versionados, mas assets reutilizáveis (personagens 2.5D, modelos 3D `.glb`, logos, fontes, componentes de card) não possuem catálogo central imutável nem API de publicação/promoção. Recursos criados em um projeto ficam presos ao projeto ou à máquina do cliente.
2. **Ausência de camada combinável (`Overlay Profiles`):** [`recipe.py`](../../src/media8_engine/recipe.py) resolve apenas **1 `brand_kit` + 1 `edit_preset`**. Sem uma camada aditiva `overlay_profiles: [0..N]`, qualquer variação recorrente (como adicionar um apresentador) exige clonar presets inteiros ou manter regras em skills locais no cliente.
3. **Ausência de curva de envelope vocal (`voice-envelope.json`):** [`edit_events.py`](../../src/media8_engine/edit_events.py) analisa música (`beat`, `onset`, `turn`, `energy_peak`), mas não exporta a curva de amplitude RMS por frame da faixa de voz isolada — forçando cada agente a reimplementar análise de áudio para lip-sync (tanto em 2.5D quanto futuramente em 3D).

---

## 2. Decisões Arquiteturais (ADRs 025.1 a 025.5)

### ADR-025.1 — Separação Estrita: Dados Puros (`X-API-Key`) vs. Código Executável (`X-Admin-Key`)
Todo JS/HTML renderizado roda dentro do Chromium nativo Windows (`hf-renderer` em `:9847`). Por isso, **agentes não podem publicar JavaScript arbitrário sem governança**:
- **Dados puros (`Asset Library` + `Overlay Profiles`):** `.svg`, `.glb`, `.png`, `.webp`, `.woff2`, `.ogg`, `.flac`, `rig.json`, `defaults.json`, `profile.json` — **não executam código**. Podem ser publicados e promovidos diretamente por agentes via **`X-API-Key`**, passando por validação de schema, Portaria de Mídia e integridade SHA-256 (bloqueando `.js`, `.mjs`, `.html`, `.htm`, `.py`, `.ps1`, `.sh`, `.exe`).
- **Código executável (`character-presenter-25d@1.0.0`, `model-3d@1.0.0`, etc.):** permanece exclusivamente sob governança do [`skill_registry.py`](../../src/media8_engine/skill_registry.py) (`X-Admin-Key`, `approve_bridge=True`, regex `BANNED`, `CSP` offline e smoke-render na instalação) + [`motion_modules.py`](../../src/media8_engine/motion_modules.py). Um único runtime auditado atende dezenas de personagens 2.5D/3D publicados como dados puros.

### ADR-025.2 — Reversibilidade Total em Produção (`Zero-Breaking Rollback`)
Auditoria direta de [`editorial_schema.py`](../../src/media8_engine/editorial_schema.py#L236-L256) e [`recipe.py`](../../src/media8_engine/recipe.py#L105-L115) identificou um ponto crítico para rollback:
- `class Resolved(Closed)` usa `ConfigDict(strict=True, extra="forbid")` e é revalidada pelo `resolve_project()` a cada compilação!
- Se adicionarmos novos campos dentro de `recipe/resolved-config.json`, **um downgrade emergencial da imagem para `1.11.2` quebraria projetos já compilados com `ValidationError: Extra inputs are not permitted`**.

**Decisão obrigatória de compatibilidade reversa (5 pilares):**
1. **`recipe/resolved-config.json` INTACTO:** nenhum campo novo é adicionado em `Resolved` nas versões `025.*` e `024.*`. Todo o congelamento de versões de `overlay_profiles` e `library_assets` é gravado no arquivo sidecar aditivo **`recipe/library-lock.json`** (e `recipe/library-lock-r{N}.json`), ignorado de forma inócua pela `1.11.2`.
2. **Armazenamento estritamente aditivo (`Add-Only`):** zero alteração estrutural em `engine_jobs.db`, `editorial.json`, `brand-kits/`, `edit-presets/`, `ref-profiles/` ou `skills/` existentes. Novas árvores vivem isoladas em `library/assets/` e `library/overlay-profiles/`.
3. **Feature Flags (Kill-Switches sem rollback de código):** `LIBRARY_ASSETS_ENABLED`, `OVERLAY_PROFILES_ENABLED`, `VOICE_ENVELOPE_ENABLED` (além de `MODEL3D_ENABLED`, `MEDIA_PORTARIA_GLB_ENABLED`, `SCULTA_ENABLED` no Plano 024), alternáveis via `.env` + `docker compose up -d --no-deps --force-recreate media8-engine` em ~5 s.
4. **Snapshot pré-deploy padronizado:** antes de cada cutover, dupla checagem de ociosidade, tag Docker `media8-engine:rollback-pre-planoXXX` e backup SHA-256 de `.env` + `engine_jobs.db` em `C:\Users\Havenox\backups\media8\`.
5. **`Rollback Drill` obrigatório por fase:** antes de marcar qualquer fase como concluída, provar em teste automatizado que projetos existentes e novos não quebram ao voltar para a imagem `1.11.2`.

### ADR-025.3 — Enxugamento Consciente de Complexidade (v1)
- **Sem 3ª camada `components/`:** reutilizar `skills/` (runtime auditado) + `motion_modules.py` (contrato declarativo).
- **6 tools MCP enxutas (em vez de 16):** `m8_library_assets_list`, `m8_library_asset_get`, `m8_library_asset_publish`, `m8_overlay_profiles_list`, `m8_overlay_profile_get`, `m8_overlay_profile_publish`.
- **Sem segundo `storage_manager` S3 para a biblioteca na v1:** `D:\M8StudioData\library\` já possui ciclo independente do `WARM`/`COLD`/`purge-total` de `projects/`. A materialização em `hf/assets/library/<id>/<version>/` faz o projeto continuar 100% autocontido no `WARM v2` e no `composition_hash`.
- **Coordenadas normalizadas `[x, y]` (`0..1`) na v1:** evita consultas DOM (`getBoundingClientRect()`) por frame dentro de `seek(t)`, impedindo *layout thrashing* nos 4 chunk-workers Chromium.

### ADR-025.4 — Integração Direta com o Plano 024 (Modelos 3D)
O Plano 025 constrói a fundação multi-cliente para todo o Plano 024:
- `Asset Library` (`025.A`) armazena `model_3d` e `character_3d` (`.glb`) além de `character_25d` (`.svg`).
- `Overlay Profiles` (`025.B`) permitem combinar apresentadores ou cenários 3D recorrentes via apelido (`overlay_profiles: [...]`).
- `voice-envelope.json` (`025.C`) alimenta lip-sync tanto no `character-presenter-25d@1.0.0` quanto no `model-3d@1.0.0` ([Plano 024.A](024.A-suporte-nativo-glb-skill-registry-e-motion-module.md)).
- A Portaria 3D ([Plano 024.B](024.B-portaria-midia-3d-catalogo-e-otimizacao-glb.md)) otimiza `.glb` 1× no ato da publicação na biblioteca e o `sculta` ([Plano 024.C](024.C-integracao-sculta-gerador-procedural-3d.md)) pode promover props *hard-surface* direto para ela.

### ADR-025.5 — Arquitetura Consolidada

```mermaid
flowchart TD
    CLI["Clientes (m8.py / Codex / Claude / Cursor)"] -->|"CLI / MCP (X-API-Key)"| API["Media8 Engine (api.py / mcp_gateway.py)"]
    API --> Lib["Asset Library (Dados Puros)<br/>library/assets/id/version/"]
    API --> Ov["Overlay Profiles<br/>library/overlay-profiles/id/version/"]
    API --> Aud["Skill Registry (Código Auditado)<br/>character-presenter-25d · threejs-gltf-stage"]

    Spec["project.spec.json<br/>brand_kit + edit_preset + overlay_profiles"] --> SB["scene_builder.py"]
    Lib -->|"Materializa c/ SHA-256"| HF["hf/assets/library/id/version/"]
    Ov -->|"Defaults opcionais + skills + motion"| SB
    Aud -->|"Runtime offline + render_profile"| SB
    Env["edit_events.py<br/>voice-envelope.json (RMS/frame)"] --> HF

    SB --> RC["recipe/resolved-config.json (Intacto 1.11.2)"]
    SB --> LL["recipe/library-lock.json (Sidecar Aditivo)"]
    HF --> Render["hf-renderer (:9847) · RTX 5070 + NVENC"]
```

---

## 3. Mapa das Subfases (`025.A`–`025.C`)

| Fase | Plano | Escopo Resumido | Módulos Principais Atingidos | Pré-requisito | SemVer |
| :-: | :--- | :--- | :--- | :--- | :---: |
| **1** | [`025.A`](025.A-asset-library-central-versionada-e-promocao.md) | Biblioteca central de dados puros versionados (`library/assets/`), promoção server-side, materialização SHA-256 e `library-lock.json` | `asset_library.py` *(novo)*, `scene_builder.py`, `composition.py`, `api.py`, `mcp_gateway.py`, `config.py` | Nenhum | `MINOR` |
| **2** | [`025.B`](025.B-overlay-profiles-combinaveis-e-aliases.md) | Camada `Overlay Profiles` combinável, precedência não-destrutiva e descoberta por `aliases` | `overlay_profiles.py` *(novo)*, `scene_builder.py`, `api.py`, `mcp_gateway.py`, `config.py` | `025.A` | `MINOR` |
| **3** | [`025.C`](025.C-voice-envelope-e-character-presenter-25d.md) | Extrator `voice-envelope.json`, skill `character-presenter-25d@1.0.0`, Motion Module homônimo e piloto real `ciclope-professor@1.0.0` / `popcine-ciclope@1.0.0` | `edit_events.py`, `motion_modules.py`, `scene_builder.py`, skill `character-presenter-25d@1.0.0`, `api.py` | `025.A` + `025.B` | `MINOR` |

---

## 4. Protocolo Padrão de Pré-Deploy e Rollback em Produção

Aplicável a todas as subfases dos **Planos 025 e 024** em `C:\Users\Havenox\aplicacoes\media8-engine`:

### 4.1 Snapshot Obrigatório Antes de Qualquer Deploy
```powershell
# 1. Confirmar ociosidade (nenhum render/job ativo)
curl.exe -fsS http://localhost:8780/v1/scheduler
curl.exe -fsS http://localhost:9847/health

# 2. Registrar commit atual e criar tag Docker imutável de rollback
Push-Location C:\Users\Havenox\aplicacoes\media8-engine
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$prevCommit = git rev-parse HEAD
docker tag media8-engine:latest "media8-engine:rollback-pre-plano025-$stamp"

# 3. Backup verificado do .env e do banco de jobs com SHA-256
$bak = "C:\Users\Havenox\backups\media8\plano-025-$stamp"
New-Item -ItemType Directory -Force -Path $bak | Out-Null
Copy-Item .env "$bak\.env"
Copy-Item data\state\engine_jobs.db "$bak\engine_jobs.db"
$prevCommit | Set-Content "$bak\commit.txt"
Get-FileHash "$bak\.env", "$bak\engine_jobs.db" | Export-Csv "$bak\sha256.csv" -NoTypeInformation
Pop-Location
```

### 4.2 Rollback Nível 1 — Kill-Switch em ~5 s (Sem Trocar Código)
Quando um único recurso novo apresentar falha isolada (ex.: Portaria 3D ou extração de envelope), desligar somente a flag correspondente no `.env` de produção e recriar o container:
```powershell
Push-Location C:\Users\Havenox\aplicacoes\media8-engine
# Exemplo: LIBRARY_ASSETS_ENABLED=false / OVERLAY_PROFILES_ENABLED=false / VOICE_ENVELOPE_ENABLED=false
docker compose up -d --no-deps --force-recreate media8-engine
curl.exe -fsS http://localhost:8780/health
Pop-Location
```

### 4.3 Rollback Nível 2 — Retorno Completo para Versão Anterior (`1.11.2`) em ~25 s
Se houver necessidade de voltar integralmente à versão anterior para finalizar produções em andamento:
```powershell
Push-Location C:\Users\Havenox\aplicacoes\media8-engine
# 1. Confirmar ociosidade e restaurar checkout Git + imagem Docker anterior
git checkout --detach <prevCommit>
docker tag "media8-engine:rollback-pre-plano025-<stamp>" media8-engine:latest
docker compose up -d --no-deps --force-recreate media8-engine
docker exec media8-engine pytest -q
curl.exe -fsS http://localhost:8780/health
Pop-Location
```
- **Por que funciona sem perda de dados:** `engine_jobs.db`, `resolved-config.json`, `brand-kits`, `edit-presets` e `skills` anteriores permanecem intactos; o sidecar `recipe/library-lock.json` e as pastas `library/assets/` / `library/overlay-profiles/` são simplesmente ignorados pela `1.11.2` até a correção definitiva.
