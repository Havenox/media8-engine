# Arquitetura do Media8 Engine

A API e o gateway MCP expõem operações de projeto e de biblioteca. A engine ingere material, prepara cortes, timing de palavras e transparências, compila a timeline, envia o render para o HyperFrames e registra resultados. WhisperX, Background Remover, REA-Video, HyperFrames Studio, `hf-renderer` e o downloader executam suas operações como satélites. [API e MCP](api-and-mcp.md)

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

O `ResourceScheduler` admite jobs por pools e orçamento de recursos. O registro de jobs e lotes usa SQLite. O teto normal de `render_hf` é dois na implantação de referência. Um lease `webgl-heavy` torna o pool exclusivo e aplica reservas extras de VRAM e RAM e TTL próprio. O teto configurado volta a valer com a saída do job e a ausência de outros pesados aguardando. A classificação vem da receita/publicação de compilação. O executor entrega a composição ao `hf-renderer`. A QA técnica inspeciona o artefato entregue. A QA visual registra checkpoints, capturas e contato visual, com vereditos e teto de rodadas por revisão. [Scheduler](../src/media8_engine/scheduler.py) · [Jobs](../src/media8_engine/job_queue.py) · [QA visual](../src/media8_engine/visual_qa.py) · [Medições](benchmarks/plano-008/README.md)

O modo de checkpoints diretos do Plano 013B calcula janelas de frames na compilação e captura PNGs com o produtor HyperFrames. O lease cobre o subprocesso até a confirmação de saída. O registro de evidência confere novamente o hash da composição. O caminho `full_draft` continua disponível para composições com estado temporal que exige replay integral, planos legados e revisões cuja seleção automática retorna ao draft. [Plano 013B](implementations/plano-013b-checkpoints-diretos-e-renderer.md)

Na candidata do Plano 014, o backend S3 publica gerações imutáveis com manifesto e marcador HMAC, conteúdo SHA-256 compartilhado e um bundle Zstd. O catálogo distingue snapshots ativos e retidos. A transição verifica o corpo remoto e revalida a origem antes de liberar HOT. Uma restauração publica HOT por rename e mantém a geração de rollback. [Plano 014](implementations/plano-014-storage-warm-fiel-e-cas.md)

WhisperX e `media8-qa` usam um lease gerenciado por janela de trabalho. O lease cobre as inferências e todo o tempo em que o subprocesso mantém os modelos na RTX. A fila interrompe novos despachos da janela ao detectar outro serviço aguardando. Depois do trabalho ativo, a engine confirma a saída do processo CUDA antes de liberar o lease e reabre uma janela para os arquivos pendentes. O WhisperX confirma a saída pela API interna de sessão e a engine reconcilia um token persistido após reinício. O portão usa um subprocesso local e mantém em disco o cache de compilação do CUDA entre janelas. [Executor da janela](../src/media8_engine/resident_gpu.py) · [Plano 013A](implementations/plano-013a-observabilidade-ocr-quente-e-whisperx.md)


Na produção, `SCHEDULER_VRAM_BUDGET_MB=9500` limita a admissão da RTX 5070 e `SCHEDULER_WEBGL_EXTRA_VRAM_MB=1500` soma à base de 2.000 MB para `webgl-heavy`. A reserva de RAM extra permanece em 2.048 MB e o timeout em 3.600 s. O renderer Windows usa Chromium em hardware, com NVENC quando solicitado. Ele executa em `BelowNormal` com a coleta de memória via `tasklist.exe` desabilitada, quatro chunks globais, até dois renders e um worker interno por chunk. [Estabilização pós-deploy](implementations/plano-008-estabilizacao-pos-deploy.md)


## Ingestão de mídia e GPU primeiro

A rede e a normalização têm limites independentes. O downloader usa `nvenc_fast` durante a codificação elegível. Prefere remux para faixas conformes e registra o motivo de fallback para CPU. O perfil padrão limita o menor lado a 1080 pixels para preservar Full HD nas duas orientações. [Política e auditoria de mídia](implementations/plano-009-gpu-first-download-fhd-paralelo.md)

## Armazenamento

Os projetos em edição ficam HOT no SSD. As transições WARM e COLD são operações explícitas de storage e usam buckets S3 separados quando esse backend está ativo. O staging preserva as categorias de arquivos previstas por tier. As transferências verificam contagem, tamanhos e SHA-256 antes de eliminar a origem prevista pela transição. A hidratação devolve a composição e os arquivos preservados pelo tier de origem. Para originais que ficaram fora do snapshot, o manifesto orienta a conferência dos arquivos reintroduzidos. `purge-total` é a operação destrutiva explícita para remover um projeto de todos os tiers. [Gerenciador de storage](../src/media8_engine/storage_manager.py) · [Implantação S3](implementations/009-acoplamento-s3-rustfs-media8-engine.md)

## Fila REA e análises de série

O scheduler distingue espera de recurso de execução e concede ao REA um lease por vez. A engine persiste o ID remoto, acompanha o término e só libera o lease depois de confirmar que o job deixou de executar. Jobs de um lote cancelado deixam de ser admitidos pelo scheduler.

No modo por estágio, cada janela tem uma reserva exclusiva para o REA inteiro. A janela de áudio pode manter a mesma sessão MDX-Net entre episódios. A janela de vídeo pode ter múltiplos workers, com os IDs de cada episódio persistidos no job pai. Um pedido de outro serviço na fila interrompe novos despachos do REA. A engine espera a drenagem dos jobs ativos e o descarregamento dos processos CUDA antes de liberar a GPU. [Plano 012](implementations/plano-012-rea-otimizacao-gpu-e-lote-por-estagio.md)

O `ref-profile` de série usa `scope: series`, um manifesto ordenado e um único identificador versionado. Cada episódio aponta para um breakdown e seus artefatos. A camada interna reaproveita análises por SHA-256, revisão do REA, revisão dos modelos e opções compatíveis. Perfis individuais existentes usam `scope: single` e também podem fornecer evidência para a série. [Plano 010](implementations/plano-010-cancelamento-e-ref-profile-serie.md)


## Autorização da entrega

Em `review`, o editor aprova no chat a composição que revisou no Studio. A engine registra o aval por projeto, revisão e SHA-256 da entrada renderizável. A prévia e a captura de QA permanecem acessíveis. A entrega exige o aval no backend e o scheduler verifica a identidade novamente imediatamente antes do despacho. O `autopilot` exige autorização expressa e Visual QA válido para o hash atual. O renderer recebe credenciais apenas da engine. [Plano 011](implementations/plano-011-semver-autoupdate-e-trava-aprovacao.md)
