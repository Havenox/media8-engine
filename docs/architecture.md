# Arquitetura do Media8 Engine

A API e o gateway MCP expõem operações de projeto e de biblioteca. A engine ingere material, prepara cortes, timing de palavras e transparências, sintetiza e dubla áudio, compila a timeline, envia o render para o HyperFrames e registra resultados. WhisperX, Background Remover, REA-Video, HyperFrames Studio, `hf-renderer`, o downloader e o `m8-voicebox` executam suas operações como 7 satélites. [API e MCP](api-and-mcp.md)

## Perfis editoriais e precedência

| Perfil | Contrato |
| --- | --- |
| `ref-profile` | Evidência versionada obtida pelo REA-Video. Conserva o breakdown de origem, os artefatos elegíveis e um índice para o agente. O catálogo relaciona publicação, variantes e SHA-256. As revisões do analisador/modelos e as opções definem a compatibilidade de um reaproveitamento. |
| `edit-preset` | Estilo de edição publicável, com parâmetros, categoria, referências, skills e módulos. A derivação publica outro ID/versão e devolve um diff. O preset pai continua disponível. |
| `Brand-Kit` | Identidade visual do cliente e padrões editoriais por categoria. Os kits versionados convivem com leitura de kits legados. |

O agente usa a evidência do `ref-profile` e as instruções de skills para propor os parâmetros do `edit-preset` ou de uma derivação. O compilador começa com o preset selecionado. Na ausência de seleção, usa o preset configurado na biblioteca, inicialmente `media8-preset-v1@1.0.0`. A referência fica registrada como evidência para essa decisão editorial. O resolver aplica os tokens de identidade do `Brand-Kit`, os defaults da categoria e, por último, os overrides explícitos do projeto. Defaults editoriais do kit respeitam `locked_params` do preset. Um override de campo travado ou token de identidade exige `override_reason`.

A receita congela versões em `recipe/resolved-config.json` e guarda a origem e os valores descartados por campo. As recompilações usam as versões fixadas até uma seleção ou atualização explícita. As receitas antigas são migradas preservando suas escolhas conhecidas. O compilador preserva cenas manuais com `locked: true`. [Resolver de projeto](../src/media8_engine/recipe.py) · [Resolução de perfis](../src/media8_engine/edit_presets.py) · [Referências REA](../src/media8_engine/ref_profiles.py)

## Skill Registry, módulos e eventos

O registro instala pacotes versionados administrativamente, valida seus manifestos e disponibiliza instruções ao agente e arquivos de runtime ao compilador. REST e MCP oferecem catálogo e leitura da versão instalada. O Starter Pack publica oito revisões editoriais `1.0.1` e conserva as `1.0.0` para receitas fixadas. O módulo integrado `liquid-glass-card@1.0.0` monta o runtime `apple-liquid-glass@1.0.0`. Os módulos de motion recebem instâncias e parâmetros, vinculam-se à timeline e determinam o perfil de render aplicável. Os eventos da revisão usam o áudio, as palavras e os dados de timeline do projeto para posicionar cenas e efeitos em frames da composição. O GSAP fixado acompanha fisicamente o projeto e é carregado por caminho relativo. [Skill Registry](../src/media8_engine/skill_registry.py) · [Módulos](../src/media8_engine/motion_modules.py) · [Eventos](../src/media8_engine/edit_events.py) · [Assets GSAP](../src/media8_engine/gsap_asset.py)

## Render, QA e scheduler

O `ResourceScheduler` admite jobs por pools e orçamento de recursos. O registro de jobs e lotes usa SQLite. O teto normal de `render_hf` em produção é um render por vez com quatro chunks globais dedicados ([Plano 021](implementations/plano-021-serializacao-render-hf-4-workers.md)), mantendo `nvenc_fast=4`. Um lease `webgl-heavy` mantém exclusividade no pool e aplica reservas extras de VRAM e RAM e TTL próprio. O teto configurado volta a valer com a saída do job e a ausência de outros pesados aguardando. A classificação vem da receita/publicação de compilação. O executor entrega a composição ao `hf-renderer`. A QA técnica inspeciona o artefato entregue. A QA visual registra checkpoints, capturas e contato visual, com vereditos e teto de rodadas por revisão. [Scheduler](../src/media8_engine/scheduler.py) · [Jobs](../src/media8_engine/job_queue.py) · [QA visual](../src/media8_engine/visual_qa.py) · [Medições](benchmarks/plano-008/README.md)

