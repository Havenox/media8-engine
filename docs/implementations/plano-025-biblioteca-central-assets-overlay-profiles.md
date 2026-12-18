# Plano 025 — Biblioteca Central de Assets, Overlay Profiles Combináveis e Voice Envelope (`media8-engine 1.12.0`)

- **Data de implantação:** `2026-12-18`
- **Versão entregue:** `media8-engine 1.12.0` (`MIN_CLIENT_VERSION = "1.0.0"`)
- **Commits de entrega:** `3f8b59b` (Onda 1), `7018982` (`.gitattributes` `-text -whitespace` para `seed/skills/**`), `cd81e88` (span da timeline GSAP para `motion_modules`)
- **Snapshot pré-deploy (rollback):** `C:\Users\Havenox\backups\media8\plano-025-20261218-035016` (`previous_commit.txt = 7b074ccc118364c5688b0b0cc2b611a68da87004`, imagem `m8-media8-engine:rollback-pre-plano025-20261218-035016`, `.env` + `engine_jobs.db` com `sha256.csv`)

---

## 1. O que foi entregue em produção

1. **`Asset Library` Central Versionada (`src/media8_engine/asset_library.py`):**
   - Repositório imutável em `D:\M8StudioData\library\assets\<id>\<version>\` para dados puros (`character_25d`, `model_3d`, `character_3d`, `font`, `logo`, `image`, `audio`), bloqueando `.js`, `.html`, `.py`, scripts e `<script>`/`on*=` em SVG.
   - Publicação via upload `.zip` ou promoção server-side (`from_project`), materialização verificada por SHA-256 em `hf/assets/library/<id>/<version>/` e trava aditiva em `recipe/library-lock.json` preservando `recipe/resolved-config.json` (`Resolved(Closed)`) 100% compatível com rollback para `1.11.2`.
2. **`Overlay Profiles` Combináveis (`src/media8_engine/overlay_profiles.py`):**
   - Camada aditiva `overlay_profiles: [...]` com resolução determinística por `id`, `id@versão` ou `aliases` normalizados (ex.: `popcine_ciclope` -> `popcine-ciclope@1.0.0`), prevenção de colisão de aliases (`HTTP 409`), verificação de dependências (`HTTP 422`) e precedência não-destrutiva.
3. **`Voice Envelope` + Skill `character-presenter-25d@1.0.0` (`edit_events.py`, `motion_modules.py`, `seed/skills/`):**
   - Extração determinística por CPU (`ffmpeg` + `numpy`) do envelope RMS por quadro em `hf/assets/gerado/voice-envelope.json` com spans de fala.
   - Runtime offline auditado `character-presenter-25d@1.0.0` (`svg_transform` + CSS padrão) com lip-sync por envelope, piscada determinística, **varinha curta de comprimento fixo (`240 px`, apenas direcionamento)** e ocultação automática no `end_card`.
4. **Superfície API/MCP e Kill-switches:**
   - `+11` rotas REST (`/v1/library/assets*`, `/v1/library/overlay-profiles*`, `/v1/projects/{project_id}/voice-envelope`) e `+6` tools MCP (`55` tools no gateway), além das flags `.env` (`LIBRARY_ASSETS_ENABLED`, `OVERLAY_PROFILES_ENABLED`, `VOICE_ENVELOPE_ENABLED`).

---

## 2. Achados resolvidos no deploy & validação piloto real

- **Integridade CRLF vs LF no Windows:** `git pull` em produção com `core.autocrlf=true` convertia `presenter-25d.js` para CRLF e quebrava o hash SHA-256 do `skill_registry`. Corrigido via `.gitattributes` (`src/media8_engine/seed/skills/** -text -whitespace`, commit `7018982`).
- **Span da timeline GSAP para `motion_modules`:** em composições cuja cena vem apenas de `data-composition-src`, `window.__timelines.main` tinha duração `0.04s`, prendendo o seek dos módulos em `0.04s`. Corrigido em `motion_modules.runtime()` (`cd81e88`), validado visualmente (`opening.png` -> `motion.png` com varinha direcionada -> `ending.png` oculto no CTA).

---

## 3. Evidências de verificação

- **Suíte automatizada (container produção com ambiente isolado `env -i`):** `246 passed` (`0 failed`).
- **Saúde pós-deploy:** `GET /health` `200 OK` (`engine_version: "1.12.0"`), `7/7` satélites online em `/v1/satellites` e `hf-renderer` `:9847` com `nvencVerified: true`.
- **Artefatos reais publicados:**
  - Skill `character-presenter-25d@1.0.0` (`bridge_approved: true`, smoke render OK)
  - Asset `ciclope-professor@1.0.0` extraído de `popcine-shrek-brejo-fortaleza-v2/hf/compositions/cenas/trilha8.html`
  - Perfil `popcine-ciclope@1.0.0` (aliases: `popcine-ciclope`, `professor-ciclope`, `ciclope`; resolve `popcine_ciclope`)
- **Piloto real NVENC (`_pilot-plano025-ciclope`, purgado após validação):**
  - Visual QA rev 3 confirmado (`opening.png`, `motion.png`, `ending.png`), render `draft` via `:9847` concluído (`encoder_used: "h264_nvenc"`, `encoder_mismatch: false`, MP4 `1.163.366 bytes`) e projeto piloto purgado com `POST /storage/purge-total` mantendo a biblioteca intacta.
