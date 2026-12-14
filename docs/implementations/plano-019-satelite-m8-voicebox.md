# Plano 019 · Satélite `m8-voicebox` (`:8795`), Paridade Total, `Brand-Kit.voice` e Reciclagem CUDA (Fase 4B)

Implantação do sétimo satélite da arquitetura **Media8**: **`m8-voicebox`** (`:8795` na LAN / `http://m8-voicebox:17493` em `m8-internal`), mantendo UI Web standalone e integração integral via **`media8-engine 1.9.0`** (`49` tools MCP, `/v1/voice/*`, Portaria FLAC/Opus e `Brand-Kit.voice`) e **`media8-engine-client 1.6.0`** (`m8.py voice`).

## Repositórios, Revisões e Armazenamento

| Componente | Repositório / Pasta | Revisão / Imagem |
| --- | --- | --- |
| Satélite `m8-voicebox` | `git@github.com:Havenox/m8-voicebox.git` (`G:\DEV\Media8\m8-voicebox` → `C:\Users\Havenox\aplicacoes\m8-voicebox`) | `d803aef1` (`m8-voicebox:cuda12.8`, CUDA 12.8 `torch 2.11.0+cu128` `sm_120`, fork de `jamiepine/voicebox` `052924ef`) |
| Engine `media8-engine` | `git@github.com:Havenox/media8-engine.git` (`1.9.0`, `MIN_CLIENT_VERSION="1.0.0"`) | Código `f6f813e` (+ docs), backup `C:\Users\Havenox\backups\media8\plano-019-20261214-042024`, rollback `m8-media8-engine:rollback-pre-plano019` |
| Cliente `media8-engine-client` | `git@github.com:Havenox/media8-engine-client.git` (`1.6.0`, `min_server_version="1.9.0"`) | `c3a932b` (`voice_cli.py`, `editar-video-m8` atualizada; `G:\media8-engine-client` mantido em `ccdde53` para auto-update) |
| Pesos HuggingFace | Volume nomeado compartilhado `m8_hf_cache` (`external: true` → `/models/huggingface`) | `Kokoro`, `OmniVoice`, `Qwen3-TTS 1.7B` já validados e persistidos |
| Estado & Mídia | `./data/*` locais em `C:\Users\Havenox\aplicacoes\m8-voicebox\data\` + `D:\M8StudioData:/data/m8studio:ro` | Perfis e presets compartilhados; gerações da engine efêmeras (`0` MB residuais pós-consumo) |

- Repositório original de referência **`G:\DEV\AI\voicebox`** preservado intacto em `052924ef` (`git status -s` vazio).
- Política **Plano 018** preservada: zero teto arbitrário em MB no satélite, apenas guarda de espaço livre real (`HTTP 507` abaixo da margem de segurança) e caminhos *zero-copy* `/data/m8studio:ro` para amostras de clonagem, efeitos `pedalboard` e dublagem.
- Política **Plano 017** preservada: operações pesadas em `/v1/voice/*` e `m8.py voice ...` suportam `request_id` idempotente, `batch_id`, polling transparente e `Ctrl+C` seguro (código `130`).

## Arquitetura de Paridade e `Brand-Kit.voice`

1. **Módulos dedicados na Engine (sem God Files):**
   - [`voicebox_client.py`](../../src/media8_engine/voicebox_client.py): cliente HTTP assíncrono tipado com propagação de `X-API-Key`, `X-M8-Scheduler-Lease` e `X-M8-Ephemeral`, recuperação de sessão após crash (`voicebox-gpu-session.json`) e cancelamento remoto no `checkpoint()` de jobs de geração e dublagem.
   - [`voicebox_service.py`](../../src/media8_engine/voicebox_service.py): orquestração de geração única e em lote em janela `ResidentGpuLane` (key `(engine, model_size)`), *bypass* CPU automático para `kokoro` / `parakeet` / `pedalboard`, publicação atômica via Portaria (`inbox` → `.flac` lossless, `hf_assets` → `.ogg` Opus), proveniência em `recipe/voice_generations.json`, limpeza `try/finally` garantida (sucesso e falha), além de **Stories**, **Dubbing** zero-copy, **Captures** e **Personalidades** (`compose`/`rewrite`).
   - [`voicebox_api.py`](../../src/media8_engine/voicebox_api.py) e [`voicebox_mcp.py`](../../src/media8_engine/voicebox_mcp.py): API REST `/v1/voice/*` e **7 tools MCP** (`m8_voice_models`, `m8_voice_profiles`, `m8_voice_generate`, `m8_voice_effects`, `m8_voice_stories`, `m8_voice_dub`, `m8_voice_captures`), elevando o catálogo de `42` para **`49` tools**.
2. **`Brand-Kit.voice` e Glossário Fonético:**
   - Suporte retrocompatível em [`editorial_schema.py`](../../src/media8_engine/editorial_schema.py) (`VoiceBrandBlock`) e [`brand_kits.py`](../../src/media8_engine/brand_kits.py) (`resolve_voice_config` e `apply_phonetic_glossary`).
   - Substituição fonética ordenada por comprimento decrescente com fronteiras seguras `(?<!\w)...(?!\w)` preservando termos compostos (ex.: `Ether` → `Éter` sem alterar `ethernet`).

## Medições na RTX 5070 e Decisão da Fase 4B (Reciclagem de Worker CUDA)

### Fase 1 (Satélite isolado — RTX 5070 `sm_120`, CUDA 12.8)
- **Smoke-test de imports:** todos os 9 backends (`omnivoice`, `qwen_tts`, `chatterbox`, `tada`, `kokoro`, `zipvoice`, `linacodec`, `onnx_asr`, `pedalboard`, `python_stretch`, `fastmcp`) e kernel CUDA validados no `/opt/venv`.
- **Execuções medidas:** Kokoro CPU (`4.52s`, `0` MB VRAM), OmniVoice + Pedalboard (`4.92s`, pico `4.801 MiB`), Qwen3-TTS 1.7B (`3.60s`, pico `7.027 MiB`, auto-unload em `45s`).

### Fase 4 e Gatilho da Fase 4B (Cutover + Prova Cruzada Standalone × Engine)
1. Na primeira medição pós-drain em produção (após inferência OmniVoice + preempção pelo `ResourceScheduler`), embora `loaded_models == []`, `active_gpu_calls == 0` e `torch.cuda.memory_allocated() == 0`, o processo `uvicorn` persistente manteve **`~780 MiB` (CUDA `10.947 -> 10.167 MiB`) / `~1.021 MiB` (`2.398 -> 3.419 MiB` no `nvidia-smi`)** alocados pelo contexto primário CUDA/cuDNN até reiniciar o processo (`docker compose restart m8-voicebox` restaurou imediatamente `2.398 MiB` usados / `10.947 MiB` livres).
2. **Decisão formal — Fase 4B ATIVADA:** como o residual excedeu o teto de `300 MiB` previsto no plano, foi implantado `m8_satellite/supervisor.py` ([repositório m8-voicebox](../../../m8-voicebox/m8_satellite/supervisor.py), `d803aef1`, sem rebuild da imagem):
   - Processo supervisor leve em `:17493` **sem importar `torch`**, consultando `nvidia-smi` diretamente para telemetria com `0 MiB` de contexto CUDA.
   - Mantém proxy reverso streaming transparente e retorna `HTTP 200` no `/health` mesmo durante janelas de reciclagem.
   - Em `POST /internal/drain` (preempção pela engine, timeout de ociosidade `M8_IDLE_UNLOAD_SEC=45s` ou preempção após uso standalone), após o worker descarregar modelos e confirmar `active_gpu_calls == 0`, se `cuda_context_active == true`, o supervisor encerra o worker filho e sobe um worker limpo em `127.0.0.1:17494`.

| Etapa da Prova Real (Pós-Fase 4B) | Evidência Medida em Produção |
| --- | --- |
| Segurança (`X-M8-Scheduler-Lease` sem `X-API-Key`) | Rejeitado com **`HTTP 401`** |
| Standalone UI com `whisperx` detendo o GPU Lock | Enfileirado no `ResourceScheduler` (`waiting=1`) e concluído após `release` (`0` OOM) |
| Lote Engine `/v1/voice/generate/batch` (2 itens `omnivoice`) | Publicação via Portaria (`hf/assets/voice/b1.ogg`, `b2.ogg`), `VRAM_warm = 4.584 MiB` |
| Preempção por `bgremover` + Reciclagem Fase 4B | `active_gpu_calls = 0`, `drain_sec = 7.39s`, `nvidia-smi = 2.633 MiB (baseline) -> 4.584 MiB -> 2.603 MiB` pós-drain (`0 MiB` CUDA residual!) |
| Saúde, Satélites, LAN UI e Resíduos pós-prova | `7/7` satélites `reachable: true`, `http://192.168.18.18:8795/` `HTTP 200`, `data/generations` = **`0` arquivos** |

## Suítes de Validação
- `m8-voicebox`: `docker exec m8-voicebox pytest -v m8_satellite/tests` → **`9 passed in 10.44s`** (inclui `test_supervisor_worker_recycling_on_drain_and_health_during_recycle` e `test_internal_personality_rewrite`).
- `media8-engine 1.9.0`: `pytest -v` isolado dentro do container de produção (`env -i` + `mktemp -d`) → **`221 passed in 55.67s`**.
- `media8-engine-client 1.6.0`: `python -m unittest discover -s tests -v` → **`43 tests OK in 29.35s`** + `m8.py check` ao vivo retornando `ok: true`, `engine_version: "1.9.0"`, `satellites_ok: true` (`7/7`).

## Referências
- [Plano 019 — Especificação completa](../plans/019-satelite-m8-voicebox.md)
- [Arquitetura](../architecture.md) · [API e MCP](../api-and-mcp.md)
- [Ficha operacional no Havenox-PC](../../../../Havenox-PC/servicos/m8-voicebox.md)