O modo de checkpoints diretos do Plano 013B calcula janelas de frames na compilação e captura PNGs com o produtor HyperFrames. O lease cobre o subprocesso até a confirmação de saída. O registro de evidência confere novamente o hash da composição. O caminho `full_draft` continua disponível para composições com estado temporal que exige replay integral, planos legados e revisões cuja seleção automática retorna ao draft. [Plano 013B](implementations/plano-013b-checkpoints-diretos-e-renderer.md)

WhisperX, `media8-qa` e `m8-voicebox` usam um lease gerenciado por janela de trabalho (`ResidentGpuLane`). O lease cobre as inferências e todo o tempo em que os modelos permanecem na RTX. A fila interrompe novos despachos da janela ao detectar outro serviço aguardando. Depois do trabalho ativo, a engine confirma a drenagem/saída CUDA antes de liberar o lease e reabre uma janela para os itens pendentes. No `m8-voicebox`, o supervisor leve sem `torch` (`m8_satellite/supervisor.py`, Fase 4B) recicla o worker CUDA quando `cuda_context_active=true` no drain para zerar o contexto primário retido. O WhisperX confirma a saída pela API interna de sessão e a engine reconcilia um token persistido após reinício. O portão usa um subprocesso local e mantém em disco o cache de compilação do CUDA entre janelas. [Executor da janela](../src/media8_engine/resident_gpu.py) · [Plano 013A](implementations/plano-013a-observabilidade-ocr-quente-e-whisperx.md) · [Plano 019](implementations/plano-019-satelite-m8-voicebox.md)


Na produção, `SCHEDULER_VRAM_BUDGET_MB=9500` limita a admissão da RTX 5070 e `SCHEDULER_WEBGL_EXTRA_VRAM_MB=1500` soma à base de 2.000 MB para `webgl-heavy`. A reserva de RAM extra permanece em 2.048 MB e o timeout em 3.600 s. O renderer Windows usa Chromium em hardware, com NVENC pré-validado no boot e protegido contra fallback silencioso para CPU (`nvencGuardProtocol: 1`, `HF_REQUIRE_NVENC=true` e telemetria por chunk propagada em [clients.py](../src/media8_engine/clients.py)). Ele executa em `BelowNormal` com a coleta de memória via `tasklist.exe` desabilitada, quatro chunks globais dedicados, um render por vez (`PRODUCER_MAX_CONCURRENT_RENDERS=1` / `SCHEDULER_MAX_RENDER_HF=1`) e um worker interno por chunk. [Estabilização pós-deploy](implementations/plano-008-estabilizacao-pos-deploy.md) · [Plano 021](implementations/plano-021-serializacao-render-hf-4-workers.md) · [Plano 023](implementations/plano-023-blindagem-nvenc-fallback-libx264.md)


## Ingestão de mídia e GPU primeiro

A Portaria distingue trilhas e SFX em assets, onde usa Ogg Opus, de fontes analíticas, onde armazena PCM compatível em FLAC e preserva formatos já comprimidos. Os intermediários float das etapas de áudio usam scratch. Caches novos reutilizáveis de recorte e denoise usam FLAC, com leitura dos WAVs legados. [Plano 015B.1](implementations/plano-015b1-portaria-audio-flac-opus.md)

O índice `recipe/media_identity.json` registra, por projeto e papel, SHA-256 e tamanho da fonte e da variante, o caminho publicado e seus aliases. O preflight só confirma reuso após reler o arquivo em HOT. A Portaria valida o hash do corpo e prepara a variante em staging no volume do projeto. A publicação readquire o fence de storage, revalida o destino e serializa a atualização do índice. O índice acompanha o WARM v2 na árvore e permite reuso pelo SHA original após o retorno a HOT. [Plano 015B](implementations/plano-015b-portaria-de-midia.md)

O recorte base, os B-rolls e os cutouts usam `hf/assets/cut.mp4`, `hf/assets/stock/` e `hf/assets/cutouts/`. Os consumidores e as listagens aceitam a estrutura legada. O render publica a entrega por rename no volume de `renders/` após a validação. O Portão também publica nesse diretório e preserva o original durante a preparação do remux.

A rede e a normalização têm limites independentes. Os intents de projeto solicitam a fonte ao downloader e passam pelo mesmo motor dos uploads. A Portaria prefere aproveitar ou remuxar a mídia conforme. O pool `portaria_nvenc` aguarda renders ativos ou na fila, e o VP9 com alpha usa CPU limitada. O fluxo de download binário mantém os perfis originais do downloader e usa `nvenc_fast` nos encodes elegíveis. [Política de download](implementations/plano-009-gpu-first-download-fhd-paralelo.md)

## Armazenamento

