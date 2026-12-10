# 010 - Evolução do `media8-engine` (Cortes 1/6 + Rotas LAN + 19 Tools MCP) e Criação do `media8-engine-client`

**Autor:** Eduardo Nascimento (Havenox)\
**Data:** 08/12/2026

---

## 🚀 Desafio de Engenharia
Executar integralmente as **3 etapas do [Plano 004](../plans/004-evolucao-media8-engine-e-client.md)** em sequência:
1. **Etapa 1:** Evoluir o `scene_builder.py` do `media8-engine` para reproduzir a linguagem completa dos **Cortes 1 e 6** (legendas animadas na `gsap.timeline` principal, câmera viva sobre `face_layout.json`, alinhamento `palavras_na_onda.py`, biblioteca de cenas `hook_25d` / `split_3_layer` / `live_blocks` / `bw_quote` / `inline_tag` / `cinema_25d`, SFX `plano_sfx.py`, `hold_end_s` e `end_card` offline-first).
2. **Etapa 2:** Implementar rotas LAN de ingestão em streaming SHA-256, download com `Range` HTTP `206`, listagem de arquivos/palavras/Brand Kits/SFX, extensão de `/v1/rea/analyze` e expansão do Gateway MCP de **15 para 19 tools**.
3. **Etapa 3:** Criar e publicar o repositório leve [`G:\DEV\Media8\media8-engine-client`](file:///G:/DEV/Media8/media8-engine-client/README.md) (`git@github.com:Havenox/media8-engine-client.git`) com CLI zero-dependências (`m8.py`), `AGENTS.md` e skill `editar-video-m8` ("escola" Padrão Ouro v2).

---

## 🧠 Solução Implementada

### Etapa 1 — `scene_builder` Nível Cortes 1 e 6 (`8c0a05a` · `f95dd10`)
- **Assets Offline em `D:\M8StudioData\library\`:** sincronizadas 14 fontes/métricas (`Poppins-Bold.ttf`, `TimesBoldItalic.ttf`, `OpenSauceOne-*`, `Montserrat.ttf`, `Caveat.ttf`, `larguras.json`), 25 ícones SVG (`library/icons/`) e `gsap.min.js` (`library/vendor/`).
- **Arquitetura Modular:**
  - [`camera_captions.py`](../../src/media8_engine/camera_captions.py): normalização unificada (`text`/`word`/`texto`), `corrections` (inclusive `U+00A0`), fusão automática com `palavras_onda.json`, agrupamento semântico DP de legendas 1-linha evitando rosto/boca, matemática `place_camera` sobre `face_layout.json` e plano SFX determinístico.
  - [`scene_templates.py`](../../src/media8_engine/scene_templates.py): templates em zona segura (`x: 140..940, y: 230..1530`) para `hook_25d`, `split_3_layer` (+ `split_pill`), `live_blocks`, `bw_quote` (+ diagrama SVG + `punch`), `inline_tag`, `cinema_25d` e `_end_card`.
  - [`scene_builder.py`](../../src/media8_engine/scene_builder.py): geração da `gsap.timeline` principal (`window.__timelines["main"]`), `window.__cenas`, `hold_end_s` (`ultimo_quadro.png`), sincronização de `hf/projeto.json` para `portao.py` (`fim_da_fala`), guardrails v2 (bloqueando zoom em janelas de split/câmera travada) e preservação rigorosa de cenas `"locked": true`.
  - [`vendor_helpers/plano_sfx.py`](../../vendor_helpers/plano_sfx.py) & [`wave_cutter.py`](../../src/media8_engine/wave_cutter.py): corrigido caminho `SKILL` no container + `SfxError` não-fatal; adicionados `run_word_wave_align()` e `load_cut_points()`.
  - **Descoberta de Otimização no Teste Real:** adicionado `-g 12 -bf 2` em [`asset_curator.py`](../../src/media8_engine/asset_curator.py) (`slice_continuous_broll`), eliminando o timeout `media_readiness_timeout` (45 s) no `hf-renderer` e reduzindo o `initDurationMs` de **`45.690 ms`** para **`681 ms`**.

### Etapa 2 — Rotas LAN, Biblioteca & Gateway MCP (`fa3348d`)
- [`transfer.py`](file:///G:/DEV/Media8/media8-engine/src/media8_engine/transfer.py): streaming em blocos de `1 MiB` com SHA-256 incremental, rename atômico (`.part.<uuid>`), deduplicação idempotente por hash, guarda HTTP `409` para projetos em `WARM`/`COLD`, limite opcional `MAX_UPLOAD_MB` (`413`) e proteção estrita contra *path traversal*.
- [`api.py`](../../src/media8_engine/api.py) & [`mcp_gateway.py`](../../src/media8_engine/mcp_gateway.py):
  - Rotas `POST /v1/projects/{id}/upload`, `POST /v1/projects/{id}/upload-raw`, `GET /v1/projects/{id}/files`, `GET /v1/projects/{id}/download` (com `Range` / HTTP `206` e `X-File-Size`), `GET /v1/projects/{id}/renders/{filename}`, `GET /v1/projects/{id}/words`, `POST /v1/projects/{id}/word-timing`, `GET /v1/library/brand-kits`, `GET /v1/library/brand-kits/{kit_id}`, `GET /v1/library/sfx`, extensão de `/v1/rea/analyze` (`project_id + rel_path`), `align_wave=True` no `/transcribe` e `CORS_ORIGINS`.
  - **19 tools MCP** em `/mcp/` (`+4`: `m8_project_files`, `m8_project_words`, `m8_brand_kits_list`, `m8_sfx_types_list`).

### Etapa 3 — Repositório `media8-engine-client` (`56d1d44`)
- Criado [`G:\DEV\Media8\media8-engine-client`](file:///G:/DEV/Media8/media8-engine-client/README.md) (`git@github.com:Havenox/media8-engine-client.git`, zero dependências externas):
  - [`m8.py`](file:///G:/DEV/Media8/media8-engine-client/m8.py): upload streaming `http.client` com `X-Expected-SHA256`, download com retomada `curl -C -`, cache automático de `contact_sheet.jpg` e `portao.png` e entrega em `M8_OUTPUT_DIR/<id>/`.
  - [`AGENTS.md`](file:///G:/DEV/Media8/media8-engine-client/AGENTS.md), [`README.md`](file:///G:/DEV/Media8/media8-engine-client/README.md) e skill [`.agents/skills/editar-video-m8/SKILL.md`](file:///G:/DEV/Media8/media8-engine-client/.agents/skills/editar-video-m8/SKILL.md) (+ `spec-schema.md` e `padrao-ouro-v2.md`).

---

## 🛠️ Validação & Benchmarks Reais

1. **Suíte Automatizada do Motor (`docker exec media8-engine pytest -v`):**
   - **`25/25` aprovados** em **`5,06 s`** (`13` em `test_scene_builder.py`, `4` em `test_storage_s3.py`, `8` em `test_transfer_and_library.py`).
2. **Validação GPU Real — Etapa 1 (`_m8_e1_test`):**
   - Pipeline completo em trecho real (`18,79 s` + `1,0 s` hold + `1,5 s` end-card = `21,3 s`): `wave-cut` NVENC (`10,07 s`) → `whisperx` (`25,11 s`, `47` palavras) → `palavras_na_onda` (`17` ajustadas) → `bgremover` (`57,99 s` + `17,21 s`) → `scene-compile` (`11` legendas, `4` SFX, `gsap_local: true`) → `hf-renderer` GPU (`187,6 s` antes do patch `-g 12`) → `qa-gate` (`rapidocr_cuda`, **`passou: true`**, `-14,56 LUFS`, `-1,22 dBTP`, `0` quadros pretos, `0` respiros, inspeção visual de `portao.png`).
3. **Validação LAN — Etapa 2 (`http://192.168.18.18:8780`, `_m8_e2_test`):**
   - `upload-raw` (`1,5 MiB` com `X-Expected-SHA256`), deduplicação `deduplicated: true`, `/files`, download parcial `Range: bytes=0-1023` (`HTTP 206`), `brand-kits`, `sfx` (`21` tipos), `/mcp/` (`19` tools) e `PURGE_TOTAL` limpo.
4. **Suíte & E2E Completo via `m8.py` na LAN — Etapa 3 (`_m8_client_e2e`):**
   - `tests/test_m8_cli.py`: **`2/2 OK`** (`1,19 s`).
   - Fluxo completo via `http://192.168.18.18:8780` em **`265,23 s`**: `check` → `init` → `upload` (`clip.mp4` + `stock_mentoria_clinica.jpg`) → `noise-check` → `wave-cut` (`8,07 s`) → `transcribe` (`32` palavras, `12` ajustadas na onda) → `contact-sheet` → `slice-broll` (`-g 12`, `5,2 s`) → `cutout` (`45,98 s`) → `compile` (`split_3_layer` + `bw_quote` + `inline_tag` + `_end_card` + `auto_sfx` + zoom) → `hf-renderer` GPU (**`37,98 s`**, `initDurationMs: 681 ms`, zero timeouts) → `qa-gate` (**`passou: true`**, `rapidocr_cuda`, `-14,46 LUFS`, `-1,02 dBTP`, inspeção visual de `contact_sheet.jpg` e `portao.png`) → entrega local `final.mp4` (`4,98 MB`) → `tier WARM` (RustFS S3) → `purge-total` limpo.
5. **Standby Produção Pós-Deploy:** `195,8 MiB RAM`, `0,11% CPU`, `0 MB VRAM`, `D:\M8StudioData\projects` preservado intacto (`podcast-corte-1`, `podcast-corte-2`, `podcast-corte-6`).
