# API REST e gateway MCP

Catálogo conferido nas declarações de [REST](../src/media8_engine/api.py) e [MCP](../src/media8_engine/mcp_gateway.py). O Swagger da instância mostra parâmetros, corpos e respostas dos modelos atuais. [Swagger local](http://localhost:8780/docs)

`GET /health` é a rota pública de saúde. Quando `API_KEY` está configurada, as rotas `/v1/` exigem `X-API-Key` ou `Authorization: Bearer …`. As rotas administrativas também exigem `X-Admin-Key`. Forneça as chaves pelo ambiente do cliente.

A partir da engine 1.2.0, compilação, render, Visual QA, QA técnica e transcrição podem devolver `performance`. A captura visual aceita `async_job=true` e `batch_id`, persistindo o resultado no job. No renderer, `events_scope` identifica o primeiro chunk quando o produtor agrega trabalho em paralelo. O scheduler oferece `wait_sec` e, para janelas GPU encerradas, `drain`, que separa o tempo até o fim do arquivo ativo e o tempo até a saída do subprocesso. O resumo do lote de transcrição agrega os arquivos medidos. [Plano 013A](implementations/plano-013a-observabilidade-ocr-quente-e-whisperx.md)

Na revisão do Plano 013B, `POST /v1/projects/{project_id}/visual-qa/capture` aceita `capture_mode=full_draft` ou `capture_mode=direct_checkpoints`. Se omitido, vale `VISUAL_QA_CAPTURE_MODE`. A evidência guarda o mesmo contrato de hash e aprovação. O resultado informa o modo executado, o motivo de fallback, frames totais e simulados, janelas de pre-roll e tempos. [Plano 013B](implementations/plano-013b-checkpoints-diretos-e-renderer.md)

Desde a `1.4.0`, as rotas de tier e os comandos atuais aceitam projetos S3 v1 e v2. A resposta pode incluir `storage_format`, `generation_id` e `provenance`. `POST /v1/storage/gc?dry_run=true` exige `X-Admin-Key`. O modo padrão lista raízes e candidatos. Marcar com `dry_run=false` respeita a flag de exclusão física e a quarentena. [Plano 014](implementations/plano-014-storage-warm-fiel-e-cas.md)

## REST

| Método | Caminho | Operação | Acesso |
| --- | --- | --- | --- |
| `GET` | `/v1/library/edit-presets` | Lista os presets e a entrada padrão. | API |
| `POST` | `/v1/library/edit-presets` | Publica um edit-preset completo. | API |
| `GET` | `/v1/library/edit-presets/{preset_id}` | Lê a versão solicitada ou resolve a versão atual. | API |
| `GET` | `/v1/library/edit-presets/{preset_id}/{version}` | Lê a versão solicitada ou resolve a versão atual. | API |
| `POST` | `/v1/library/edit-presets/{parent}/derive` | Cria uma publicação derivada e retorna o diff. | API |
| `GET` | `/v1/admin/default-edit-preset` | Lê o registro de fallback. | Admin |
| `PUT` | `/v1/admin/default-edit-preset` | Altera a seleção padrão da biblioteca. | Admin |
| `GET` | `/v1/satellites` | Consulta o estado dos satélites. | API |
| `GET` | `/v1/gpu-lock` | Consulta leases, pools e limites do scheduler. | API |
| `GET` | `/v1/scheduler` | Consulta leases, pools e limites do scheduler. | API |
| `GET` | `/v1/jobs` | Lista jobs com filtros de estado, projeto e lote. | API |
| `GET` | `/v1/jobs/{job_id}` | Lê o estado e o resultado de um job. | API |
| `GET` | `/v1/jobs/{job_id}/episodes` | Lista estado, evidência, leases e IDs remotos dos episódios de uma série. | API |
| `GET` | `/v1/batches/{batch_id}` | Lê o resumo de um lote. | API |
| `POST` | `/v1/jobs/{job_id}/cancel` | Solicita cancelamento idempotente de um job. | API |
| `POST` | `/v1/jobs/{job_id}/episodes/{episode_id}/cancel` | Cancela um episódio e mantém os demais no job pai. | API |
| `POST` | `/v1/batches/{batch_id}/cancel` | Cancela o lote e bloqueia novas submissões com esse ID. | API |
| `POST` | `/v1/gpu-lock/acquire` | Adquire lease de GPU (cancela o waiter automaticamente se o cliente HTTP desconectar na espera). | API |
| `POST` | `/v1/gpu-lock/heartbeat` | Renova o TTL de um lease standalone (`managed=false`). | API |
| `POST` | `/v1/gpu-lock/release` | Libera lease de GPU. | API |
| `GET` | `/v1/projects` | Lista projetos nos tiers disponíveis. | API |
| `POST` | `/v1/projects/{project_id}/init` | Inicializa um projeto no SSD. | API |
| `GET` | `/v1/projects/{project_id}/storage` | Lê tier, estatísticas e manifesto. | API |
| `POST` | `/v1/projects/{project_id}/storage/transition` | Em S3, grava somente v2. WARM preserva a árvore visível completa. COLD guarda a receita e, por padrão, os renders em seus caminhos originais. | API |
| `GET` | `/v1/projects/{project_id}/storage/hydrate-check` | Confere originais pelo manifesto, sobretudo para COLD e S3 legado v1. | API |
| `POST` | `/v1/projects/{project_id}/storage/purge-total` | Remove o projeto em todos os tiers mediante confirmação de slug. | API |
| `POST` | `/v1/projects/{project_id}/upload` | Envia arquivo multipart para o workspace. | API |
| `POST` | `/v1/projects/{project_id}/upload-raw` | Envia arquivo como corpo binário. | API |
| `POST` | `/v1/projects/{project_id}/media/preflight` | Confere destino, papel, espaço e identidade por SHA-256 antes do upload. | API |
| `GET` | `/v1/projects/{project_id}/files` | Lista arquivos por escopo. | API |
| `GET` | `/v1/projects/{project_id}/download` | Baixa um arquivo pelo caminho relativo. | API |
| `GET` | `/v1/projects/{project_id}/renders/{filename}` | Entrega um arquivo de render. | API |
| `POST` | `/v1/projects/{project_id}/noise-check` | Mede ruído nas fontes. | API |
| `POST` | `/v1/projects/{project_id}/wave-cut` | Processa cortes na onda e prepara vídeo. | API |
| `POST` | `/v1/projects/{project_id}/transcribe` | Transcreve e alinha palavras pelo WhisperX. | API |
| `POST` | `/v1/transcribe/audio` | Transcrição avulsa via satélite WhisperX sob `ResidentGpuLane` (usado pelo `m8-voicebox` UI e clientes standalone). | API |
| `GET` | `/v1/projects/{project_id}/words` | Entrega palavras, timestamps e cortes. | API |
| `POST` | `/v1/projects/{project_id}/word-timing` | Ajusta timestamps à forma de onda. | API |
| `POST` | `/v1/projects/{project_id}/assets/index` | Indexa os assets por SHA-256. | API |
| `POST` | `/v1/projects/{project_id}/assets/contact-sheet` | Gera a folha de contato. | API |
| `GET` | `/v1/projects/{project_id}/assets/contact-sheet.jpg` | Entrega a folha de contato pronta. | API |
| `POST` | `/v1/projects/{project_id}/assets/slice-broll` | Extrai um trecho para B-roll. | API |
| `POST` | `/v1/projects/{project_id}/cutout` | Extrai e envia o trecho para recorte de fundo. | API |
| `POST` | `/v1/ingest-url` | Inspeciona ou importa mídia pelo downloader. | API |
| `POST` | `/v1/ingest/url` | Alias da rota de ingestão e streaming. | API |
| `POST` | `/v1/rea/analyze` | Analisa ou reaproveita a referência no REA-Video conforme a compatibilidade. | API |
| `POST` | `/v1/admin/skills/install` | Instala um pacote de skill versionado. | Admin |
| `GET` | `/v1/library/skills` | Lista pacotes instalados. | API |
| `GET` | `/v1/library/skills/{skill_id}/{version}` | Lê instruções ou referência de uma versão. | API |
| `GET` | `/v1/library/ref-profiles` | Lista revisões, com filtros de publicação, SHA, `scope` ou `series_id`. | API |
| `POST` | `/v1/ref-profiles/series` | Recebe o manifesto ordenado e retorna HTTP 202 com ID do job, do lote e do perfil. | API |
| `GET` | `/v1/library/ref-profiles/{profile_id}/{revision}` | Lê o índice de uma revisão. | API |
| `GET` | `/v1/library/ref-profiles/{profile_id}/{revision}/breakdown` | Entrega o breakdown completo. | API |
| `GET` | `/v1/library/ref-profiles/{profile_id}/{revision}/files/{rel_path:path}` | Entrega um artefato autorizado da revisão. | API |
| `GET` | `/v1/library/ref-profiles/{profile_id}/{revision}/evidence` | Lê evidência por JSON Pointer. | API |
| `GET` | `/v1/library/ref-profiles/{profile_id}/{revision}/episodes/{episode_id}/{rel_path:path}` | Lê o breakdown, a transcrição ou um artefato do episódio. | API |
| `GET` | `/v1/library/brand-kits` | Lista kits da biblioteca. | API |
| `POST` | `/v1/library/brand-kits` | Publica um kit. | API |
| `GET` | `/v1/library/brand-kits/{kit_id}` | Lê um kit pelo ID. | API |
| `PATCH` | `/v1/library/brand-kits/{kit_id}` | Evolui um kit. | API |
| `GET` | `/v1/projects/{project_id}/feedback` | Lê o histórico de rodadas. | API |
| `POST` | `/v1/projects/{project_id}/feedback` | Registra feedback e aplica a ação pedida. | API |
| `GET` | `/v1/library/sfx` | Lista efeitos sonoros e trilhas suportados. | API |
| `GET` | `/v1/library/assets` | Lista assets puros versionados na Asset Library (`type`, `tag`, `q`). | API |
| `POST` | `/v1/library/assets/publish` | Publica asset via `.zip` ou promoção server-side (`from_project`). | API |
| `GET` | `/v1/library/assets/{asset_id}` | Lê o manifesto da última versão publicada na Asset Library. | API |
| `GET` | `/v1/library/assets/{asset_id}/{version}` | Lê o manifesto de uma versão imutável na Asset Library. | API |
| `GET` | `/v1/library/assets/{asset_id}/{version}/files/{rel_path:path}` | Entrega um arquivo ou preview da Asset Library. | API |
| `GET` | `/v1/library/overlay-profiles` | Lista perfis complementares (`alias`, `tag`, `brand_kit`, `q`). | API |
| `POST` | `/v1/library/overlay-profiles` | Publica um Overlay Profile imutável validando dependências e aliases. | API |
| `POST` | `/v1/library/overlay-profiles/resolve` | Resolve lista de overlays/aliases e retorna defaults consolidados. | API |
| `GET` | `/v1/library/overlay-profiles/{profile_id}` | Consulta Overlay Profile por ID ou apelido. | API |
| `GET` | `/v1/library/overlay-profiles/{profile_id}/{version}` | Consulta versão específica de Overlay Profile. | API |
| `GET` | `/v1/projects/{project_id}/voice-envelope` | Lê ou extrai a curva RMS por frame (`voice-envelope.json`). | API |
| `POST` | `/v1/projects/{project_id}/scene-compile` | Compila a receita em uma composição HyperFrames. | API |
| `GET` | `/v1/projects/{project_id}/visual-qa/artifacts` | Lista artefatos de QA visual. | API |
| `GET` | `/v1/projects/{project_id}/visual-qa/artifacts/{artifact_id}/{name}` | Entrega um artefato visual. | API |
| `POST` | `/v1/projects/{project_id}/visual-qa/verdict` | Registra veredito visual vinculado à revisão. | API |
| `POST` | `/v1/projects/{project_id}/visual-qa/capture` | Gera evidência visual no renderer. | API |
| `POST` | `/v1/projects/{project_id}/render` | Renderiza a revisão, com QA quando solicitada. | API |
| `POST` | `/v1/projects/{project_id}/qa` | Aplica QA técnica a um render. | API |


### Preflight e recibo de mídia

Inicialize ou restaure o projeto para HOT. Envie `role` (`inbox`, `asset`, `reference` ou `recipe`), `size_bytes` e `sha256` da fonte, e `filename` ou `target_rel`. O caminho em `target_rel` é relativo ao projeto. `overwrite` tem valor padrão `false`. `idempotency_key` é opcional. Repita no upload as opções de Portaria do preflight.

| Resultado | Contrato |
| --- | --- |
| `200 reused` | O índice contém uma identidade confirmada e o tamanho e SHA-256 atuais do arquivo conferem. O recibo inclui `stored_path`, que pode indicar um nome diferente do solicitado. |
| `200 upload_required` | O destino e o espaço disponível passaram na conferência. A resposta informa `target`, `subdir`, `filename`, tamanho, SHA e caminho inicial. Na primeira entrada, o caminho final depende do conteúdo. O upload revalida o destino. |
| `409 destination_conflict` | `detail` inclui `stored_path` e `stored_sha256` do arquivo em conflito. A substituição de um destino ocupado tem prioridade com `overwrite=true`. Projetos em WARM ou COLD também retornam `409`. |
| `404`, `413`, `507` | Projeto inexistente, limite de documento ou receita excedido, ou espaço insuficiente no volume de trabalho. |

`upload` e `upload-raw` aceitam `normalize=auto|off` e `ref_resolution=720p|1080p`. O padrão é `auto` com referência até 720p. `normalize=off` guarda os bytes recebidos e devolve `action=bypass`. Para autorizar a redução de precisão de um bruto marcado BT.709, passe `allow_sdr_master_transcode=true`. A proteção de HDR e Log continua vigente.

Use sempre o `stored_path` do recibo na receita, inclusive para stock e imagens geradas. O recibo traz SHA-256 e tamanho original e final, `bytes_saved`, `action` (`pass_through`, `remux`, `transcode` ou `bypass`) e, quando aplicável, `planned_action`, `master_preserved`, `color_profile`, `has_alpha`, `encoder_used` e `gpu_fallback_reason`. O render REST/MCP aceita `retain_intermediate=true` para preservar o bruto quando houver mixagem. [Plano 015B](implementations/plano-015b-portaria-de-midia.md)

Campos de cena como `bg_src`, `broll_src` e `cutout_src` são relativos a `hf/`. Nesses campos, converta o caminho publicado para essa base. Um `stored_path` de `hf/assets/capa.webp` vira `assets/capa.webp`. Preserve o nome e a extensão devolvidos pela engine.

### Download e normalização

Com `MEDIA_PORTARIA_AUDIO_POLICY=role_based`, um asset de áudio pode receber extensão `.ogg` e MIME `audio/ogg`. Em `inbox` e `reference`, PCM compatível recebe `.flac` e MIME `audio/flac`. Mídia analítica já comprimida conserva o original. `GET /health` publica a política efetiva em `media_portaria.audio_policy`. [Plano 015B.1](implementations/plano-015b1-portaria-audio-flac-opus.md)

`POST /v1/ingest-url`, seu alias `POST /v1/ingest/url` e `m8_ingest_url` usam a Portaria nos intents `save_inbox`, `save_reference` e `save_asset`. O JSON inclui os campos do recibo e os metadados do downloader em `media`. Sem política explícita, os intents de salvamento pedem a origem. `normalize=off` recusa uma variante que o satélite reporta como alterada. Para garantir identidade com uma mídia já em disco, use upload direto.

O downloader recebe `max_resolution` (`480p`, `720p`, `1080p`, `4k`/`2160p`, `source`), `max_height` e `normalize_mode`. A resolução nomeada tem precedência sobre a altura. Pode-se passar `resolution` e `mode` no JSON HTTP. `inspect` informa a resolução das faixas selecionadas e a estimativa agregada. `rea_analyze` usa `ref_resolution` quando o pedido não especifica um limite. [Plano 018](implementations/plano-018-remocao-limites-midia-e-resolucao-downloader.md)

`return` mantém o streaming binário e os headers `X-Media-*`. Use `max_resolution` e `normalize_mode` em `return` ou `rea_analyze`. A CLI `download-batch` mantém o perfil e o comportamento do Plano 009. [Política de ingestão](implementations/plano-009-gpu-first-download-fhd-paralelo.md)

### Google Drive público

As rotas a seguir exigem um projeto HOT existente e usam a autenticação da engine. `GET /health` retorna apenas `google_drive.configured` para a integração.

| REST | MCP | CLI |
| --- | --- | --- |
| `POST /v1/projects/{project_id}/drive/scan` | `m8_drive_scan(project_id, links?)` | `drive-scan <slug> [--link URL]` |
| `GET /v1/projects/{project_id}/drive/sources` | `m8_drive_sources(project_id, scan_id?, cursor?, limit?)` | `drive-sources <slug> [--scan-id ID] [--cursor CURSOR]` |
| `POST /v1/projects/{project_id}/drive/ingest` | `m8_drive_ingest(project_id, scan_id, items, request_id?, batch_id?)` | `drive-ingest <slug> --selection selecao.json` |

No scan, envie `{"links":["URL"]}` ou `{}` para atualizar fontes vinculadas. O scan lê apenas metadados e retorna `scan_id`, `catalog_revision`, `complete`, `sources`, `nodes` e `next_cursor`. Cada nó inclui `drive_file_id`, `name`, `relative_path`, `mime_type`, `size_bytes`, `md5_checksum`, categoria sugerida e recibos anteriores. Siga `next_cursor` até o final. Cursores de uma revisão anterior retornam `drive_cursor_stale`.

Envie `scan_id` e uma lista `items` com `drive_file_id`, `role` e `target_name` opcional. Papéis aceitos são `inbox`, `asset`, `reference`, `doc` e `recipe`. Mídia aceita `normalize=auto|off`, `reference` aceita `ref_resolution=720p|1080p` e `inbox` aceita `allow_sdr_master_transcode`. O servidor responde `202` com `job_id` e `status_url`. `request_id` opcional torna a submissão idempotente para o mesmo payload. Acompanhe `GET /v1/jobs/{job_id}` e cancele o lote com `POST /v1/jobs/{job_id}/cancel`. O recibo por item inclui `stored_path`, hashes, ação da Portaria e `downloaded_bytes`. Reenvie apenas os itens elegíveis que precisam de retry.

Links de compartilhamento reconhecidos em `inspect` e nos intents `save_*` vinculados a projeto recebem `drive_scan_required` no fluxo legado. `drive_export_auth_required` identifica uma exportação Workspace que exige autorização. O catálogo continua disponível e o editor pode fazer upload do documento exportado. [Projeto e contrato](plans/016-ingestao-google-drive.md)

### Inspeção do scheduler e do catálogo

`GET /v1/scheduler` expõe `vram_budget_mb`, `vram_reserved_mb`, `webgl_extra_vram_mb`, `webgl_extra_ram_mb`, `webgl_timeout_sec` e `render_hf_effective`. Em produção, `SCHEDULER_VRAM_BUDGET_MB=9500` e `SCHEDULER_WEBGL_EXTRA_VRAM_MB=1500`. Um lease `webgl-heavy` reserva 3.500 MB de VRAM, contra 2.000 MB em `dom-2d`. O campo `active[].vram_mb` reporta a reserva por lease. O scheduler aplica a mesma admissão ao renderer Windows nativo, com captura Chromium em hardware.

`GET /v1/library/skills` devolve versões individualmente em `skills[]`. O Starter Pack tem oito IDs com as versões `1.0.0` e `1.0.1`. Use `GET /v1/library/skills/{skill_id}/{version}` ou `m8_skills_read` para obter as instruções e o bridge exatos daquela versão. Um parâmetro `reference` lê o arquivo documental declarado no manifesto. [Estabilização pós-deploy](implementations/plano-008-estabilizacao-pos-deploy.md)

Os jobs expõem `waiting_resource`, `cancelling`, `wait_duration_sec`, `run_duration_sec` e os dados de cancelamento. O job pai de série inclui progresso e `rea_coverage`. O resumo do lote contabiliza todos os jobs, incluindo os estados de espera e cancelamento. [Manifestações e cobertura no Plano 010](implementations/plano-010-cancelamento-e-ref-profile-serie.md)

## Aprovação de entrega e versões

`GET /health` expõe `engine_version` e `min_client_version`. Use `GET /v1/projects/{project_id}/approve` para consultar a identidade da composição e `POST /v1/projects/{project_id}/approve` para registrar o hash revisado e a nota de aprovação. A compilação, os artefatos de composição do Visual QA e os jobs de entrega expõem `composition_hash` e `revision`.

Conflitos de entrega usam `409` com `code`, `studio_url`, `composition_hash`, `revision` e `qa_pending`. Os códigos são `approval_required`, `approval_stale`, `autopilot_authorization_required`, `visual_qa_required` e `visual_qa_blocked`. Jobs que ficaram obsoletos na fila devolvem `approval_stale` no resultado. Em MCP, conflitos imediatos vêm no resultado da ferramenta com `status_code: 409`. [Plano 011](implementations/plano-011-semver-autoupdate-e-trava-aprovacao.md)

## MCP · 56 tools

Transporte Streamable HTTP em `/mcp/`. Configure o Bearer da engine no cliente quando a chave estiver habilitada. Um `?` após o argumento indica valor opcional.

| Tool | Argumentos | Operação |
| --- | --- | --- |
| `m8_visual_qa_artifacts` | `project_id, capture?` | Consulta as evidências, ou gera a folha usando a fila do renderer. |
| `m8_visual_qa_verdict` | `project_id, verdict` | Registra um parecer visual vinculado à revisão e ao hash. |
| `m8_skills_list` | — | Lista metadados dos pacotes instalados. |
| `m8_skills_read` | `skill_id, version, reference?` | Lê instruções, bridge ou uma referência declarada pelo pacote. |
| `m8_ref_profiles_list` | `platform?, stable_id?, sha256?` | Consulta análises de referência publicadas por plataforma e ID ou por SHA-256. |
| `m8_ref_profile_read` | `profile_id, revision, pointer?, episode_id?` | Lê o índice, um breakdown ou um trecho por JSON Pointer. |
| `m8_rea_analyze_series` | `request` | Enfileira a série e retorna os IDs para acompanhamento. |
| `m8_edit_presets_list` | — | Lista os edit-presets e identifica a seleção padrão da biblioteca. |
| `m8_edit_preset_read` | `preset_id` | Lê um edit-preset por ID ou ID@versão. |
| `m8_edit_preset_save` | `document, parent?` | Publica o registro completo ou deriva uma nova publicação a partir de parent. |
| `m8_health_and_gpu_status` | — | Retorna saúde da RTX 5070, GPU Lock atual e status dos 7 serviços satélites (:8765, :8770, :8785, :3010, :9847, :8790, :8795). |
| `m8_projects_list` | — | Lista todos os projetos (HOT em SSD local + WARM/COLD em S3 ou local) com tamanhos e URL do hf-studio. |
| `m8_project_inspect` | `project_id` | Retorna o estado de armazenamento, manifestos e URL no Studio de um projeto específico. |
| `m8_noise_check` | `project_id, target_rel?` | Mede ruído de fundo (SNR dB), saturação e eco nas fontes em inbox/ ou caminho relativo do projeto. |
| `m8_transcribe_project` | `project_id, source_rel?, language?, diarize?, align_wave?` | Transcreve e alinha palavra-a-palavra no WhisperX GPU (:8770) e opcionalmente mede o início real na onda. |
| `m8_wave_cut_and_grade` | `project_id, edl_manual, grade?, limiar?` | Executa corte na onda (<0,25s), render NVENC (-g 12), color grading e detecção facial YuNet. |
| `m8_rea_analyze_reference` | `server_path?, project_id?, rel_path?, lang?` | Executa engenharia reversa de um vídeo de referência no rea-video (:8785) via server_path ou project_id+rel_path. |
| `m8_assets_contact_sheet` | `project_id` | Indexa inbox/ por sha256 e gera contact_sheet.jpg compacta para decisão semântica do agente. |
| `m8_assets_slice_broll` | `project_id, source_rel, start, duration, output_name` | Extrai B-roll contínuo em H.264 NVENC para `hf/assets/stock/`. |
| `m8_cutout_25d` | `project_id, start, duration, output_name, source_rel?, mode?, prompts?, exclude_prompts?, feather_px?, morph_close_px?, fill_holes_max_area?` | Fatia janela exata do vídeo e envia ao background-remover (:8765) com a seleção de máscara da receita. |
| `m8_scene_compile_hyperframes` | `project_id, spec, force_unlocked_only?` | Compila cenas HTML/GSAP em 3 camadas (edit-preset + Brand-Kit + overrides) preservando cenas locked. |
| `m8_project_approve` | `project_id, composition_hash, approval_note, approved_by?, acknowledge_qa_warnings?` | Registra o aval que o editor deu no chat para a revisão. |
| `m8_render_and_qa` | `project_id, quality?, output_name?, soundtrack_path?, run_qa?, visual_qa_mode?, autopilot_authorized?, authorization_note?, async_job?, batch_id?, retain_intermediate?` | Renderiza no hf-renderer GPU, aplica mixagem opcional (-14 LUFS) e valida via qa-gate. `retain_intermediate=true` guarda o bruto quando houver mixagem. |
| `m8_storage_transition` | `project_id, target_tier, keep_renders_in_cold?` | Move explicitamente o projeto entre HOT, WARM e COLD. Em S3, WARM v2 preserva 100% da árvore visível do projeto, incluindo inbox/, inbox/references/, hf/, derived/, renders/, recipe/ e diretórios vazios. Usa CAS SHA-256 e bundle Zstd 3, com verificação integral antes de liberar o SSD. WARM v2 → HOT restaura a árvore e retém a geração para rollback. COLD v2 guarda recipe/ e, por padrão, os renders em cold.tar.zst com seus caminhos relativos preservados. Com keep_renders_in_cold=False, guarda só recipe/. |
| `m8_storage_hydrate_check` | `project_id` | Confere os originais esperados pelo manifesto disponível, principalmente em COLD ou snapshots S3 legados v1. Use o resultado para orientar a reidratação manual. WARM v2 preserva integralmente o inbox/ visível e o restaura ao voltar para HOT. |
| `m8_purge_total` | `project_id, confirm, confirm_slug` | Apaga 100% do projeto. Requer confirm=True e confirm_slug == project_id. |
| `m8_project_files` | `project_id, scope?` | Lista arquivos e links de download de um projeto HOT (inbox, derived, recipe, hf, renders). |
| `m8_project_words` | `project_id, start?, end?, source?` | Retorna palavras com timestamps (onda ou whisperx) e pontos de corte do projeto. |
| `m8_brand_kits_list` | — | Lista os Brand Kits disponíveis em library/brand-kits/ com cores e herança. |
| `m8_sfx_types_list` | — | Lista os 21 tipos de SFX suportados por plano_sfx e trilhas musicais disponíveis. |
| `m8_ingest_url` | `url, intent?, project_id?, target_name?, subdir?, overwrite?, lang?, max_height?, prepare_broll?, max_resolution?, normalize_mode?, normalize?, ref_resolution?` | Inspeciona, analisa ou salva mídia no projeto. Use `stored_path` na receita. Para retorno binário use `m8 ingest-url --intent return` na CLI. |
| `m8_drive_scan` | `project_id, links?` | Descobre a árvore do Drive e grava o catálogo. |
| `m8_drive_sources` | `project_id, scan_id?, cursor?, limit?` | Lista fontes, nós e recibos anteriores. |
| `m8_drive_ingest` | `project_id, scan_id, items, request_id?, batch_id?` | Enfileira os itens escolhidos e devolve o ticket. |
| `m8_brand_kit_save` | `kit_id, name?, version?, identity_tokens?, editorial_defaults?, inherits?, colors?, fonts?, rules?, grade_preset?, editorial_directives?, avoid_rules?, reference_sources?, source_project?, reason?, overwrite?` | Cria e persiste um novo Brand Kit reutilizável em library/brand-kits/ com versionamento. |
| `m8_brand_kit_evolve` | `kit_id, reason, identity_tokens?, editorial_defaults?, colors?, fonts?, rules?, add_editorial_directives?, add_avoid_rules?, source_project?` | Evolui incrementalmente um Brand Kit existente com preferências aprendidas, incrementando versão e changelog. |
| `m8_project_feedback_log` | `project_id, note?, scope?, rule_patch?, add_editorial_directives?, add_avoid_rules?, apply_override?, promote_to_brand_kit?` | Registra ajuste da rodada em feedback_log.jsonl (aplicando override e/ou promovendo ao Brand Kit) ou consulta histórico quando note for omitido. |
| `m8_job_status` | `job_id` | Consulta o status e resultado de um job assíncrono enfileirado via ?async_job=true. |
| `m8_batch_status` | `batch_id` | Consulta resumo consolidado de um lote (`batch_id`) com totais e itens individuais. |
| `m8_job_cancel` | `job_id` | Solicita cancelamento de um job. |
| `m8_batch_cancel` | `batch_id` | Solicita cancelamento de um lote. |
| `m8_voice_models` | `action?, model_name?, async_job?, request_id?, batch_id?` | Consulta capacidades/status, baixa, carrega, descarrega, drena ou remove modelos TTS/STT/LLM no `m8-voicebox` (:8795). |
| `m8_voice_profiles` | `action?, profile_id?, project_id?, relative_path?, payload?, ...` | CRUD de perfis, clonagem zero-copy de projeto (`/data/m8studio:ro`), Voice Design, presets e efeitos padrão. |
| `m8_voice_generate` | `text?, items?, profile_id?, brand_kit_id?, project_id?, target?, ...` | Sintetiza fala única ou em lote nos 9 engines, aplica `Brand-Kit.voice`/glossário fonético e publica na Portaria (`inbox` FLAC / `hf_assets` Opus) com limpeza efêmera. |
| `m8_voice_effects` | `action?, preset_id?, project_id?, source_rel?, effects_chain?, ...` | Catálogo `pedalboard`, CRUD de presets e aplicação direta em áudios existentes de projetos HOT. |
| `m8_voice_stories` | `action?, story_id?, item_id?, project_id?, format?, chapters?, ...` | CRUD e edição de timelines multi-voz (*Stories*) com export WAV/MP3/M4B direto para projetos HOT via Portaria. |
| `m8_voice_scripts` | `action?, script_id?, block_id?, block_ids?, name?, text?, wait?, async_job?, request_id?, project_id?, format?, chapters?, payload?` | Histórias Estruturadas (`Plano 026`): padrões globais/personalizados, chunking PT-BR (2–3 frases com gate `min_chars`), fila server-side, re-geração no slot com Auto-Ripple e export via Portaria. |
| `m8_voice_dub` | `action?, dub_project_id?, project_id?, relative_path?, language?, ...` | Pipeline completo de dublagem de vídeo/áudio zero-copy (análise, tradução, encurtamento, síntese, locutores e export na Portaria). |
| `m8_voice_captures` | `action?, capture_id?, profile_id?, text?, ...` | Capturas gravadas na UI, refinamento, promoção para amostra de voz e `compose`/`rewrite` em personalidade LLM. |
| `m8_library_assets_list` | `type?, tag?, q?, latest_only?` | Lista assets versionados publicados na Asset Library central (2.5D, 3D, fontes, logos). |
| `m8_library_asset_get` | `asset_id, version?` | Lê o manifesto, hashes, capabilities e preview de um asset da Asset Library. |
| `m8_library_asset_publish` | `project_id, metadata, files_map` | Promove arquivos de um projeto HOT existente para a Asset Library central imutável (dados puros). |
| `m8_overlay_profiles_list` | `alias?, tag?, brand_kit?, q?, latest_only?` | Lista perfis complementares (Overlay Profiles) combináveis e filtráveis por alias ou marca. |
| `m8_overlay_profile_get` | `profile_or_alias` | Consulta um Overlay Profile por ID, ID@versão ou apelido (ex.: `popcine_ciclope`). |
| `m8_overlay_profile_publish` | `profile` | Publica um novo Overlay Profile imutável validando assets, skills e unicidade de aliases. |

### Voz, Dublagem e Stories (`/v1/voice/*`)

Todas as rotas `/v1/voice/*` exigem `X-API-Key` / `Bearer`. Operações pesadas (`/v1/voice/generate`, `/v1/voice/generate/batch`, `/v1/voice/profiles/{id}/samples-from-project`, `/v1/voice/audio/apply-effects`, `/v1/voice/models/download`, `/v1/voice/stories/{id}/export`, `/v1/voice/scripts/{id}/render`, `/v1/voice/scripts/{id}/blocks/{bid}/regenerate`, `/v1/voice/scripts/{id}/export`, `/v1/voice/dub/projects*`) aceitam `async_job=true&request_id=<id>&batch_id=<lote>` (Plano 017) e entregam áudio/vídeo diretamente na Portaria de Mídia. Gerações GPU entram na `ResidentGpuLane` de `m8-voicebox` enquanto engines puramente CPU (`kokoro`, `pedalboard`) rodam sem bloquear a RTX 5070. [Plano 019](implementations/plano-019-satelite-m8-voicebox.md) · [Plano 026](plans/026-m8-voicebox-historia-estruturada-e-chunking-roteiro.md)

## Catálogo de projetos e fila genérica

`GET /v1/projects` aceita `tier=all|hot|warm|cold` (padrão `all`) e `include_sizes=true|false` (padrão `true`). HOT consulta apenas o volume local. Sem tamanhos, `sizes_included=false` e `total_mb` e `breakdown_mb` são nulos. A resposta mantém `project_id`, `tier`, `path`, `backend`, `has_hf_index` e `studio_url`. Quando aplicável, `sizes_partial` e `unreadable_entries` identificam falhas nas leituras de metadados. Se o catálogo S3 estiver indisponível, o envelope HTTP 200 contém `degraded=true`, `unavailable_tiers=["WARM","COLD"]` e um aviso sanitizado em `storage_warning`.

As rotas de transcrição, corte na onda, recorte de B-roll, cutout, REA individual, captura Visual QA, render, QA e as duas rotas de ingestão URL aceitam `async_job=true&request_id=<id>` e `batch_id` opcional. O ID aceita 1 a 128 caracteres ASCII alfanuméricos ou `_.-`. O mesmo ID para projeto, operação, payload validado e lote recupera o ticket. Um payload ou lote divergente devolve `HTTP 409` com `detail.code=request_conflict`. `async_job=false` conserva a resposta síncrona. `intent=return` mantém o streaming e rejeita a fila.

No MCP, `m8_transcribe_project`, `m8_wave_cut_and_grade`, `m8_assets_slice_broll`, `m8_cutout_25d`, `m8_rea_analyze_reference`, `m8_visual_qa_artifacts(capture=True)`, `m8_ingest_url` (REA e save), `m8_qa_project` e `m8_render_and_qa` aceitam `async_job=True`, `request_id` e `batch_id`. O ticket traz `job_id`, `status` e `status_url`. Consulte `m8_job_status` e cancele com `m8_job_cancel`. Um cutout concluído ainda pode retornar `mask_review_required` no resultado do job.