O conector Google Drive lê metadados e seleciona arquivos pelo ID canônico no catálogo `recipe/source_links.json`. Download, normalização e publicação são fases independentes. A admissão de rede permite três blobs abaixo de 500 MB ou um grande exclusivo. `transfer.finalize_staged_upload` compartilha a Portaria com uploads e ingestão por URL. A publicação verifica a geração HOT e grava uma intenção recuperável no estado local antes de publicar arquivo, índice e recibo. WARM restaura o catálogo e a mídia, permitindo testar reuso antes de abrir o stream. COLD conserva o catálogo, `recipe/docs/` e `recipe/imports/`. A configuração hot-reload e a autenticação ficam atrás dos providers do conector. [Plano 016](plans/016-ingestao-google-drive.md)

Os projetos em edição ficam HOT no SSD. Em S3, desde a `1.4.0`, WARM v2 arquiva toda a árvore visível, incluindo `inbox/`, `inbox/references/` e diretórios vazios. O backend usa CAS SHA-256, bundle Zstd 3, manifesto e marcador HMAC. Verifica os bytes remotos e revalida a origem antes de liberar HOT. A restauração publica HOT por rename atômico e mantém a geração WARM para rollback. COLD v2 preserva `recipe/` e, por padrão, os renders em seus caminhos originais. [Plano 014](implementations/plano-014-storage-warm-fiel-e-cas.md)

O leitor S3 atende os prefixos v1 existentes para consulta, restauração e `purge-total`. Para originais ausentes de um snapshot legado ou COLD, `hydrate-check` confere as entradas esperadas pelo manifesto disponível e orienta a reintrodução manual. Toda gravação nova em S3 usa v2, inclusive ao converter uma geração v1 para outro tier remoto. A conversão parte dos arquivos disponíveis na geração de origem. O backend `local-ssd` segue seu contrato anterior. [Gerenciador de storage](../src/media8_engine/storage_manager.py)

## Fila REA e análises de série

O scheduler distingue espera de recurso de execução e concede ao REA um lease por vez. A engine persiste o ID remoto, acompanha o término e só libera o lease depois de confirmar que o job deixou de executar. Jobs de um lote cancelado deixam de ser admitidos pelo scheduler.

No modo por estágio, cada janela tem uma reserva exclusiva para o REA inteiro. A janela de áudio pode manter a mesma sessão MDX-Net entre episódios. A janela de vídeo pode ter múltiplos workers, com os IDs de cada episódio persistidos no job pai. Um pedido de outro serviço na fila interrompe novos despachos do REA. A engine espera a drenagem dos jobs ativos e o descarregamento dos processos CUDA antes de liberar a GPU. [Plano 012](implementations/plano-012-rea-otimizacao-gpu-e-lote-por-estagio.md)

O `ref-profile` de série usa `scope: series`, um manifesto ordenado e um único identificador versionado. Cada episódio aponta para um breakdown e seus artefatos. A camada interna reaproveita análises por SHA-256, revisão do REA, revisão dos modelos e opções compatíveis. Perfis individuais existentes usam `scope: single` e também podem fornecer evidência para a série. [Plano 010](implementations/plano-010-cancelamento-e-ref-profile-serie.md)


## Autorização da entrega

Em `review`, o editor aprova no chat a composição que revisou no Studio. A engine registra o aval por projeto, revisão e SHA-256 da entrada renderizável. A prévia e a captura de QA permanecem acessíveis. A entrega exige o aval no backend e o scheduler verifica a identidade novamente imediatamente antes do despacho. O `autopilot` exige autorização expressa e Visual QA válido para o hash atual. O renderer recebe credenciais apenas da engine. [Plano 011](implementations/plano-011-semver-autoupdate-e-trava-aprovacao.md)

## Catálogo e fila de admissão

O catálogo percorre cada projeto HOT uma vez para acumular os tamanhos. As consultas leves usam somente metadados de catálogo e a presença do índice do Studio. A leitura de catálogo S3 tem política de tempo própria e pode entrar em degradação explícita sem bloquear o acesso a HOT. Transições e GC continuam usando a política normal do storage.

A fila registra atomicamente o job e o vínculo de idempotência no SQLite, com ticket estável em reenvios. As tarefas continuam em memória e a inicialização identifica as que ficaram órfãs após um restart. Job e scheduler têm papéis distintos. O job guarda o acompanhamento, enquanto o scheduler decide a admissão e a exclusão entre operações de GPU. A CLI aguarda com GETs curtos. As ferramentas MCP podem devolver imediatamente o ticket e deixar o acompanhamento fora da chamada de submissão. [Contrato de catálogo e fila](api-and-mcp.md#catálogo-de-projetos-e-fila-genérica) · [Plano 017](implementations/plano-017-resiliencia-listagem-e-async-padrao.md)
