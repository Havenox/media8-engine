# 009 - Infraestrutura: Passo 6 — Acoplamento S3 Agnóstico (`media8-engine` ↔ `CT 121 RustFS`)

**Autor:** Eduardo Nascimento (Havenox)\
**Data:** 08/12/2026

Registro histórico do formato S3 v1. O contrato atual está no [Plano 014](plano-014-storage-warm-fiel-e-cas.md).

---

## 🚀 Desafio de Engenharia
Substituir os campos provisórios `MINIO_*` do `media8-engine` (`:8780`) pelo contrato neutro **`S3_*`** especificado pelo engenheiro do `havenoxserver` (`RustFS v1.0.7` no `CT 121 nas-s3`, `192.168.18.130:9000`, HDD 1 TB `ext4`), implementando movimentação real entre **`HOT` (SSD local)** ↔ **`WARM` (`m8studio-warm`)** ↔ **`COLD` (`m8studio-cold`)** com **política estrita de fonte única** (*remover a origem na ida e na volta somente após validação criptográfica SHA-256 + tamanho no destino*).

---

## 🧠 Estratégia da Solução
1. **Contrato Neutro `S3_*` (`config.py` + `.env` + `.env.example`):**
   - Removidas todas as referências `MINIO_*` / `minio-s3` de [`config.py`](file:///C:/Users/Havenox/aplicacoes/media8-engine/src/media8_engine/config.py) e `.env.example`.
   - Adotadas as variáveis portáteis `STORAGE_BACKEND=s3`, `S3_ENDPOINT`, `S3_REGION`, `S3_FORCE_PATH_STYLE`, `S3_ACCESS_KEY`, `S3_SECRET_KEY`, `S3_BUCKET_WARM` e `S3_BUCKET_COLD` (com credenciais mantidas apenas no `.env` não versionado).
   - `GET /health` passou a expor `storage_backend`, `s3_configured` e `s3_endpoint` (sem expor segredos).
2. **Dependência `boto3` + Suíte `pytest` no Container (`pyproject.toml` + `Dockerfile` + `docker-compose.yml`):**
   - Adicionado `boto3>=1.35.0` e `pytest>=8.0` à imagem `m8-media8-engine:cuda12.8` (mantendo `onnxruntime-gpu==1.23.2` + `CUDAExecutionProvider` + FFmpeg `h264_nvenc`).
   - Montado `./tests:/app/tests:ro` no `docker-compose.yml`.
3. **Motor `storage-manager` com Integridade Fail-Closed ([`storage_manager.py`](file:///C:/Users/Havenox/aplicacoes/media8-engine/src/media8_engine/storage_manager.py)):**
   - **Upload verificado (`HOT → WARM` / `HOT → COLD` / `WARM → COLD`):** grava `recipe/inbox_manifest.json`, `recipe/storage_state.json` e `recipe/transfer_manifest.json` (`sha256` + `size_bytes`), envia por `boto3` (`TransferConfig` multipart acima de `16 MiB` com `Metadata.sha256`), valida **`HeadObject` (`ContentLength` + `Metadata["sha256"]`)** e contagem/bytes no bucket de destino **antes** de apagar a origem no SSD ou no bucket anterior.
   - **Restauração verificada (`WARM/COLD → HOT`):** baixa para `.restoring`, valida tamanho, `Metadata["sha256"]` e todos os itens de `recipe/transfer_manifest.json`, materializa o projeto em `D:\M8StudioData\projects\<id>` e **só então** remove os objetos do bucket de origem (`_s3_delete_prefix_verified`).
   - **Correção descoberta no E2E:** `_ensure_inbox_manifest()` passou a **preservar** o histórico `recipe/inbox_manifest.json` quando o projeto retorna a `HOT` com `inbox/` vazia e volta depois para `COLD` (`hydrate-check` continua listando os brutos esperados + SHA-256).
   - **`list_all_projects` + `purge_total`:** unifica visão de `HOT` (SSD local) + `WARM`/`COLD` (buckets S3 via `Delimiter="/"`) e purga com confirmação dupla e registro em `purge_audit.jsonl`.

---

## 🛠️ Validação & Benchmarks Reais
1. **Suíte Automatizada (`docker exec media8-engine pytest -v`):**
   - **4/4 testes aprovados** em **`3,01 s`** em [`tests/test_storage_s3.py`](file:///C:/Users/Havenox/aplicacoes/media8-engine/tests/test_storage_s3.py):
     - `test_local_ssd_roundtrip`
     - `test_s3_roundtrip_moves_and_cleans_source_only_after_verification`
     - `test_s3_integrity_failure_preserves_source` *(garantindo 0 perda em erro de checksum na ida e na volta)*
     - `test_invalid_backend_and_health_contract`
2. **E2E Real na LAN contra o `RustFS v1.0.7` (`http://192.168.18.130:9000`):**
   - Projeto efêmero `_m8_s3_e2e` com arquivo binário de **`18 MiB`** *(exercitando upload/download **multipart >16 MiB** real no RustFS)* — mantendo `podcast-corte-1` e `podcast-corte-2` 100% intactos:
     - **`HOT → WARM` (`7,85 s`):** `7` objetos / `18.910.641` bytes verificados em `s3://m8studio-warm/_m8_s3_e2e` e pasta SSD removida.
     - **`WARM → HOT` (`6,12 s` via MCP `m8_storage_transition`):** `7` objetos baixados com SHA-256 conferido bit-a-bit e `m8studio-warm` limpo.
     - **`WARM → COLD` (`6,21 s`):** `5` objetos (`35.918` bytes) verificados em `s3://m8studio-cold/_m8_s3_e2e`, `18,0 MB` liberados de `m8studio-warm`; `m8_storage_hydrate_check` listou `raw.mp4` (`sha256` preservado).
     - **`COLD → HOT → WARM → PURGE_TOTAL`:** `5` objetos purgados de `m8studio-warm` e registrados em `purge_audit.jsonl`.
3. **Recursos & Saúde:**
   - Imagem `m8-media8-engine:cuda12.8`: `13,2 GB`; standby em **`107,5 MiB` RAM**, **`0,11%` CPU**, **`0 MB` VRAM** (`storage_backend: "s3"`, `s3_configured: true`).

---

## 🎯 Impacto e Resultado
- **Todos os passos do Plano 003 (Passos 0 a 6) estão concluídos e em produção!** O SSD do `Havenox-PC` opera livremente para jobs ativos enquanto o `havenoxserver` (`CT 121`) centraliza projetos `WARM` e `COLD` sob contrato S3 agnóstico.
