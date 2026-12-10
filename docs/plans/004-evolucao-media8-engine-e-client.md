# Plano 004 — Evolução do `media8-engine` (Padrão Corte 1/6 + Rotas LAN) e Criação do `media8-engine-client`

**Data:** 08/12/2026\
**Autor:** Eduardo Nascimento (Havenox)\
**Status:** **Concluído e Validado em Produção (Etapas 1, 2 e 3 aprovadas em 08/12/2026)**\
**Relacionados:** [`Plano 003`](../../../../Havenox-PC/docs/plans/003-ecossistema-producao-edicao-video.md) · [`Estudo de Caso 010`](../implementations/010-evolucao-media8-engine-e-client.md) · [`servicos/media8-engine.md`](../../../../Havenox-PC/servicos/media8-engine.md) · [`AGENTS.md (Havenox-PC)`](../../../../Havenox-PC/AGENTS.md) · [`AGENTS.md (media8-engine)`](../../AGENTS.md) · [`Arquitetura Media 8`](file:///G:/DEV/Media8/Media8/docs/arquitetura.md)

---

## 1. Objetivo e Visão Estratégica

Concluir a transição do **`media8-engine`** de *orquestrador funcional com compilador básico* para **motor comercial pronto para produção diária** (no nível visual e técnico dos **Cortes 1 e 6 do Podcast 3**), habilitando o consumo remoto via rede local pelo **`media8-engine-client`** (tanto no **`Havenox-PC`** quanto no **PC da Shay**) e preparando os contratos HTTP que alimentarão a futura interface **`workstation/`** do monorepo [`G:\DEV\Media8\Media8`](file:///G:/DEV/Media8/Media8/docs/arquitetura.md).

### Sequência Obrigatória de Execução (1 a 1)

```mermaid
flowchart LR
    E1["Etapa 1 — Evolução scene_builder.py\n(GSAP + Legendas + face_layout +\nTemplates Corte 1/6 + SFX + Assets)"]
    E2["Etapa 2 — Rotas LAN no api.py\n(Upload Streaming SHA-256 + Download Range +\nBiblioteca Brand Kits/SFX + Words/REA + MCP)"]
    E3["Etapa 3 — Criação media8-engine-client\n(CLI m8.py zero-deps + AGENTS.md +\nSKILL.md Escola + E2E LAN)"]

    E1 -->|"pytest + git push +\nprod pull + GPU QA"| E2
    E2 -->|"pytest + git push +\nprod pull + LAN E2E"| E3
    E3 -->|"pytest + E2E completo\n+ Docs 010/Save State"| OK["Pronto para Produção\n(Havenox-PC + PC da Shay)"]
```

### Princípios Arquiteturais Inegociáveis
1. **Fluxo Dev → Produção estrito:** toda alteração de código no motor nasce em [`G:\DEV\Media8\media8-engine`](../../AGENTS.md) (`pytest` → `git commit` → `git push`), e entra em [`C:\Users\Havenox\aplicacoes\media8-engine`](file:///C:/Users/Havenox/aplicacoes/media8-engine/docker-compose.yml) exclusivamente via `git pull --ff-only` + `docker compose up -d --no-deps --force-recreate media8-engine` (ou `--build` somente se `Dockerfile`/`pyproject.toml` mudarem).
2. **Retrocompatibilidade garantida:** contratos já validados no Passo 4 e Passo 6 (`4/4` testes em `tests/test_storage_s3.py`, 15 tools MCP existentes, `S3_*`, `gpu-lock`, preservação de cenas `"locked": true`) não podem regredir.
3. **Sem God Files:** manter módulos pequenos e coesos no `media8-engine` (`scene_builder.py` modularizado, `transfer.py` isolado de `api.py`).
4. **Segurança & Preservação de Dados:** validação rígida contra *path traversal* (`_resolve_within`), verificação SHA-256 antes de confirmar uploads, proibição de deleção automática de entregas (`M8_OUTPUT_DIR`) ou `PURGE_TOTAL` sem confirmação dupla explícita.

---

## 2. Diagnóstico Técnico Real (Auditoria Pré-Plano)

A auditoria direta do código atual de [`G:\DEV\Media8\media8-engine`](../../src/media8_engine/scene_builder.py) confrontado com os projetos reais validados ([`podcast-corte-1`](file:///D:/M8StudioData/projects/podcast-corte-1/hf/compositions/cenas/s02_split_abdomen.html) e [`podcast-corte-6`](file:///D:/M8StudioData/projects/podcast-corte-6/hf/index.html)) identificou **5 defeitos/lacunas concretos** que este plano corrige de raiz:

| # | Achado na Auditoria | Arquivo Atual | Impacto Hoje | Correção Prevista |
| :-: | :--- | :--- | :--- | :--- |
| **1** | `_group_captions()` lê `w.get("word") or w.get("texto")` e **ignora `w.get("text")`** (chave real de `whisperx.json` e `palavras_onda.json`). | [`scene_builder.py#L191`](../../src/media8_engine/scene_builder.py#L191) | Projetos com `whisperx.json`/`palavras_onda.json` padrão saem com `0` legendas. | Etapa 1 (`camera_captions.py`) |
| **2** | `.cap` nasce com `opacity: 0` no CSS, mas o `index.html` gerado **não cria `<script>` com `gsap.timeline` nem `window.__timelines["main"]`**. | [`scene_builder.py#L300-L324`](../../src/media8_engine/scene_builder.py#L300-L324) | Legendas ficam invisíveis e nenhum zoom de câmera (`.camera`) é aplicado. | Etapa 1 (`scene_builder.py`) |
| **3** | `vendor_helpers/plano_sfx.py` define `SKILL = Path(__file__).resolve().parent.parent` (`/app` no Docker), mas `assets/sfx/` está em `/app/vendor_helpers/assets/sfx/`. | [`plano_sfx.py#L59`](../../vendor_helpers/plano_sfx.py#L59) | `plano_sfx.py` não localiza os 35 WAVs `woven`/`sinteticos` dentro do container. | Etapa 1 (`plano_sfx.py`) |
| **4** | `D:\M8StudioData\library\fonts` não contém `Poppins-Bold.ttf`, `TimesBoldItalic.ttf`, `OpenSauceOne-*.ttf` nem `library/icons/` e `library/vendor/gsap.min.js` (que existem em `podcast-corte-6/hf/assets/`). | `D:\M8StudioData\library\` | Fontes e ícones do Padrão Ouro v2 faltam em projetos novos e GSAP depende de CDN externo. | Etapa 1 (Sync da biblioteca compartilhada) |
| **5** | `api.py` não possui rotas de `upload`, `download` genérico, listagem de arquivos, Brand Kits, SFX, palavras alinhadas ou `rea/analyze` por `project_id + rel_path`. | [`api.py`](../../src/media8_engine/api.py) | Clientes remotos (PC da Shay / `Workstation`) não conseguem ingerir brutos nem baixar entregas. | Etapa 2 (`transfer.py` + `api.py` + `mcp_gateway.py`) |

---

## 3. Detalhamento das Etapas de Implementação

---

### Etapa 1 — Evolução do `scene_builder.py` para o Nível Completo dos Cortes 1 e 6

**Escopo:** transformar o compilador em um gerador HTML/GSAP completo, offline-first, fiel às regras do Padrão Ouro v2 e capaz de reproduzir toda a linguagem visual e rítmica validada nos Cortes 1 e 6, preservando 100% as cenas marcadas `"locked": true`.

#### 1.1 Organização Modular (Clean Architecture — sem God File)
Criar módulos coesos em `G:\DEV\Media8\media8-engine\src\media8_engine\` mantendo o ponto de entrada e assinaturas públicas de `media8_engine.scene_builder`:

| Arquivo | Responsabilidade |
| :--- | :--- |
| `src/media8_engine/scene_builder.py` | Resolução das 3 camadas (`DEFAULTS_PADRAO_OURO_V2` → `library/brand-kits/<kit>.json` → `recipe/brand-kit.json` + `recipe/overrides.json`), `validate_spec()`, sincronização de assets (`fontes/`, `icones/`, `gsap.min.js`), montagem de `window.__cenas`, `index.html` com `#palco`/`#frame`/`#inner.camera`/`#pecas`, `<audio>` (voz + SFX), `hold_end_s` (`segura_fim`) e `tl` GSAP principal (`window.__timelines["main"] = tl`). |
| `src/media8_engine/scene_templates.py` | Biblioteca de templates HTML/CSS/GSAP em zona segura (`x: 140..940`, `y: 230..1530`) para todos os tipos de cena validados nos Cortes 1 e 6. |
| `src/media8_engine/camera_captions.py` | Normalização de palavras (`text`/`word`/`texto`), aplicação de `correcoes` (case/acento-insensível), fusão automática com `recipe/palavras_onda.json`, agrupamento semântico de legendas 1 linha (`nowrap`, sem terminar em artigo/preposição solta), cálculo de `(x, y)` dos zooms sobre `recipe/face_layout.json` e geração determinística de plano SFX via `plano_sfx.py`. |
| `vendor_helpers/plano_sfx.py` | Corrigir `SKILL = Path(__file__).resolve().parent` com fallback para `M8_STUDIO_DATA/library/sfx-trilhas` para localizar todos os WAVs `woven`, `sinteticos` e `kit` dentro do container Docker. |
| `src/media8_engine/wave_cutter.py` | Adicionar função auxiliar `run_word_wave_align(settings, project_id)` invocando `vendor_helpers/palavras_na_onda.py` (chamada opcionalmente após `transcribe` ou sob demanda para gerar `recipe/palavras_onda.json`). |

#### 1.2 Biblioteca de Assets Compartilhados (`D:\M8StudioData\library\`)
Garantir render 100% determinístico e sem dependência de internet no `hf-renderer`:
- Copiar (somente adição, sem apagar nada existente) de `D:\M8StudioData\projects\podcast-corte-6\hf\assets\` para `D:\M8StudioData\library\`:
  - `library/fonts/`: `Poppins-Bold.ttf`, `TimesBoldItalic.ttf`, `TimesNewRomanCondensed.otf`, `OpenSauceOne-{Regular,Medium,SemiBold,Bold}.ttf`, `Montserrat.ttf`, `Caveat.ttf`, `JetBrainsMono.ttf`.
  - `library/icons/`: conjunto de 25 SVGs (`arrow-up-right.svg`, `shield-check.svg`, `sparkles.svg`, `zap.svg`, `award.svg`, `target.svg`, `trending-up.svg`, `circle-check.svg`, etc.).
  - `library/vendor/gsap.min.js`: GSAP `3.14.2` local.
- `_sync_shared_assets()` em `scene_builder.py`: sincroniza `assets/fontes/`, `assets/icones/` e `assets/gsap.min.js` no `hf/` do projeto (usando `<script src="assets/gsap.min.js"></script>` quando presente, com fallback CDN apenas em testes unitários sem `library/vendor/`).

#### 1.3 Arquitetura do `index.html` Gerado (Nível Corte 6)
1. **Estrutura de Camadas (`#palco`):**
   - `#bg` (`track 63`), `#borda` (`track 64`), `#frame` (`track 62`) → `#inner.camera` (`track 61`) → `<video id="cam" src="assets/cut.mp4" ...>` (`track 0`), opcional `<img class="ultimo" src="assets/gerado/ultimo_quadro.png">` para `hold_end_s` (`track 2`), `#pecas` (`track 67`) contendo `<div class="faixa" ...>` (`track 31`) + `<div class="cap caption-cue clip" id="capN" ...>` (`track 1`, `data-track-kind="captions"`).
   - `<audio id="voz" src="assets/cut.mp4" data-track-index="80">` + `<audio id="somN" src="assets/sfx/<nome>.wav" data-start="..." data-duration="..." data-volume="..." [data-fade-out="..."] data-track-index="81+N">`.
2. **Contexto `window.__cenas`:**
   - Para cada cena compilada ou `locked`, publicar em `<script>window.__cenas = {...};</script>`: `de`, `ate`, `duracao`, `largura`, `altura`, `seguro: [140, 230, 940, 1530]`, `cores` do Brand Kit, `rosto` (caixa facial em pixels obtida do segmento correspondente em `recipe/face_layout.json`) e `palavras` relativas à cena (`tempo: "onda"` quando `palavras_onda.json` existir, ou `"whisper"`).
3. **Timeline GSAP Principal (`window.__timelines["main"] = tl`):**
   - **Estado inicial (`t = 0`):** `#frame`, `.camera`, `#bg`, `#borda`.
   - **Câmera Viva (`.camera`) sobre `face_layout.json`:**
     - Calcula pivô `(x, y)` exato para `scale` (`1.15` padrão) mantendo olhos/rosto centralizados em `1080×1920` sem cortar cabeça (`x = clamp((0.5 - cx) * W * scale ...)` / fórmula equivalente ao `build.py` do Corte 6).
     - **Resets instantâneos** (`tl.set(".camera", {x:0, y:0, scale:1.0}, t)`) nas fronteiras de cortes/cenas e obrigatoriamente no início de cada cena `split_3_layer` ou `lock_camera: true`.
     - **Zooms manuais (`spec.zooms`) e automáticos (`spec.auto_camera: true`):** exclusivamente *zoom in* suave (`duration >= 0.45s`, padrão `0.58s`, `ease: "power2.inOut"`, `immediateRender: false`, intervalo mínimo `>= 4.5s`, proibido dentro de `split_3_layer`).
   - **Animação das Legendas (`#cap0 .. #capN`):**
     - Entrada `tl.fromTo("#capN", {opacity:0, y:14}, {opacity:1, y:0, duration:0.12, immediateRender:false}, start)` + saída `tl.set("#capN", {opacity:0}, end)`.
     - Ocultação automática em janelas `hide_captions: true` das cenas e intervalos `spec.captions.hide_spans`.
     - Ajuste automático de `y` com base no `face_layout.json` quando `caption_y_default` (1280) colidir com o rosto/boca (clampado dentro da zona segura `<= 1480px`).
4. **`hold_end_s` (`segura_fim`) e `end_card` (`cartao_final`):**
   - `hold_end_s` (ex.: `1.2` s): extrai último frame limpo do `cut.mp4` com `ffmpeg` para `hf/assets/gerado/ultimo_quadro.png`, exibe do fim da voz até `dur_total` sem criar quadro preto.
   - `end_card`: gera composição dedicada `compositions/cenas/_end_card.html` (`title`, `subtitle`, `cta`, `logo_src`, cores do Brand Kit, suporte a `*destaque*` em itálico dourado), encaixada logo após `hold_end_s` até o último frame exato.

#### 1.4 Vocabulário Completo de Tipos de Cena (`scene_templates.py`)
Todos respeitando `colors` e `fonts` do Brand Kit resolvido + zona segura OCR (`x: 140..940`, `y: 230..1530`):

| `scene.type` | Padrão Visual (Referência Real) | Campos Principais no `spec` |
| :--- | :--- | :--- |
| `hook_25d` | [`s01_gancho_25d.html`](file:///D:/M8StudioData/projects/podcast-corte-6/hf/compositions/cenas/s01_gancho_25d.html) | `broll_src`, `cutout_src`, `split_duration_s`, `headline`, `hook_lines` (`[{words: [{text, at, gold?}]}]`, desaparece em `hook_end_s`), `live_blocks` opcionais na 2ª metade. |
| `split_3_layer` | [`s01c_tech_split.html`](file:///D:/M8StudioData/projects/podcast-corte-6/hf/compositions/cenas/s01c_tech_split.html), [`s02_split_abdomen.html`](file:///D:/M8StudioData/projects/podcast-corte-1/hf/compositions/cenas/s02_split_abdomen.html) | `broll_src` (vídeo contínuo 5–12s ou imagem com ken-burns `1.05→1.0`), `broll_position`, `cutout_src` (`.webm` alpha `48%..68%`), `split_duration_s`, `headline` (`depth-top`), `split_pill` opcional (`{icon, title, subtitle, at, until}`), `live_blocks` opcionais após saída do split. |
| `live_blocks` | [`s02_virada_mentalidade.html`](file:///D:/M8StudioData/projects/podcast-corte-6/hf/compositions/cenas/s02_virada_mentalidade.html) | `blocks: [{at, until, small, main, accent_text?, warn_text?}]`, `live_grad`, posicionado em `top: 1215px` (ou ajustado por `face_layout`). |
| `bw_quote` | [`s03_alerta_perda.html`](file:///D:/M8StudioData/projects/podcast-corte-1/hf/compositions/cenas/s03_alerta_perda.html) | `bw_start_s`, `bw_end_s`, `cycle_nodes` opcionais (`[{text, ital?, warn?, at}]` com arcos SVG animados), `punch` (`{top, highlight, warn?, at}`), `live_blocks` opcionais. |
| `inline_tag` | [`s05_proximo_nivel_cta.html`](file:///D:/M8StudioData/projects/podcast-corte-6/hf/compositions/cenas/s05_proximo_nivel_cta.html), [`s06_cta_final.html`](file:///D:/M8StudioData/projects/podcast-corte-1/hf/compositions/cenas/s06_cta_final.html) | `icon` (nome em `assets/icones/`), `label`, `label_ital`, `pill: bool` (com cápsula escura/borda dourada ou minimalista), `at`, `until`. |
| `cinema_25d` | [`s04b_dupla_split.html`](file:///D:/M8StudioData/projects/podcast-corte-1/hf/compositions/cenas/s04b_dupla_split.html) | `bg_src`, `cutout_src`, `headline`, `headline_ital` (validado contra `max_narrator_absence_s`). |
| `live_camera` | Compatibilidade v1 + texto simples opcional | `caption_top`, `caption_main`, `inline_tag` opcional. |
| `custom_html` | Cena autoral ou editada no `hf-studio` | Preserva arquivo existente em `compositions/cenas/<id>.html` (ou grava `html` fornecido quando `locked: false`), injetando `window.__cenas[id]`. |

> **Nota sobre `depth-top` e QA OCR (`rapidocr_cuda`):** manter o `depth-top` dentro da zona segura (`left: 145px; top: 240px; width: 790px; font-size: 72–88px`) como padrão para garantir `passou: true` no `portao.py` (lição validada no Estudo de Caso 007), permitindo override explícito via `headline_top_px` se o editor desejar sobreposição atrás da cabeça.

#### 1.5 SFX Determinístico no `scene-builder`
- Suportar no `spec`:
  - `sfx_events`: lista explícita `[{"t": 3.38, "tipo": "erro", "nivel": "medio", "forcar": false}, ...]`.
  - `auto_sfx: bool = False`: quando `true`, deriva automaticamente eventos discretos (`whoosh` nas trocas de split, `pop` nas entradas de `inline_tag`/`split_pill`, `impacto`/`revelacao` em `punch`/`end_card`).
- Chama a lógica de `vendor_helpers/plano_sfx.py` (alinhamento pelo pico real do WAV, `espaco_min_s=0.65`, respeito ao teto de volume), copia apenas os WAVs usados para `hf/assets/sfx/`, salva `recipe/plano_sfx.json` e gera as tags `<audio id="somN">` no `index.html`.

#### 1.6 Guardrails Atualizados (`validate_spec`)
Manter os bloqueios HTTP `422` existentes e adicionar:
1. Bloqueio de `volta=true` (zero zoom out) e duração `< 0.45s` ou espaçamento `< zoom_min_gap_s`.
2. Bloqueio de zoom-in caindo dentro de uma janela de cena `split_3_layer` (durante `start .. start + split_duration_s`) ou cena com `lock_camera: true`.
3. Bloqueio de duração de `split_3_layer` (`split_duration_s` ou `end - start`) `< split_min_s` (5.0s) salvo `allow_short_split: true`.
4. Bloqueio de ausência do narrador `> max_narrator_absence_s` (4.0s) em `topic_card` / `cinema_25d` sem `cutout_src`.
5. Retorno de `warnings` estruturados (ex.: asset `broll_src`/`cutout_src` ausente no disco, `face_layout.json` não encontrado usando centro padrão).

#### 1.7 Critérios de Aceite — Etapa 1
- [x] `tests/test_scene_builder.py` cobrindo todos os itens acima (`13` testes) passando junto aos `4/4` testes de `test_storage_s3.py`.
- [x] Commit + `git push` em `G:\DEV\Media8\media8-engine` (`8c0a05a` / `f95dd10`) e deploy em `C:\Users\Havenox\aplicacoes\media8-engine` (`git pull --ff-only` + recreate).
- [x] **Validação E2E real na RTX 5070:** projeto efêmero `_m8_e1_test` compilado e aprovado com **`passou: true`** no `qa-gate` (`rapidocr_cuda`, `-14,56 LUFS`, `-1,22 dBTP`, `0` quadros pretos, `0` respiros, inspeção visual de `renders/portao.png`) e purgado ao final.

---

### Etapa 2 — Rotas de Ingestão e Entrega Remota no `api.py` (LAN + Base da `Workstation`)

**Escopo:** habilitar ingestão de brutos/referências de gigabytes em streaming (sem sobrecarga de RAM), download com `Range` HTTP (`206 Partial Content`), inspeção de arquivos/palavras/Brand Kits/SFX e proxy `rea-video` por `project_id + rel_path`, tanto via REST quanto via Gateway MCP.

#### 2.1 Novo Módulo `src/media8_engine/transfer.py`
Isolar toda lógica de I/O de rede, streaming, hashing e segurança de caminhos fora de `api.py`:
- **Whitelist estrita de alvos de upload (`UPLOAD_TARGETS`):**
  - `"inbox"` → `projects/<id>/inbox/`
  - `"references"` → `projects/<id>/inbox/references/`
  - `"recipe"` → `projects/<id>/recipe/` *(para enviar `edl_manual.json`, `brand-kit.json`, `overrides.json`)*
  - `"hf_assets"` → `projects/<id>/hf/assets/` *(para enviar logos, ícones ou mídia pontual)*
- **Proteção contra Path Traversal e Tier Inválido:**
  - Sanitização estrita de `filename` e `subdir` (proibindo `..`, caminhos absolutos, prefixos ocultos `.env`/`.git`, caracteres de controle) + verificação final via `_resolve_within()`.
  - Bloqueio HTTP `409 Conflict` se o projeto existir apenas em `WARM` ou `COLD` no S3 (obrigando `storage/transition -> HOT` antes de enviar novos arquivos).
- **Streaming com SHA-256 Incremental + Escrita Atômica:**
  - Gravação em `.part.<uuid>` em blocos de `1 MiB` (`aiofiles`) calculando `hashlib.sha256()` em tempo real (suporta arquivos de 10–25 GB usando `< 30 MB` RAM).
  - Se `expected_sha256` for informado e divergir → apaga `.part` e retorna HTTP `400 Bad Request`.
  - **Deduplicação idempotente:** se o arquivo de destino já existir com o mesmo `sha256` (e `overwrite=false`), remove `.part` e retorna `200 OK` com `deduplicated: true`.
  - Se o arquivo de destino já existir com `sha256` diferente e `overwrite=false` → apaga `.part` e retorna HTTP `409 Conflict`.
  - Rename atômico `.part` → destino final.

#### 2.2 Novos Endpoints HTTP em `src/media8_engine/api.py`

| Método & Rota | Parâmetros / Headers | Resposta / Comportamento |
| :--- | :--- | :--- |
| **`POST /v1/projects/{id}/upload`** | Multipart `file` + Query/Form `target=inbox`, `subdir=""`, `overwrite=false`, `expected_sha256=""` | Upload padrão compatível com `FormData` (futura `Workstation` web) e `curl -F`. Cria projeto em `HOT` se novo. Retorna `{project_id, rel_path, target, size_bytes, sha256, deduplicated}`. |
| **`POST /v1/projects/{id}/upload-raw`** | Body binário `application/octet-stream` + Query `filename=...`, `target=inbox`, `subdir=""`, `overwrite=false` + Header opcional `X-Expected-SHA256` | Streaming direto sem overhead de parser multipart do Starlette — ideal para `.MOV`/`.mp4` de múltiplos GB na LAN via `m8.py` (`curl --data-binary`). |
| **`GET /v1/projects/{id}/files`** | Query `scope=all\|inbox\|derived\|recipe\|hf\|renders` | Lista arquivos do projeto (`rel_path`, `scope`, `size_bytes`, `mtime`, `kind`, `download_url`). |
| **`GET /v1/projects/{id}/download`** | Query `path=renders/final.mp4` | `FileResponse` com suporte nativo a **`Range` (HTTP `206`)** para players HTML5 e retomada (`curl -C -`), validação `_resolve_within`, `Content-Disposition` e `X-File-Size`. |
| **`GET /v1/projects/{id}/renders/{filename}`** | Path `filename` (ex.: `final.mp4`, `portao.png`) | Atalho semântico direto sobre `renders/` (mesmo `FileResponse` com `Range`). |
| **`GET /v1/projects/{id}/words`** | Query `start`, `end`, `source=auto\|onda\|whisperx` | Retorna palavras alinhadas na onda (`palavras_onda.json` se existir, senão `whisperx.json`) + `cuts` (`cut_timeline.json`) e `duration`, permitindo ao agente criar `edl_manual` / `project.spec.json` sem baixar JSONs gigantes. |
| **`POST /v1/projects/{id}/word-timing`** | Body opcional `{source_rel: "derived/cut.mp4"}` | Executa `palavras_na_onda.py` sobre `cut.mp4` + `recipe/whisperx.json`, gerando `recipe/palavras_onda.json` (também acionável automaticamente via `align_wave: true` no `POST /v1/projects/{id}/transcribe`). |
| **`POST /v1/rea/analyze`** *(extensão retrocompatível)* | Aceita `server_path` **OU** `project_id` + `rel_path` (ex.: `inbox/references/ref.mp4`) | Elimina a necessidade do cliente remoto conhecer `/data/m8studio/...` interno do Docker. |
| **`GET /v1/library/brand-kits`** | — | Lista todos os Brand Kits disponíveis em `library/brand-kits/` (`id`, `name`, `inherits`, resumo de cores/regras). |
| **`GET /v1/library/brand-kits/{kit_id}`** | Path `kit_id` | Retorna JSON totalmente resolvido (com herança aplicada) do Brand Kit. |
| **`GET /v1/library/sfx`** | — | Lista os 21 tipos de SFX suportados por `plano_sfx.py` (`tipo`, descrição, apelidos, nível padrão) + trilhas disponíveis em `library/sfx-trilhas/`. |

#### 2.3 Atualizações no `config.py`, `.env.example` e `mcp_gateway.py`
- **`config.py` & `.env.example`:**
  - `cors_origins: str = ""` (lista separada por vírgulas; quando preenchida, ativa `CORSMiddleware` para a futura `workstation/web`).
  - `max_upload_mb: int = 0` (`0` = ilimitado; se `> 0`, aborta stream com HTTP `413` ao ultrapassar o teto).
- **`mcp_gateway.py` (novas tools mantendo as 15 existentes intactas → total 19 tools):**
  - `m8_project_files(project_id, scope="all")`
  - `m8_project_words(project_id, start=None, end=None)`
  - `m8_brand_kits_list()`
  - `m8_sfx_types_list()`
  - Estender `m8_rea_analyze_reference(server_path="", project_id="", rel_path="", lang="en")` para aceitar referência de projeto sem caminho interno Docker.

#### 2.4 Critérios de Aceite — Etapa 2
- [x] `tests/test_transfer_and_library.py` (`8` testes) aprovado (`25/25` na suíte total).
- [x] Commit + `git push` em `G:\DEV\Media8\media8-engine` (`fa3348d`) e deploy em `C:\Users\Havenox\aplicacoes\media8-engine`.
- [x] **Validação Real via LAN (`http://192.168.18.18:8780`):** upload streaming `upload-raw` com `X-Expected-SHA256`, deduplicação, `/files`, download parcial `Range: bytes=0-1023` (`HTTP 206`), Brand Kits/SFX (`21` tipos) e `tools/list` no `/mcp/` retornando `19` tools.

---

### Etapa 3 — Criação do `media8-engine-client` (`CLI m8.py` + `AGENTS.md` + `SKILL.md` "Escola")

**Escopo:** estruturar o repositório cliente leve em [`G:\DEV\Media8\media8-engine-client`](file:///G:/DEV/Media8/media8-engine-client) (pasta já existente e vazia), espelhando a simplicidade comprovada do [`background-remover-client`](file:///G:/DEV/Edi%C3%A7%C3%A3o%20de%20Videos/background-remover-client/README.md) para uso imediato no **`Havenox-PC`** (`http://localhost:8780`) e no **PC da Shay** (`http://192.168.18.18:8780`) com consumo mínimo de contexto/tokens.

#### 3.1 Estrutura do Repositório `G:\DEV\Media8\media8-engine-client\`
```text
G:\DEV\Media8\media8-engine-client\
├── m8.py                              # CLI fino (Python 3.10+ stdlib + curl; zero pip install!)
├── AGENTS.md                          # Regras de operação do agente (economia de tokens + purga segura)
├── README.md                          # Prompt de inicialização 1-passo (Havenox-PC e PC da Shay) + comandos
├── .env.example                       # M8_ENGINE_URL, M8_API_KEY, M8_INPUT_DIR, M8_OUTPUT_DIR, M8_DEFAULT_BRAND_KIT
├── .gitignore                         # .env, .cache/, __pycache__/, *.part
├── .agents/
│   └── skills/
│       └── editar-video-m8/
│           ├── SKILL.md               # "Escola" concisa do diretor de arte Media8 (~150 linhas)
│           └── references/
│               ├── spec-schema.md     # Contrato compacto do project.spec.json + exemplos Corte 1/6
│               └── padrao-ouro-v2.md  # Checklist das 10 regras editoriais + Brand Kits + Tiering
└── tests/
    └── test_m8_cli.py                 # Testes automatizados do CLI (stdlib unittest/pytest com HTTP mock)
```

#### 3.2 Design do CLI `m8.py` (Zero Dependências Externas)
Usa exclusivamente stdlib (`urllib.request`, `hashlib`, `argparse`, `json`, `subprocess`, `pathlib`) + `curl.exe`/`curl` para streaming de upload/download pesados (evitando carregar GBs na RAM do Python), retornando sempre JSON estruturado e enxuto para o agente:

| Grupo | Comandos `python m8.py ...` | Comportamento Principal |
| :--- | :--- | :--- |
| **Config & Saúde** | `config --show` · `config --url ... --input-dir ... --output-dir ... --brand-kit ... --create-dirs` · `check` | Lê/grava `.env` local; `check` valida `curl`, conexão `/health`, `/v1/satellites`, GPU RTX 5070 e pastas locais. |
| **Projetos & Arquivos** | `projects` · `init <id>` · `upload <id> <path> [--target inbox\|references\|recipe\|hf_assets] [--overwrite]` · `files <id> [--scope ...]` · `download <id> [remote_path] [--out ...]` | `upload` calcula SHA-256 local antes e envia via `upload-raw` com `X-Expected-SHA256` (aceita arquivo único ou pasta inteira); `download` usa `curl -C -` e salva entregas em `M8_OUTPUT_DIR/<id>/`. |
| **Corte & ASR** | `noise-check <id>` · `wave-cut <id> --edl <file.json> [--grade natural]` · `transcribe <id> [--source ...] [--language pt] [--diarize]` · `words <id> [--start S --end E]` | `words` exibe tabela compacta de palavras alinhadas na onda (`t`, `end`, `text`, `como`) pronta para o agente planejar cortes e cenas gastando mínimos tokens. |
| **Curadoria & Recorte** | `rea-analyze <id> --ref <inbox/references/...>` · `contact-sheet <id>` · `slice-broll <id> --source ... --start S --duration D --out nome.mp4` · `cutout <id> --start S --duration D --out nome.webm [--prompts ...] [--points ...]` | `contact-sheet` gera no servidor **e já baixa** para `.cache/<id>/contact_sheet.jpg`, devolvendo o caminho local pronto para `read_file`! |
| **Compilação & QA** | `brand-kits` · `sfx-types` · `compile <id> --spec <spec.json> [--overwrite-locked]` · `render <id> [--quality draft\|delivery] [--soundtrack ...] [--no-qa]` · `qa <id>` | `compile` devolve `studio_url` (`http://<host>:3010/#project/<id>`) para ajuste humano no `hf-studio`; `render` roda QA OCR GPU, **baixa automaticamente `portao.png`** para `.cache/<id>/portao.png` e, se `passou: true`, baixa `renders/final.mp4` para `M8_OUTPUT_DIR/<id>/`. |
| **Storage Tiering** | `storage <id>` · `tier <id> --to HOT\|WARM\|COLD` · `hydrate-check <id>` · `purge-total <id> --confirm-slug <id>` | Transições 100% explícitas contra o RustFS S3; `purge-total` exige `--confirm-slug` igual ao `id`. |

#### 3.3 `AGENTS.md`, `SKILL.md` ("Escola") e `README.md`
1. **`AGENTS.md` (Economia de Tokens + Guardrails):**
   - Proíbe o agente de ler `m8.py` ou `README.md` em uso normal (chama direto `python m8.py ...`).
   - Fluxo de onboarding automático: se `python m8.py config --show` retornar `configured: false`, abre `ask_question` para configurar URL do servidor (`localhost` no Havenox-PC ou `192.168.18.18` na LAN), pasta de entrada (`M8_INPUT_DIR`), pasta de saída (`M8_OUTPUT_DIR`) e Brand Kit padrão.
   - **Política de purga idêntica ao `background-remover-client`:** nunca apagar `M8_OUTPUT_DIR` automaticamente; nunca rodar `purge-total` ou `tier COLD` sem pedido explícito do usuário.
   - **Auditoria visual obrigatória:** ler `contact_sheet.jpg` antes de escolher B-rolls e ler `portao.png` após o render antes de declarar entrega aprovada.
2. **`.agents/skills/editar-video-m8/SKILL.md` ("Escola" Padrão Ouro v2):**
   - Roteiro completo em 7 passos enxutos: (1) Ingestão & `noise-check` → (2) Transcrição & `wave-cut` → (3) Análise de referência (`rea-analyze`, opcional) & `contact-sheet` → (4) B-rolls contínuos (`5–12s`) & recortes 2.5D (`cutout`, preservando microfone/suporte) → (5) Montagem do `project.spec.json` (Brand Kit + cenas Corte 1/6 + zooms + SFX) & `compile` → (6) Revisão opcional no `hf-studio` (`locked: true`) → (7) `render` + auditoria visual de `portao.png` + entrega em `M8_OUTPUT_DIR`.
   - Referências carregadas sob demanda (`references/spec-schema.md` e `references/padrao-ouro-v2.md`) para manter o prompt-base ultraleve.
3. **`README.md`:**
   - Prompt de inicialização em 1 passo pronto para copiar e colar no primeiro chat do Antigravity (tanto no PC da Shay quanto em uma janela dedicada de edição no `Havenox-PC`).

#### 3.4 Critérios de Aceite — Etapa 3
- [x] `tests/test_m8_cli.py` passando 100% (`2/2 OK`).
- [x] **Teste E2E real pelo CLI `m8.py`** via LAN (`http://192.168.18.18:8780`, `_m8_client_e2e`, `265,23 s`) validando todo o ciclo de ponta a ponta (`passou: true`, `-14,46 LUFS`, `-1,02 dBTP`, inspeção visual de `contact_sheet.jpg` e `portao.png`, `tier WARM` + `purge-total`).
- [x] Repositório Git inicializado e enviado para `git@github.com:Havenox/media8-engine-client.git` (`56d1d44`, `working tree clean`).

---

## 4. Governança, Documentação e Deploy por Etapa

Ao término de **cada etapa** (e na consolidação final):
1. **Testes no Dev (`G:\DEV\Media8\media8-engine`):** `pytest -v` 100% verde.
2. **Versionamento:** commit atômico seguindo Conventional Commits + `git push origin main`.
3. **Deploy em Produção (`C:\Users\Havenox\aplicacoes\media8-engine`):**
   ```powershell
   Push-Location C:\Users\Havenox\aplicacoes\media8-engine
   git pull --ff-only
   docker compose up -d --no-deps --force-recreate media8-engine
   docker exec media8-engine pytest -v
   curl.exe -fsS http://localhost:8780/health
   Pop-Location
   ```
4. **Atualização em `G:\DEV\Havenox-PC\`:**
   - Atualizar [`servicos/media8-engine.md`](../../../../Havenox-PC/servicos/media8-engine.md) com novos recursos do `scene-builder`, novas rotas REST e 19 tools MCP.
   - Registrar Estudo de Caso [`docs/implementations/010-evolucao-media8-engine-e-client.md`](../implementations/010-evolucao-media8-engine-e-client.md) com benchmarks reais e evidências de validação.
   - Atualizar [`docs/00-save-state.md`](../../../../Havenox-PC/docs/00-save-state.md), [`docs/logs/action-log.md`](../../../../Havenox-PC/docs/logs/action-log.md) e os checkboxes deste plano.

---

## 5. Checklist Mestre de Execução

- [x] **Etapa 1 — Evolução do `scene_builder.py` (Nível Cortes 1 e 6)**
  - [x] 1.1 Sincronizar fontes (`PoppinsBold`, `TimesBoldItalic`, `OpenSauceOne`, etc.), ícones SVG e `gsap.min.js` para `D:\M8StudioData\library\`
  - [x] 1.2 Corrigir `vendor_helpers/plano_sfx.py` (`SKILL` path) e integrar `palavras_na_onda.py` em `wave_cutter.py`
  - [x] 1.3 Modularizar e implementar `camera_captions.py`, `scene_templates.py` e `scene_builder.py` (timeline GSAP `#cap*`, câmera `.camera` sobre `face_layout`, `window.__cenas`, templates Corte 1/6, SFX `<audio>`, `hold_end_s`, `end_card`, guardrails v2 e `locked: true`)
  - [x] 1.4 Criar e aprovar `tests/test_scene_builder.py` + `tests/test_storage_s3.py`
  - [x] 1.5 Commit + push + deploy em produção + validação GPU real (`hf-renderer` + `qa-gate` `rapidocr_cuda` `passou: true` + inspeção visual `portao.png`)
- [x] **Etapa 2 — Rotas de Ingestão e Entrega Remota no `api.py`**
  - [x] 2.1 Implementar `src/media8_engine/transfer.py` (streaming `1 MiB`, SHA-256 incremental, rename atômico, deduplicação, anti path-traversal, guarda `HOT`)
  - [x] 2.2 Expor rotas REST em `api.py` (`/upload`, `/upload-raw`, `/files`, `/download`, `/renders/{filename}`, `/words`, `/word-timing`, `/library/brand-kits`, `/library/sfx`, extensão `/v1/rea/analyze`) + `CORS_ORIGINS` / `MAX_UPLOAD_MB` em `config.py` e `.env.example`
  - [x] 2.3 Atualizar `mcp_gateway.py` com as 4 novas tools (`m8_project_files`, `m8_project_words`, `m8_brand_kits_list`, `m8_sfx_types_list`) + extensão `m8_rea_analyze_reference`
  - [x] 2.4 Criar e aprovar `tests/test_transfer_and_library.py`
  - [x] 2.5 Commit + push + deploy em produção + teste real na LAN (`http://192.168.18.18:8780`)
- [x] **Etapa 3 — Criação do `media8-engine-client`**
  - [x] 3.1 Implementar `m8.py` (CLI zero dependências externas + streaming `http.client`/`curl` + cache local de prévias) em `G:\DEV\Media8\media8-engine-client`
  - [x] 3.2 Escrever `AGENTS.md`, `README.md`, `.env.example`, `.gitignore` e `.agents/skills/editar-video-m8/` (`SKILL.md` + `references/spec-schema.md` + `references/padrao-ouro-v2.md`)
  - [x] 3.3 Criar e aprovar `tests/test_m8_cli.py`
  - [x] 3.4 Executar teste E2E completo via `python m8.py` contra `http://192.168.18.18:8780` (com auditoria visual de `contact_sheet.jpg` e `portao.png` e limpeza do projeto efêmero)
  - [x] 3.5 Inicializar repositório Git limpo em `G:\DEV\Media8\media8-engine-client`, enviar para `git@github.com:Havenox/media8-engine-client.git` e concluir documentação em `G:\DEV\Havenox-PC` (`servicos/media8-engine.md`, `010-evolucao-media8-engine-e-client.md`, `00-save-state.md`, `action-log.md`)
