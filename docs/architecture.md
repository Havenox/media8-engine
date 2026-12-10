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

O registro instala pacotes versionados administrativamente, valida seus manifestos e disponibiliza instruções ao agente e arquivos de runtime ao compilador. REST e MCP oferecem catálogo e leitura da versão instalada. Os módulos de motion recebem instâncias e parâmetros, vinculam-se à timeline e determinam o perfil de render aplicável. Os eventos da revisão usam o áudio, as palavras e os dados de timeline do projeto para posicionar cenas e efeitos em frames da composição. O GSAP fixado acompanha fisicamente o projeto e é carregado por caminho relativo. [Skill Registry](../src/media8_engine/skill_registry.py) · [Módulos](../src/media8_engine/motion_modules.py) · [Eventos](../src/media8_engine/edit_events.py) · [Assets GSAP](../src/media8_engine/gsap_asset.py)

## Render, QA e scheduler

O `ResourceScheduler` admite jobs por pools e orçamento de recursos. O registro de jobs e lotes usa SQLite. O teto normal de `render_hf` é dois na implantação de referência. Um lease `webgl-heavy` torna o pool exclusivo e aplica reserva extra de RAM e TTL próprios. O teto configurado volta a valer com a saída do job e a ausência de outros pesados aguardando. A classificação vem da receita/publicação de compilação. O executor entrega a composição ao `hf-renderer`. A QA técnica inspeciona o artefato entregue. A QA visual registra checkpoints, capturas e contato visual, com vereditos e teto de rodadas por revisão. [Scheduler](../src/media8_engine/scheduler.py) · [Jobs](../src/media8_engine/job_queue.py) · [QA visual](../src/media8_engine/visual_qa.py) · [Medições](benchmarks/plano-008/README.md)

## Armazenamento

Os projetos em edição ficam HOT no SSD. As transições WARM e COLD são operações explícitas de storage e usam buckets S3 separados quando esse backend está ativo. O staging preserva as categorias de arquivos previstas por tier. As transferências verificam contagem, tamanhos e SHA-256 antes de eliminar a origem prevista pela transição. A hidratação devolve a composição e os arquivos preservados pelo tier de origem. Para originais que ficaram fora do snapshot, o manifesto orienta a conferência dos arquivos reintroduzidos. `purge-total` é a operação destrutiva explícita para remover um projeto de todos os tiers. [Gerenciador de storage](../src/media8_engine/storage_manager.py) · [Implantação S3](implementations/009-acoplamento-s3-rustfs-media8-engine.md)
