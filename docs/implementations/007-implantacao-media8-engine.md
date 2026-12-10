# 007 - Infraestrutura: Implantação do `media8-engine` (`:8780` · HTTP + MCP + GPU Lock + 6 Módulos)

**Autor:** Eduardo Nascimento (Havenox)\
**Data:** 07/12/2026

---

## 🚀 Desafio de Engenharia
Construir o orquestrador proprietário central em `C:\Users\Havenox\aplicacoes\media8-engine\` conectando todos os serviços containerizados (`background-remover :8765`, `hyperframes :3010/:9847`, `whisperx :8770`, `rea-video :8785`) sobre `D:\M8StudioData`, entregando seis capacidades em um único serviço autocontido:
1. **`gpu-lock`:** semáforo único serializando a RTX 5070 (12 GB VRAM) entre `whisperx`, `bgremover`, `rea-video`, `hf-renderer` e `qa-gate`.
2. **`wave-cutter`:** `noise_check`, `corte_por_onda` (`<0,25s`), `render_cut` migrado de `libx264` CPU para **`h264_nvenc` (`-g 12`)** e detecção facial `YuNet`.
3. **`asset-curator`:** indexação por `sha256`, fatiamento de B-rolls contínuos (`5–12s`) em NVENC e geração de `contact_sheet.jpg` para decisão semântica do agente.
4. **`scene-builder`:** compilação HTML/GSAP em **3 camadas** (*Padrão Ouro v2 → `library/brand-kits/<id>.json` → `recipe/overrides.json`*), validação bloqueante das regras v2 e respeito rigoroso a cenas `"locked": true` editadas no `hf-studio`.
5. **`qa-gate`:** mixagem (`-14 LUFS`, `<= -1,0 dBTP`) + `portao.py` com **OCR GPU real (`rapidocr_cuda`)** verificando zona segura `x 140..940 / y 230..1530` no Linux/Docker.
6. **`storage-manager` + `mcp-gateway`:** ciclo explícito `HOT / WARM / COLD / PURGE_TOTAL` + `hydrate-check` e exposição nativa via **Streamable HTTP `/mcp/`** (`mcp 2.x`).

## 🧠 Estratégia da Solução & Descobertas de Validação
- **Adaptação para `mcp 2.x` (`MCPServer`):**
  - O build instalou o SDK `mcp 2.x`, onde `FastMCP` foi renomeado para `MCPServer` (`mcp.server.mcpserver`). Ajustamos [`mcp_gateway.py`](file:///C:/Users/Havenox/aplicacoes/media8-engine/src/media8_engine/mcp_gateway.py) e [`api.py`](file:///C:/Users/Havenox/aplicacoes/media8-engine/src/media8_engine/api.py) para `MCPServer` + `streamable_http_app(..., stateless_http=True, json_response=True, transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))`, expondo **15 tools `m8_*`** no endpoint `/mcp/`.
- **Upgrade de `vendor_helpers/` (100% autocontido + GPU):**
  - Scripts copiados para `vendor_helpers/` com patches em `common.py` (`ASSETS_DIR` relativo + `nvenc_available()`), `render_cut.py` (`h264_nvenc -g 12 -bf 2`), `grade.py` (`h264_nvenc`) e `conferir_dados.py` (`rapidocr_cuda` via `CUDAExecutionProvider`).
  - **Correções descobertas durante os testes reais:**
    1. `render_cut.py` aceita apenas `<edl.json> -o <saida>` (lendo `fps`/`crf`/`grade` do próprio `edl.json`); ajustado [`wave_cutter.py`](file:///C:/Users/Havenox/aplicacoes/media8-engine/src/media8_engine/wave_cutter.py) para resolver caminhos de `sources` relativos a partir da raiz do projeto e invocar `render_cut.py` com a assinatura exata.
    2. Cópia recursiva completa de subpastas de `assets/fonts` e `assets/sfx` (incluindo `anton/Anton-Regular.ttf`) corrigiu `face_layout.py` (`rc: 0`).
    3. Primeiro QA em GPU (`podcast-corte-1`) via `rapidocr_cuda` revelou títulos `.depth-top` acima de `y=230`; ajustado o template padrão do [`scene_builder.py`](file:///C:/Users/Havenox/aplicacoes/media8-engine/src/media8_engine/scene_builder.py) (`left: 145px; top: 240px; width: 790px`) para cumprir a zona segura em 100% das compilações novas.
- **Starter Brand Kits criados em `D:\M8StudioData\library\brand-kits\`:** [`padrao-ouro-v2.json`](file:///D:/M8StudioData/library/brand-kits/padrao-ouro-v2.json) e [`consultorio-elegancia.json`](file:///D:/M8StudioData/library/brand-kits/consultorio-elegancia.json).

## 🛠️ Validação & Benchmarks Reais
1. **Conectividade & MCP (`GET /v1/satellites` + `POST /mcp/`):**
   - Todos os 5 serviços satélites (`:8765`, `:8770`, `:8785`, `192.168.18.18:3010`, `:9847`) `reachable: true` (`200 OK`); `/mcp/` listou **15 tools**.
2. **QA-Gate com `rapidocr_cuda` no `podcast-corte-1` (`65,2 s`):**
   - `leitor_de_texto: "rapidocr_cuda"`, `-15,0 LUFS`, `-1,02 dBTP`, `0` respiros, `0` quadros pretos, detectando exatamente os textos fora da zona segura `x 140..940 / y 230..1530`.
3. **E2E Completo dos 6 Módulos (`_m8_e2e_test`):**
   - `wave-cut` NVENC (`5,20 s`, `0` respiros) → `whisperx` GPU (`20,51 s`, `23` palavras) → `asset-curator` (`contact_sheet` + B-roll `5,5s` NVENC) → `bgremover` (`55,38 s`, microfone/suporte preservados) → `scene-builder` (guardrail 422 `zoom out` + compilação + `STUDIO_LOCK_SENTINEL` preservado com `"locked": true`) → `hf-renderer` GPU (`19,56 s`) → `qa-gate` (**`passou: true`**, `rapidocr_cuda`, `-14,27 LUFS`, `-1,2 dBTP`, `17,85 s`) → `storage-manager` (`HOT 67,17 MB → WARM 59,28 MB → COLD 9,41 MB → hydrate-check → PURGE_TOTAL` com registro em `data/state/purge_audit.jsonl`).
   - Histórico do `gpu-lock` comprovou serialização estrita dos 5 workloads sem sobreposição na RTX 5070.
4. **Recursos & Imagem:** `m8-media8-engine:cuda12.8` (`13,1 GB` total / `7,476 GB` únicos), ocioso em **`180,2 MiB` RAM**, `0,09%` CPU e **`0 MB` VRAM**.

## 🎯 Impacto e Resultado
- **Passo 4 concluído e em produção:** todo o pipeline local de produção de vídeo (`Passos 0 a 4`) está operando 100% containerizado na RTX 5070 sob coordenação do `media8-engine` (`:8780`) e pronto para a evolução do `background-remover` (Passo 5).
