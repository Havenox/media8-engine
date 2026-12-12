# Plano 015 · Deduplicação HOT e Portaria de Mídia

O Plano 015B.1 está implantado na engine 1.6.1 com política de áudio `role_based` e higiene de WAVs intermediários. O cliente 1.3.1 foi publicado após a validação da engine. [Implementação do 015B.1](../implementations/plano-015b1-portaria-audio-flac-opus.md)

Investigação registrada em 12 de dezembro de 2026, a partir da engine 1.4.1 (`909cce9`) e do cliente 1.1.2 (`c035060`).

O **Plano 015B** está implantado com engine `1.6.0` e `bgremover 0.1.1`. O cliente `1.3.0` foi publicado após validar a engine. A Portaria roda em `active` com conversão Opus desativada pelo gate de alinhamento. O **Plano 015A** corresponde à engine `1.5.0` e ao cliente `1.2.0`. A ingestão de Drive pertence ao Plano 016 e o pool HOT do 015C está engavetado. [Implementação do 015A](../implementations/plano-015a-dedup-hot-e-preflight.md) · [Implementação do 015B](../implementations/plano-015b-portaria-de-midia.md)

## Decisão proposta

1. Eliminar novas cópias no projeto nos pontos de escrita comprovados. Padronizar a localização dos assets usados por HTML em `hf/assets/` e publicar o caminho canônico em receitas, ferramentas e respostas. Manter leitura dos caminhos legados e congelar o `composition_hash` de revisões aprovadas.
2. Colocar classificação, preflight e publicação na engine. Passar bytes conformes, remuxar quando só o contêiner ou o áudio exigir e recodificar por necessidade editorial. Começar em modo observação com escolha do editor para transcodes destrutivos.
3. Pilotar compartilhamento apenas em lotes cujo bruto compartilhado justifique a operação. O ganho global adicional do Plano 014 foi de 3,568 GB, frente a 7,617 GB intra-projeto. Um bruto de 15 GB copiado para 6–15 projetos representa 75–210 GB de cópias adicionais. Se o lote usar apenas uma variante de 500 MB por projeto, o ganho adicional do pool cai para 2,5–7 GB. Medir o lote real após normalização e considerar separadamente o custo de reter o master.

## HOT · Caminhos de escrita

O inventário SHA-256 releu 34.631.800.789 bytes em 8.770 arquivos de 158 projetos. Encontrou 7.616.606.363 bytes excedentes dentro de projeto e outros 3.568.489.495 bytes entre projetos, total de 11.185.095.858 bytes (32,3%). Cinco entradas ilegíveis ficaram fora dos bytes medidos. Cada grupo de SHA dentro do projeto deixa um representante canônico para fins de atribuição. Um grupo com três caminhos contribui com duas cópias excedentes, mesmo quando o mesmo conteúdo aparece em outras classes. A escolha de representante dá contabilidade consistente, sem reconstituir a ordem histórica de criação. O valor medido representa teto bruto, sujeito a referências e retenção editorial.

No excedente interprojeto, `hf/assets/stock` responde por 1,814 GB (50,8%), `inbox` por 0,633 GB (17,7%), `derived` por 0,595 GB (16,7%), outros assets HF por 0,486 GB (13,6%) e caches e auxiliares por 0,040 GB (1,1%). Um SHA pode ter papel diferente em cada projeto. O agrupamento explica o caminho que seria reutilizado, com a proveniência a cargo do catálogo. O Plano 014 registrou 11 referências diretas a `inbox/` de outro projeto e a engine v2 protege essas dependências em transições destrutivas. [Auditoria do Plano 014](014-storage-warm-fiel-e-otimizacao-nas.md) · [Código de transição](../../src/media8_engine/storage_v2.py)

| Caminho | Origem confirmada no código | Mudança proposta |
|---|---|---|
| `renders/raw_<nome>` e `renders/<nome>` | REST e MCP renderizam no primeiro e fazem `copy2` para o segundo sem trilha. Com soundtrack, o segundo é um mix e pode ser distinto. | Renderizar em staging e publicar por rename no nome entregue. Manter intermediário só para edição de áudio ou retenção solicitada. |
| `derived/brolls` e `hf/assets/stock` | `prepare_broll_asset` e `slice_continuous_broll` escrevem em derived e espelham com `copy2`. `ingest-url save_asset` passa por esse fluxo e pode incluir staging e encode GOP 12. | O asset editável nasce uma vez em `hf/assets/stock/`. Listagem e API exibem sua função lógica e aceitam o caminho legado na leitura. |
| Recorte base | `wave_cutter.run_wave_cut` copia o vídeo final e replica EDL, timeline e receita para contratos do helper e da engine. | Material único no caminho de composição, com referência explícita para os consumidores. Adaptar o contrato de caminhos do helper primeiro. |
| Cutout | REST e MCP gravam em derived e copiam o resultado para os assets de cutout. A janela de entrada, quando usada, é uma transformação. | Publicar o resultado do cutout em um único caminho, preservar perfil e metadados e reaproveitar por SHA e parâmetros. |
| Portão | `qa_gate._finish` copia a folha para `renders/portao.png` quando o helper devolve outro destino. A captura Visual QA grava PNGs de evidência ligados à composição. | Usar um destino único para folha. Separar evidências aprovadas por hash de intermediários regeneráveis, com retenção explícita. |
| Fontes, ícones, GSAP e outros assets de biblioteca | `scene_builder._sync_shared_assets` materializa assets locais para composições offline. Studio pode criar proxies em `hf/.transcode-cache` e o renderer usa cache de extração independente. | Conservar o fechamento offline para fontes e builds legados. Aplicar retenção a caches somente após distinguir proxy regenerável, item de receita e evidência. |
| Upload e legado | Mesmo destino e SHA é reconhecido após upload completo. Nomes diferentes, alvos diferentes e cópias feitas por clientes independentes escapam. `legacy_recipe` também materializa uma composição importada. | Índice de identidade por projeto e aliases com papel e origem. Tratar pares observados sem uma escrita identificável como associação, sem inferir o agente que copiou. |

[Transferência](../../src/media8_engine/transfer.py) · [REST](../../src/media8_engine/api.py) · [MCP](../../src/media8_engine/mcp_gateway.py) · [B-roll](../../src/media8_engine/asset_curator.py) · [Wave-cut](../../src/media8_engine/wave_cutter.py) · [Compilador](../../src/media8_engine/scene_builder.py) · [Visual QA](../../src/media8_engine/visual_qa.py) · [Portão](../../src/media8_engine/qa_gate.py)

### Atribuição dos bytes excedentes

| Padrão observado | Cópia identificada ou explicação | Bytes excedentes | % intra |
|---|---|---:|---:|
| `derived/cut.mp4` → `hf/assets/cut.mp4` | Espelho da base no wave-cut | 3.618.857.383 | 47,513 |
| `renders/raw_*` e entrega com mesmo nome | `copy2` no render sem trilha | 1.726.927.788 | 22,673 |
| `renders/raw_*` com backup de volume | O Portão preserva `*_antes_do_volume`, cujo SHA coincide com o raw | 1.036.593.646 | 13,610 |
| `derived/cutouts` → `hf/assets/cutouts` | Espelho explícito REST/MCP | 422.213.096 | 5,543 |
| `derived/brolls` → `hf/assets/stock` | Espelho explícito do asset curator | 330.721.148 | 4,342 |
| Cache → cache | Proxies idênticos sob chaves distintas | 133.299.570 | 1,750 |
| `hf/assets/stock` → outros `hf/assets` | Mesmo SHA com outro nome ou subpasta | 68.294.048 | 0,897 |
| `hf/assets/stock` → `hf/assets/stock` | Nomes de B-roll distintos sob a mesma pasta | 66.564.434 | 0,874 |
| `inbox/references` → `hf/assets/stock` | Referência reutilizada com bytes iguais | 57.217.735 | 0,751 |
| `inbox/references` → `derived/brolls` | A mesma referência reutilizada como B-roll | 37.671.155 | 0,495 |
| `hf/assets` → `hf/assets` fora de stock | Mídia duplicada como vinhetas com nome alternativo | 37.049.211 | 0,486 |
| `inbox` → `inbox` | Entrada igual com nomes diferentes, fora da dedup por destino | 26.513.987 | 0,348 |
| `recipe/visual-qa` | PNG de mesma captura em execuções distintas | 23.988.203 | 0,315 |
| `inbox` → `derived/brolls` | Fonte materializada sem alterar bytes | 7.005.568 | 0,092 |
| `inbox` → `hf/assets/stock` | Espelho da fonte acima | 7.005.568 | 0,092 |
| `derived` → `recipe` com mesmo nome | Artefatos do wave-cut, como mapa de palavras | 6.404.341 | 0,084 |
| `hf` → `hf` | Assets avulsos e backups do Studio | 4.220.974 | 0,055 |
| `derived/cutouts` → `hf/assets` | Cutout em caminho alternativo | 1.624.479 | 0,021 |
| `renders` → `hf/renders` | Folha do Portão espelhada | 1.606.166 | 0,021 |
| `hf/assets/stock` → `hf` | Asset com cópia no diretório da composição | 1.462.560 | 0,019 |
| Demais `recipe` → `recipe` | Artefatos editoriais com SHA repetido | 824.495 | 0,011 |
| `recipe` → `hf` | Snapshot de aprovação legado e fragmento compilado | 403.477 | 0,005 |
| `derived` → `derived` | Timeline e artefatos auxiliares do helper | 130.317 | 0,002 |
| Demais `derived` → `recipe` | Artefatos com nome diferente e bytes iguais | 7.014 | <0,001 |
| **Total intra-projeto** | **Potencial lógico antes de validação de consumidores e retenção** | **7.616.606.363** | **100,000** |

Wave-cut, raw/entrega e backup de volume concentram 6,382 GB (83,8%). Os pares com nomes diferentes mostram onde faltam aliases e dedup por SHA. Eles não identificam por si só se a duplicação veio do Studio, de um editor local ou de importação. Uma rotina de retenção também deve distinguir backup intencional, evidência de QA e cache. Recomenda-se começar pelos novos outputs das rotas comprovadas e preservar snapshots legados até que um procedimento separado valide referências e continuidade editorial.

### Opções para compartilhamento

| Opção | ROI e acoplamento | Tier, restauração e purge |
|---|---|---|
| 1. Caminho por projeto, dedup no HOT interno e CAS no WARM | Mudança menor e reversível em novos projetos. Ataca o bloco maior de bytes duplicados. | WARM v2 arquiva a árvore real e deduplica blobs conforme o contrato atual. COLD preserva receitas e renders conforme opção. PURGE segue isolamento e verificação atuais. |
| 2. Pool imutável por SHA ou namespace explícito de lote | Resolve fan-out de uma fonte em 6–15 cortes e substitui dependências diretas a `inbox/` alheio. Exige catálogo transacional, refs, pinning, GC, recuperação e controle de acesso. | Arquivar gerações com manifesto de dependências e fechamento verificado antes de soltar o vínculo. Inicialmente materializar mídia no projeto em restore/export. PURGE do projeto remove a referência e deixa o GC de blobs condicionado a ausência de raízes, leases e carência. COLD deve preservar identidade das dependências e indicar restauração parcial. |
| 3. Resolvedor HTTP ou mount somente leitura | Mount comum atende consumidores locais. Endpoint com Range/ETag é adequado ao Studio/Chromium, mas precisa de autorização por projeto e validação de URL, caches e leitores por estágio. Uma rota sozinha mantém os problemas de ciclo de vida. | Usar com a opção 2 se piloto justificar. Identificar a mídia por SHA no snapshot. O guard de referências cruzadas continua ativo para legado. |

O renderer nativo recebe uma composição sob a raiz configurada e valida limites de caminho. Studio carrega a composição sob `hf/` e usa caminhos relativos no preview. Essa fronteira justifica um arquivo canônico sob `hf/assets/` onde HTML usa a mídia. Não requer uma segunda cópia em `derived/`. Para mídia que permanece em `inbox/` e tem uso direto no HTML, o piloto deve provar um resolvedor comum ou assumir materialização explícita para export offline. Sem hardlinks, symlinks ou junctions entre 9p e NTFS. Manter cenas com `locked: true` e verificar referências, Studio, render, hash e restore antes de trocar a escrita. [Contrato WARM/COLD](../implementations/plano-014-storage-warm-fiel-e-cas.md) · [Storage](../../src/media8_engine/storage_manager.py) · [Storage v2](../../src/media8_engine/storage_v2.py)

Uma leitura adicional com o padrão do guard de dependência v2 encontrou nove pares documento/projeto de destino em um projeto de origem, todos para o mesmo inbox ainda presente. Usou documentos de até 8 MiB e excluiu os caches de runtime do Studio. O Plano 014 contou 11 ocorrências por caminho, chave e valor. As duas contagens têm unidades distintas.

O render remoto tem uma materialização transitória necessária no contrato atual. O satélite finaliza um arquivo local no spool nativo, emite um token e a engine baixa em stream para `.part.mp4` antes de publicar no projeto. No renderer observado, o token do arquivo gerado expira em cerca de duas horas com varredura periódica. Contabilizar esse trânsito fora da duplicação persistente em HOT. A cópia `raw_` → entrega que a engine faz depois do download é independente desse transporte. [Cliente interno do renderer](../../src/media8_engine/clients.py)

## Portaria · Contrato e perfis

| Perfil | Pass-through ou remux | Transcode ou exceção |
|---|---|---|
| Bruto opaco | H.264 SDR 8-bit, decodificável, cadência e timestamps aceitos, resolução e bitrates dentro da política. Remux com faststart ou encode só do áudio quando suficiente. | H.264 NVENC, começando por CQ 18–19 em piloto. Preservar dimensões de exibição e FPS de origem quando editorialmente adequados. HDR/log, master 10-bit/4:2:2, multicâmera e originais insubstituíveis pedem decisão explícita ou proxy derivado. |
| Alpha real | WebM VP9 com alpha validado nas rotas efetivamente usadas. | VP9 `yuva420p` com libvpx, orçamento CPU, validação do plano alpha e de bordas no compositor. Manter dimensão do bruto. Para overlay, até 1080 px no lado menor, sem upscale. Preservar ProRes 4444 quando for master. |
| Asset opaco | Compatibilidade comprovada e dimensões conformes. Regra adicional de lado maior e total de pixels para panoramas extremos. | Até 1080 px no lado menor, sem upscale, H.264 NVENC, GOP escolhido pelo perfil e com áudio preservado se a cena pedir. A rotina de B-roll existente remove áudio explicitamente. |
| Referência REA | H.264 ou VP9, inclusive VP9 em MP4 se o arquivo passar por probe, decode e seek no REA. Preservar cadências até 30 fps conforme perfil. | Perfil leve até 720 px no lado menor e 30 fps, H.264 NVENC para redução. Degrau para 1080p em texto pequeno, stickers, detalhe sensível ou confiança baixa. Conservar relógio e áudio. |
| Áudio e imagem | WAV PCM, formatos de áudio comprimido já conformes, PNG com alpha/logos/texto, além de fonte original quando for a única cópia. | Evitar política geral de encode com perda. Derivar FLAC quando houver aprovação e os consumidores aceitarem, ou proxy visual para imagens grandes após validar dimensões, ICC, EXIF, transparência e orçamento de pixels decodificados. |

Dos 0,804 GB de WAV medidos em 419 arquivos, 0,685 GB estão em `derived/`, 0,115 GB sob `hf/` e só 0,004 GB em `inbox/`. Dos 0,228 GB de PNG em 197 arquivos, 0,197 GB estão em `recipe/` e `renders/`, onde predominam evidências PNG e folhas de QA. A leitura do IHDR não encontrou PNG de 10 megapixels ou mais no recorte legível. A intervenção com melhor aderência aqui é retenção de derivados e evidências, observando reprodutibilidade, e um limite de pixels para inputs novos anômalos. Recodificar áudio e imagens na entrada teria alcance pequeno no estoque atual.

**Decisão por conteúdo.** Inspecionar streams, disposição, dimensões pós-rotação, SAR/DAR, bit depth, chroma, contêiner, codecs, HDR/colorimetria, duração, timestamps de apresentação, cadência e bitrate observado. Aplicar pass-through antes de remux e remux antes de transcode. Validar decode em múltiplos pontos, presença de streams e sincronização. `normalize=off` ou `--raw` explícito preserva bytes, com papel, usuário, motivo, risco de compatibilidade e resposta observável. O nome da rota `upload-raw` descreve transporte e deve continuar aceitando clientes antigos.

**Alpha.** Tags e pixel format identificam candidatos. Com VP8/VP9, forçar o decoder libvpx correspondente antes de cada entrada candidata, amostrar começo, meio, fim e mudanças de cena e verificar que há valores abaixo de opaco. Uma amostra opaca deixa incerteza em flashes de transparência. Para descartar alpha de fonte que declara canal, provar opacidade por toda a faixa ou preservar/solicitar confirmação. Validar gradação, borda, fundos claro/escuro e cor pré-multiplicada antes de liberar. A entrega opaca continua H.264 MP4.

**Cor e tempo.** HLG/PQ e BT.2020 exigem ler primárias, transferência, matriz, range, metadata HDR e override quando a origem for ambígua. Criar derivado SDR Rec.709 com tone mapping validado, preservando o master quando a entrega exigir outra gradação. Log Apple ou de câmera exige transformação de input correta e referência editorial. Nunca interpretar ausência de tags como permissão para converter log. SDR 10-bit e 4:2:2 também podem precisar de proxy para preservar margem de correção. Fazer autorrotação exatamente uma vez e manter SAR/DAR e dimensões pós-rotação. Medir deltas de PTS para distinguir VFR de metadados incongruentes. Fixar uma origem de tempo A/V e registrar o mapeamento entre PTS de fonte e quadro de edição. CFR via filtro que respeita timestamps e duplica/descarta quadros, preservando duração e offsets acordados. Verificar áudio no começo, meio e fim e manter a mesma base de tempo para WhisperX, cortes, transcrição e EDL.

### Entradas e responsabilidades

| Entrada | Hoje | Contrato proposto |
|---|---|---|
| `upload` e `upload-raw` | Multipart por `UploadFile`, raw por `Request.stream()`. Ambos hash em chunks de 1 MiB, arquivo .part, SHA esperado e rename. Multipart pode usar spool adicional antes do gravador. Limite de upload padrão zero, equivalente a sem limite. Dedupe por caminho após receber todos os bytes. | Preflight, reserva de espaço, processamento assíncrono e recibo. Raw como transporte de arquivos grandes. Manter compatibilidade para cliente legado. |
| `m8.py upload-project` | Inicializa projeto e envia brutos, assets e referências. SHA local antes do POST, segunda leitura para transmissão e nenhum preflight por identidade. | Usar o SHA que já calcula para pedir plano de upload, pular entrada já confirmada, avisar tamanho/tempo e exibir o caminho armazenado. Continua com biblioteca padrão. |
| `ingest-url` REST/MCP | `inspect`, `return`, `save_inbox`, `save_reference`, `save_asset` e `rea_analyze`. Usa stream do downloader com metadados e SHA da variante entregue. Defaults `fast` para return/asset e `edit` para os demais intents sob normalização. REA usa staging/cache de perfil. Asset pode transcodificar de novo. | Preservar contrato de `return` para automações. Nas entradas de projeto, extrair/fazer fetch uma vez e enviar bytes com metadados de origem à engine. Centralizar a decisão. Cache REA inclui perfil de Portaria e opções de análise. |
| `m8-media-downloader` | Plano 009 já limita resolução, faz probe, copia/remuxa ou transcodifica e usa lease `nvenc-fast` antes do fallback CPU. `edit` força encode e usa taxa nominal. `light` tem limite próprio de bitrate. `raw` é alias de `fast`. Proteção de alpha por pix_fmt nominal no ramo de encode, insuficiente para VP9 que se anuncia como yuv420p. | Manter downloader como extrator e transporte. A Portaria recebe original hash e codec/container de verdade. Compatibilidade pública do Plano 009 durante migração. Delegar execução ao satélite só com política versionada central e um único dono do lease. |
| `m8.py download-batch` | Baixa via ingest (intent return), grava localmente com hash e retomada por arquivo pronto e requer `ffprobe` local para validar o lote. Só vira ingest de projeto se houver outro envio. | Manter fluxo standalone. Se o destino já for o projeto, usar ingest direto e evitar viagem de volta via cliente. A dependência desse comando não precisa ser estendida ao upload. |

[API e alvos LAN](../../src/media8_engine/api.py) · [Gravador](../../src/media8_engine/transfer.py) · [Ingest URL](../../src/media8_engine/url_ingest.py) · [Plano 009](../implementations/plano-009-gpu-first-download-fhd-paralelo.md)

### Identidade, staging e scheduler

1. Resolver identidade por projeto, papel, versão de perfil e opções efetivas, incluindo bypass. Mapear `original_sha256`/tamanho para `stored_sha256`/tamanho, caminho canônico, nome de origem, parâmetros, tracks, clock, encoder, fallback e política de retenção. Para streaming por URL, distinguir bytes capturados na origem de variantes da extração. SHA de variante downstream não atesta o original.
2. Preflight autenticado aceita digest e tamanho que o cliente já calcularia. Devolver reuso apenas se existir commit compatível e verificável para aquele projeto e papel. Em miss, token curto vinculado ao escopo e à reserva. Hash do corpo sempre conferido na primeira publicação. Proteger concorrência com chave idempotente, lock de destino e trava de identidade. Mesmo SHA com função ou perfil distinto pode legitimamente gerar outro arquivo.
3. Reservar bytes, slots de upload e limite por projeto antes do corpo. Escrever a um staging controlado no volume da publicação, fora da árvore editável. Fazer probe sem lease de GPU. Renomear depois de validar bytes, streams e duração e coordenar recibo e rename com intenção durável/reconciliação. Em cancelamento, falha e crash, reaproveitar ou remover transientes por TTL após confirmar ausência de dono. Staging para 15,0 GB de entrada e 0,5 GB de saída tem pico mínimo de 15,5 GB raw, ou 30,5 GB quando há spool multipart integral coexistente, antes de margem, retenção ou versão antiga. Reservar por resultado máximo e proteger espaço livre independentemente de Content-Length.
4. Aquisição de `nvenc_fast` apenas no encode elegível e em fila com justiça e limites de I/O/CPU. Usar o scheduler comum com custo de NVDEC/VRAM quando houver decode CUDA, prioridade de render e backpressure para staging. Começar com um encode de Portaria por vez e aguardar enquanto houver render ativo ou prioritário na fila. O scheduler atual admite pools distintos quando cabem nos orçamentos, portanto a prioridade de Portaria precisa de regra explícita. Uma fila pode controlar a admissão de disco. Registrar `encoder_used` e `gpu_fallback_reason`. VP9 alpha usa pool CPU limitado. LAN, remux, hash, cópia e publicação não precisam de lease.
5. Persistir identidade versionada e aliases em metadados do projeto incluídos no snapshot WARM v2. Reidratar índice a partir deles e verificar SHA armazenado. Restore é fiel aos arquivos do estado pós-Portaria, inclusive sua procedência. Se a política descartar o original, o WARM restaura a variante, com a limitação sinalizada no recibo e no manifesto. O índice central pode acelerar as consultas, mas a perda dele deve ser recuperável.

O fence de mutação atual é compartilhado entre escritores do projeto para bloquear transições exclusivas de storage. Dois uploads ainda podem executar `dest.exists()` antes que um deles chame `tmp.replace(dest)`. O gravador limpa o `.part` em `except Exception`. Cancelamento assíncrono ou morte abrupta do processo também precisam de limpeza e reconciliação. Para a Portaria, liberar o fence entre staging e fila e readquiri-lo na publicação com revalidação de tier, destino e titularidade evita bloquear a transição de projeto durante todo o encode. [Fence atual](../../src/media8_engine/storage_guard.py) · [Gravador](../../src/media8_engine/transfer.py) · [Scheduler](../../src/media8_engine/scheduler.py)

Um preflight autenticado em `/v1/projects/{project_id}/media/preflight` pode receber destino lógico, nome, tamanho, digest, papel e `normalize`. A resposta informa reuso com recibo, autorização temporária de upload, ou conflito de destino. O upload com processamento assíncrono responde com job consultável. O recibo final leva os dois SHAs, ação `pass_through`, `remux`, `transcode` ou `bypass`, perfil, tamanho, caminho e proveniência. Idempotência exige que respostas de reuso apontem para mídia publicada, inclusive após restore. Coalescer tentativas simultâneas para o mesmo trabalho e reportar mudança de identidade em um mesmo path como conflito. Se `camera.mov` virar `camera.mp4` e esse destino já pertencer a outra fonte, manter o vínculo existente e exigir outro nome ou substituição explícita. Um upload interrompido pode voltar a usar a chave idempotente, com reenvio integral na primeira versão do protocolo. Retomada em offset exige confirmação do prefixo já recebido e pode ser adiada.

Ethernet do host negociou 1 Gbps. Para 15 GB decimais o limite ideal é 120 s e a 100–115 MB/s seriam 130–150 s para o corpo. Hash local é leitura adicional e, em geral, sequencial antes do upload. Esses valores são estimativas, sem medição de ponta a ponta entre máquinas. Aderência depende de onde o cliente lê, throughput real da LAN, staging 9p, criptografia e concorrência. Cliente com biblioteca padrão deve avisar tamanho/estimativa e usar preflight. Pré-transcode opcional só para um vínculo lento ou fonte enorme com consentimento editorial e FFmpeg local explicitamente instalado.

### Consumidores e preservação de alpha

| Consumidor | O que a leitura faz | Contrato para liberar a Portaria |
|---|---|---|
| HF renderer | `@hyperframes/engine/dist/services/videoFrameExtractor.js` seleciona libvpx para codecs que podem armazenar alpha antes do `-i`, independentemente da tag. Extração normal, ranges e último quadro compartilham a seleção. `chunk-worker.mjs` usa producer, e concat/stitch não é leitor de asset alpha. | Garantir PNG/transparência no caminho de extração e composição e testar Chromium direto. Distinguir FFmpeg para extrair frames e Chromium para rasterizar de decode direto pelo navegador. |
| HF Studio | Preview no Chromium, proxy em cache local `hf/.transcode-cache`. O proxy VP8 com transparência escolhe decoder de alpha antes do `-i`. O proxy H.264 e o still JPEG são saídas opacas. Server transmite render remoto pelo renderer. | Testar a seleção da variante de proxy a partir da mídia real, seek com Range, still, reload e compile preservando cenas travadas. |
| B-roll, cena e entrega na engine | `asset_curator` thumbnails em JPEG, fontes de B-roll, `video_encode.cutout_window`, `scene_builder._extract_last_frame` e helpers de contato, tracking, grade e montagem leem FFmpeg sem decoder VP9 dedicado em suas entradas genéricas. `motion_modules.has_alpha` usa metadado. | Thumbnails JPEG e análise RGB podem achatar de forma explícita. Último quadro PNG, cortes e filtros que produzem camada precisam de decoder apropriado e formato/encoder que carregue alpha, ou de roteamento para perfil opaco com rejeição clara. Incluir decoder por input, nunca como opção global depois do `-i`. |
| Bgremover | `engine/probe.py` decodifica frames para RGB24 por contrato de segmentação, sem honrar máscara anterior. `engine/encoder.py` monta RGBA em fluxo raw, lê fonte para áudio em um caminho, usa concat copy quando possível e tem fallback que decodifica clipes com `-i` simples. | Fixar a concat por codec antes de cada entrada e provar alpha após fallback. Para mídia já com alpha, preservar bypass ou multiplicar máscara original pela nova de modo explícito. RGB24 sozinho não transporta máscara. |
| REA 0.2.0 | `media.py` lê FFmpeg, com decode CUDA elegível e fallback CPU, faz seek, extrai still e PCM. `shots.py` trabalha com thumbs de 96 px. `packaging.py` usa OCR RapidOCR em frames de largura até 1280 paisagem ou 720 retrato, OpenCV para inspeção de render. MDX e Whisper recebem áudio decodificado, e resultados dependem desse sinal e do relógio. | Só aceitar referências com visual opaco, ou fornecer composição com fundo definido. Fazer escalonamento de 720p para 1080p por detalhe/OCR e conferir áudio idêntico quando for possível copiar. |
| WhisperX e wave-cut | WhisperX e análise PCM dos helpers extraem áudio. Wave-cut também faz render/crop em H.264, ffmpeg/grade e alterna ramos de áudio e vídeo. | Alpha não se aplica a comandos só de áudio. Validar offsets, duration e timebase/EDL quando houver normalização VFR. Caminho de edição RGB/H.264 precisa de composição opaca explícita se houver entrada transparente. |
| Visual QA e Portão | Visual QA consome PNGs de checkpoints e monta folhas, com amostragem de render em ramo legado. `portao.py` mede preto/áudio e pode remuxar vídeo ao ajustar volume. | QA do vídeo entregue é opaco. Preservar PNG de referência vinculado ao hash e aplicar blackdetect só após compor sobre o fundo final. |

[Encode da engine](../../src/media8_engine/video_encode.py) · [Motion modules](../../src/media8_engine/motion_modules.py) · [Wave-cut](../../src/media8_engine/wave_cutter.py) · [Portão](../../vendor_helpers/portao.py)

O mapa de mudanças por chamada é o seguinte.

| Operação FFmpeg | Ação |
|---|---|
| Engine `asset_curator.build_contact_sheet` e amostras JPEG em `contact_sheet` e `conferir_dados` | Definir fundo quando fotografar fonte alpha. O JPEG final não mantém máscara. |
| Engine `scene_builder._extract_last_frame` | Decoder libvpx antes do input VP9 quando o PNG deve ser transparente. Garantir formato RGBA no downstream. |
| Engine `asset_curator.encode_broll_gop12`, `video_encode.cutout_window`, `grade`, `render_cut` e `texto_na_tela` | Rotas opacas ou compostas. Uma janela H.264 feita antes do bgremover perde a máscara original. Se a função passar a produzir uma camada alpha, selecionar decoder, filtros e encoder alpha no mesmo patch. Em `render_cut` isso inclui o probe de frame, passagens de corte e múltiplas entradas de overlay. |
| `face_layout`, `rastrear_rosto`, Visual QA e blackdetect do Portão | Análise visual sobre RGB, preview composto ou render entregue. Definir fundo para análises de fontes alpha. A montagem de PNG de checkpoint já recebe pixels compostos. |
| `edit_events`, `corte_por_onda`, `voz_check`, `speech_regions`, `denoise`, `efeitos`, extração de áudio WhisperX e parte de `mixar_trilha` | Entradas só de áudio ou filtros PCM. Não selecionar decoder de vídeo. Quando a mistura remuxa vídeo em copy, preservar container compatível e streams. |
| Bgremover `extract_frame_rgb`, `iter_video_frames_rgb` | Para preservar a máscara de entrada, introduzir ramo RGBA. Somente trocar o decoder continuaria entregando RGB24. |
| Bgremover `AlphaVideoWriter` e concat copy | O writer recebe frames RGBA por pipe e lê apenas áudio da fonte. Concat copy deve validar sidecar e o resultado, sem decodificar. |
| Bgremover concat com filtros | Antes de cada `-i` dos clipes VP9, selecionar libvpx. Manter a máscara até a saída e validar mistura de perfis. |
| HF `videoFrameExtractor`, checkpoint worker, chunk worker e concat final | Extração compartilha decoder por codec. Checkpoints e chunks delegam ao producer. A concat final MP4 copia saídas já codificadas e não lê WebM da composição. |
| HF Studio transcode de proxy e thumbnail | Caminho de proxy transparente usa decoder explícito. Validar metadados e roteamento. O thumbnail JPEG usa o caminho opaco. |

[Snapshots de cena](../../src/media8_engine/scene_builder.py) · [Captura visual](../../src/media8_engine/visual_qa.py) · [Helpers de render](../../vendor_helpers/render_cut.py) · [Mapa de áudio](../../src/media8_engine/edit_events.py)

O cliente interno do bgremover declara `video/mp4` no multipart mesmo quando o caminho é WebM. A Portaria deve levar tipo efetivo e extensão coerentes para o satélite e manter o probe como fonte de verdade. A revisão proposta também precisa preservar o contrato editorial que vincula preview de máscara e entrega ao mesmo hash. [Chamada ao bgremover](../../src/media8_engine/clients.py)

## Fases e critérios de decisão

| Fase | Go proposto | No-Go ou saída |
|---|---|---|
| 015A · Prevenção interna e preflight | Medir writes evitados por rota. Retry concorrente converge para um arquivo e interrupção mantém estado consistente. Projetos legados continuam abrindo e WARM v2 restaura bytes, caminhos e metadados pós-publicação. | Caminho legado ausente, composição aprovada alterada, entrega parcial ou falso acerto de SHA. |
| 015B · Portaria em observação e piloto | Probe e classificação sem recodificar inicialmente. Depois pilotos explícitos com igualdade de áudio, A/V estável, alpha validado e qualidade após segundo encode, incluindo 4K de movimento real. | Perda de master sem assentimento, CFR/VFR/rotação incoerentes, alpha preto, HDR lavado ou bloqueio de render. Rever OCR e escala antes de default 720p. |
| 015C · Compartilhamento de lote | Projetos suficientes para justificar custo e tempos de troca de tier. Provar restauração após remoção de outro membro e que GC/purge respeitam handles, manifests e rollback. | Pool global sem dados de reutilização ou que introduza dependências cujo rollback dependa de outro projeto ativo. |

Para o 015B, o operador deve decidir quais mestres podem ser substituídos por variantes, quando a edição exige 1080p no REA, qual retenção se aplica a intermediários e evidências e qual orçamento de disco usar para a normalização.

## Ensaios isolados

RTX 5070 de 12 GB, driver 621.24, Core i5-14400F, FFmpeg 8.1.1 (Gyan) no Windows. Por ensaio de GPU, a chamada a `/health` do renderer, `/v1/scheduler` e `/v1/jobs` em produção confirmou zero renders, chunks, leases, jobs na fila ou em execução. Os endpoints do REA e do downloader também permitiram verificar trabalhador REA, fila e downloads. O código de espera consulta novamente a cada 20 s em caso de atividade, com limite de 15 min.

O bruto pesado sintético foi ProRes HQ 1920×1080 a 30 fps e 12 s, 350.618.374 bytes. Inclui bordas, texto pequeno, ruído leve, movimento, duas mudanças abruptas aos 4 e 8 s e áudio PCM. NVENC usou `-preset p5 -tune hq -rc vbr -b:v 0` com as opções de CQ, GOP e B-frames da tabela. VP9 usou `-deadline good -cpu-used 4 -row-mt 1 -threads 8 -crf 22 -b:v 0 -g 120`. O encode de bruto mediu FFmpeg total, inclusive decode ProRes software, filtros e áudio. CPU é tempo acumulado de usuário+sistema do processo FFmpeg. GPU é pico global amostrado, separado em GPU, NVENC, NVDEC e VRAM, com resolução temporal limitada para encodes de cerca de 1 s. O tamanho inclui contêiner e áudio, com MB decimais.

Para qualidade medimos SSIM, PSNR e VMAF contra o bruto com formato comum YUV 4:2:0 de 8 bits e alinhamento por índice de quadro, após verificar 360 quadros em ambas as pontas. Para 720p o comparador é o ProRes escalado com Lanczos. Este ensaio informa compressão e fidelidade de uma primeira geração SDR. A garantia editorial para 4K, cenas naturais, captação HDR e segunda geração depende do piloto 015B.

O HyperFrames usou `@hyperframes/producer` 0.10.21, Chromium Headless Shell 158.0.8127.88, BeginFrame Windows e GPU em clone efêmero do runner da produção, porta loopback 19487. Composição fixa de 12 s, 1280×720 a 30 fps, um vídeo 1080p, áudio silenciado e mesma configuração de saída draft MP4 com dois workers. Captura pelos checkpoints reais do serviço, em três janelas de cinco quadros por asset nos frames 100, 198 e 349, com quatro frames de preroll por janela. O teste direto de `HTMLVideoElement.currentTime` mede separadamente seek do navegador, sem a extração prévia de imagens que o producer usa. Os ensaios com cache já preenchido devem ser interpretados como reedição, com cache efêmero igual para todas as variantes.

### Compressão e fidelidade

| Perfil | Parede (s) | MB | MB/min | CPU FFmpeg (s) | Pico GPU/NVENC/NVDEC (%) | Pico VRAM (MiB) | SSIM | PSNR (dB) | VMAF |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| H.264 CQ18 GOP 15 B0 | 1,447 | 24,44 | 122,2 | 11,20 | 10/100/3 | 2180 | 0,985505 | 47,44 | 99,18 |
| H.264 CQ19 GOP 15 B0 | 1,219 | 24,50 | 122,5 | 11,22 | 10/100/2 | 2179 | 0,985511 | 47,46 | 99,19 |
| H.264 CQ18 GOP 30 B0 | 1,266 | 24,47 | 122,3 | 10,89 | 10/100/3 | 2179 | 0,985344 | 47,45 | 99,18 |
| H.264 CQ19 GOP 30 B0 | 1,320 | 24,46 | 122,3 | 11,03 | 9/100/3 | 2179 | 0,985344 | 47,46 | 99,19 |
| H.264 CQ18 GOP 30 B2 | 1,343 | 24,56 | 122,8 | 11,20 | 10/100/3 | 2219 | 0,985000 | 47,22 | 99,09 |
| H.264 CQ19 GOP 30 B2 | 1,346 | 24,42 | 122,1 | 11,14 | 10/100/3 | 2219 | 0,984988 | 47,24 | 99,10 |
| H.264 CQ19 GOP 120 B2 | 1,330 | 24,21 | 121,1 | 11,17 | 11/100/2 | 2219 | 0,984843 | 47,23 | 99,10 |
| VP9 CRF22 GOP 120 | 19,051 | 16,09 | 80,4 | 121,22 | 5/0/9 | 1996 | 0,985563 | 46,54 | 98,71 |
| REA sintético 720p H.264 CQ23 GOP 60 B2 | 1,658 | 6,99 | 34,9 | 12,08 | 5/42/3 | 2177 | 0,991324 | 47,13 | 98,75 |
| REA sintético 720p VP9 CRF22 GOP 120 | 9,779 | 6,98 | 34,9 | 61,00 | 5/13/5 | 1996 | 0,991210 | 47,03 | 98,64 |

O H.264 da primeira geração saiu cerca de 14× mais rápido que VP9 na comparação GOP 120 B2, com arquivo 50,5% maior. A diferença de VMAF alinhado foi de 0,38 ponto. CQ 18 e CQ 19 ficaram próximos em tamanho e fidelidade nesta fonte. O pequeno delta de tamanho entre GOPs não deve ser transportado para clipes longos com câmera estática, ruído ou movimento diferente.

O primeiro cálculo de VMAF do VP9 1080p deu 74,94 quando ambos os fluxos entraram no comparador com seus timestamps originais. O WebM e o MOV tinham bases de tempo diferentes. Após verificar os 360 quadros e alinhar as duas sequências de 30 fps por índice, a pontuação foi 98,71. Medir pela linha do tempo original continua obrigatório para VFR e validação de sincronismo. O alinhamento por índice foi apenas para comparar qualidade pixel a pixel neste par CFR controlado.

NVENC é a primeira escolha para criar variantes opacas de uso geral. VP9 opaco já conforme pode permanecer elegível em referência REA ou onde haverá reuso direto comprovado. Há uma economia de armazenamento relevante em 1080p que poderia justificar um perfil opcional para mídia com baixa frequência de seek. O resultado sintético 720p mostrou bytes quase iguais entre os perfis escolhidos e favoreceu H.264 no tempo de preparação.

Como controle de segunda geração, codificamos uma saída H.264 NVENC p5 a 10 Mb/s alvo, 14 Mb/s de pico, GOP 60 B2 e sem áudio. Parâmetros iguais para entrada direta do ProRes e para cada intermediário GOP 30 B2 da Portaria. Essa é uma simulação de encode final, sem efeitos de composição.

| Entrada do encode final | Parede (s) | MB | SSIM | PSNR (dB) | VMAF vs. ProRes |
|---|---:|---:|---:|---:|---:|
| ProRes direto | 1,511 | 15,538 | 0,984747 | 45,92 | 98,44 |
| Intermediário CQ18 | 1,369 | 15,513 | 0,983839 | 45,20 | 97,88 |
| Intermediário CQ19 | 1,366 | 15,514 | 0,983804 | 45,22 | 97,91 |

Nesta fonte, uma geração intermediária custou aproximadamente 0,53–0,56 ponto de VMAF e 0,70–0,72 dB. O CQ menor não trouxe vantagem mensurável no resultado final dessa amostra. No piloto, comparar master direto e variante em gradientes, pele, movimento, texto e material com correção de cor.

### Alpha real

O fixture de 640×360 a 30 fps contém um gradiente de alpha e 90 quadros. ProRes 4444 ficou com 5.408.244 bytes. A conversão em 1,184 s para VP9 WebM com `yuva420p` e `-auto-alt-ref 0` produziu 12.171 bytes, redução de 99,77% neste padrão quase estático. A razão de compressão não representa um recorte com cabelo e textura em movimento. O decoder VP9 padrão do FFmpeg respondeu `Requested planes not available` no `alphaextract`. Com `-c:v libvpx-vp9` antes do `-i`, o primeiro frame revelou valores 0–255, 195 níveis distintos, 29.160 pixels transparentes e 131.040 opacos.

O endpoint de checkpoint retornou o frame 45 de 90 em 13,905 s com cinco quadros simulados e um rasterizado. No PNG composto sobre verde `(16, 204, 36)`, três pixels da mesma linha foram verde intacto `(16, 204, 36)`, borda parcial `(75, 168, 34)` e região opaca `(228, 78, 29)`. Isso prova preservação na extração e na composição Chromium do renderer.

O mesmo Chromium, decodificando o WebM diretamente em uma tag `video` e copiando para canvas transparente em 1,5 s, devolveu alpha `[0, 72, 255, 255]` nos pixels x = 0, 150, 350 e 620 na linha 120. A confirmação inclui valores transparentes, semitransparentes e opacos.

### HyperFrames · Render, checkpoints e seek

15 renders retornaram H.264 NVENC, 360 quadros e 12 s de duração por saída. Cada rodada registrou três checkpoints válidos por variante. O primeiro render de cada asset preencheu o cache de extração e os dois seguintes o reutilizaram. As três rodadas foram em ordem direta, inversa e direta. A captura de checkpoints veio após o render respectivo e encontrou o cache preenchido.

| Entrada | Render por rodada (s) | Mediana render (s) | Checkpoints por rodada (s) | Mediana checkpoints (s) | Extração no primeiro chunk (ms) | Seek direto Chromium p50 / p95 (ms) |
|---|---|---:|---|---:|---|---|
| H.264 CQ19 GOP 15 B0 | 22,50 / 21,64 / 24,08 | 22,50 | 26,74 / 26,15 / 27,10 | 26,74 | 1171 / 12 / 13 | 46,45 / 63,6 |
| H.264 CQ19 GOP 30 B0 | 25,74 / 23,56 / 24,35 | 24,35 | 26,61 / 29,48 / 28,18 | 28,18 | 1178 / 13 / 13 | 72,45 / 106,2 |
| H.264 CQ19 GOP 30 B2 | 22,73 / 22,48 / 21,75 | 22,48 | 26,22 / 26,92 / 26,58 | 26,58 | 1206 / 13 / 11 | 89,30 / 127,7 |
| H.264 CQ19 GOP 120 B2 | 22,90 / 21,40 / 21,27 | 21,40 | 27,04 / 26,51 / 27,15 | 27,04 | 1226 / 14 / 13 | 278,95 / 422,7 |
| VP9 opaco CRF 22 GOP 120 | 24,01 / 23,24 / 23,18 | 23,24 | 29,87 / 28,07 / 27,67 | 28,07 | 1660 / 195 / 200 | 192,10 / 294,5 |

O seek interno reportado pelo producer ficou em cerca de 2 ms de mediana para todas as variantes. O seek direto mediu 30 eventos `seeked` por variante, com 15 posições alternadas em duas passagens e ordem inversa na segunda. A mediana de 46,45 ms com GOP 15 B0 equivale a cerca de 6× de ganho no seek direto em relação a GOP 120 B2. Essa mesma variante custou 1,17% a mais de bytes (1,41 MB/min) nesta fonte. No render inteiro ela ficou 5,2% acima da mediana de GOP 120 B2. Nos checkpoints as medianas diferiram apenas 0,30 s. O ganho de seek direto se aplica ao scrub no navegador e não apareceu como ganho consistente no pipeline de extração, captura e encode.

Manter GOP da fonte conforme na Portaria. Para assets transcodificados sob demanda de edição interativa, pilotar GOP 30 B0 como compromisso de latência e manter GOP 15 B0 como perfil de scrub intensivo. Antes de adotar um default mais curto no Studio, repetir em mídia longa, medir o proxy e avaliar o custo por minuto em fontes naturais. Para o renderer sozinho, os dados não justificam reencodar brutos só por GOP.

### REA · Referências 1080p e 720p

Além da fonte sintética, foi usada uma referência real H.264 vertical de 1080×1920, 23,976 fps, 53,35 s e 18,53 MB lida de `inbox/references/`. A amostra de 12 s foi uniformizada a 30 fps em ProRes no scratch para comparar exclusivamente os perfis 720p. As duas variantes reais conservaram o mesmo AAC por stream copy e foram empacotadas em MP4. A variante sintética VP9 também foi remuxada em MP4 com o AAC da variante sintética H.264 antes de alimentar o REA.

| Conversão da amostra real | Parede (s) | MB | MB/min | CPU FFmpeg (s) | Pico GPU/NVENC/NVDEC (%) |
|---|---:|---:|---:|---:|---:|
| 720×1280 H.264 NVENC CQ23 | 1,162 | 3,263 | 16,32 | 8,33 | 9/64/2 |
| 720×1280 VP9 CRF22 | 9,480 | 1,953 | 9,76 | 55,05 | 4/0/4 |

O VP9 usou 40,2% menos bytes e levou 8,2× mais tempo nesta referência real. O dado favorece preservar VP9 720p já disponível quando passa no probe e na validação editorial. Para criar um derivado de entrada rapidamente, favorece NVENC quando a economia de 1,31 MB em 12 s não justificar o custo de CPU.

O ensaio chamou `video_info`, `build_track`, `detect_shots`, `ocr_pass` e `extract_audio` na imagem real do REA 0.2.0, com cópia do código montado em produção, filesystem de contêiner somente leitura, rede desabilitada e scratch exclusivo. Também fez três seeks e leituras com OpenCV por arquivo. Cada entrada retornou todos os 360 quadros. Houve duas passagens, uma com o decode CPU padrão do serviço e outra com NVDEC solicitado. OCR RapidOCR usou CUDA nas duas.

| Fonte e perfil | Eventos além do início | Track CPU / NVDEC solicitado (s) | Ocorrências OCR | Confiança média CPU / NVDEC | OCR CPU / NVDEC solicitado (s) |
|---|---|---:|---:|---:|---:|
| Sintética ProRes 1080p | Cortes 120 e 240 | 3,032 / 3,124 | 32 | 0,983 / 0,983 | 65,577 / 12,771 |
| Sintética AVC 720p | Cortes 120 e 240 | 0,347 / 0,785 | 32 | 0,933 / 0,959 | 1,021 / 1,276 |
| Sintética VP9 720p MP4 | Cortes 120 e 240 | 0,686 / 0,703 | 32 | 0,929 / 0,947 | 1,056 / 1,367 |
| Real ProRes 1080p | Flash 209 | 2,079 / 2,200 | 34 | 0,979 / 0,979 | 1,539 / 1,577 |
| Real AVC 720p | Flash 209 | 0,352 / 0,891 | 34 | 0,978 / 0,981 | 1,335 / 1,581 |
| Real VP9 720p MP4 | Flash 209 | 0,324 / 0,749 | 34 | 0,976 / 0,978 | 1,325 / 1,553 |

O primeiro OCR de cada passagem inclui a inicialização dos modelos. ProRes permaneceu em CPU quando NVDEC foi solicitado. As quatro entradas AVC/VP9 ativaram NVDEC na segunda passagem, sem fallback. Para estes clipes curtos o custo de inicialização e transferência do decode por GPU anulou o benefício em relação a CPU na maioria das variantes. Os 18 seeks OpenCV por passagem tiveram sucesso.

No decode CPU padrão, as duas variantes reais reconheceram as mesmas 34 ocorrências entre si e 33 de 34 coincidiram exatamente com os textos da referência 1080p, comparando o multiconjunto textual sem levar em conta a posição. Na fonte sintética, AVC e VP9 720p coincidiram entre si em 29 de 32 e com a referência 1080p em 22 e 21, respectivamente. Na passagem NVDEC, os pares reais tiveram 33 de 34 em comum entre si, e coincidiram com a referência em 34/34 e 33/34 para AVC e VP9. O par sintético continuou com 29/32 em comum. Esses números medem concordância com uma referência de maior resolução. A concordância não é um gabarito de OCR. O mesmo número de detecções mascara diferenças de texto.

Os dois MP4 720p produziram o mesmo SHA-256 de PCM de 16 kHz em cada amostra. Na amostra real, o PCM também coincidiu com o 1080p. Ambos os pares tiveram 192.171 amostras. O PCM do ProRes sintético, anterior à compressão AAC, tinha 192.000 amostras, diferença de 10,7 ms de comprimento. As etapas completas MDX-Net e Whisper foram analisadas em código. O ensaio confirma igualdade dos insumos nas variantes 720p com AAC compartilhado. Testes de precisão de transcrição e stems, textos de poucos pixels, VFR e referências longas continuam critérios do piloto.

## Integridade e purga

O inventário de arquivos comparou caminhos, tamanhos, mtimes e SHA-256 dos bytes legíveis, com as mesmas cinco entradas indisponíveis nos dois lados. As leituras solicitaram supressão da atualização de atime por handle. Atime não foi usado como evidência de igualdade. SQLite foi inspecionado em modo somente leitura, sem sidecars WAL ou SHM presentes. No RustFS a assinatura cobre chave, tamanho, ETag e data de modificação via listagem S3. Os testes usaram fixtures e volumes de scratch próprios.

| Item | Pré-auditoria | Pós-auditoria | Comparação |
|---|---|---|---|
| HOT | 158 projetos, 11.179 entradas legíveis, 8.770 arquivos, 34.631.800.789 bytes e cinco entradas indisponíveis | Mesmas contagens e mesmas cinco entradas | Zero diferenças no inventário, assinatura `7bc7dd6843470f092921d5e1df53b60ffd71ff2868e68600803e046ac14c8dda` |
| Biblioteca | 5.167 entradas, 4.897 arquivos e 1.540.656.950 bytes | Inventário idêntico, incluindo ref-profiles e Brand-Kit | Zero diferenças, assinatura `bb275b913cf862ec565eeabdd6c945ee84c73a9e0d3b364d1aa4b689bb24263c`. Subárvores com 4.718 e 36 entradas, incluindo suas raízes |
| SQLite e diretórios de runtime da engine | 628 jobs, `PRAGMA quick_check` = `ok`, quatro arquivos em `data/state` e um em `data/jobs` | Mesmos jobs, dump lógico, estado e jobs em disco | Zero diferenças, dump SHA-256 `61d158f2dd2481e5a8f5126f19466e1d98b4f9bfaf1667e3ac460b9023abd67e` |
| RustFS | WARM 1.679 objetos, 5.318.476.937 bytes. COLD zero | Listagens WARM e COLD idênticas | Zero diferenças, assinatura WARM `9763895be180363926db3588e8c5191b14e4e31f92a43431db09f83c0e98c74f` |
| Docker e renderer nativo | 10 contêineres em execução, renderer Windows PID 79548 | Mesmos IDs, inícios e contadores de restart. Mesmo PID e início do renderer | Zero recriações/reinícios detectados |
| Espaço livre C:/D:/G: (bytes) | 105.003.675.648 / 374.410.600.448 / 28.335.718.400 | Após limpar o scratch, 105.004.273.664 / 374.410.600.448 / 28.335.669.248 | D: idêntico. C: +598.016 e G: −49.152 bytes de espaço livre observado |
| Scratch `%TEMP%\m8-plano015-bench` | Ausente | Ausente após remoção verificada de 10.292 arquivos, 927 subdiretórios e 1.590.529.226 bytes lógicos | Zero artefatos controlados restantes. Porta 19487 sem listener e contêiner REA isolado ausente |

Os clientes 1.1.1 e 1.1.2 passaram `m8.py check` em modo sem auto-update com a engine 1.4.1, ambos com 6/6 satélites acessíveis. A auditoria de 222 destinos de links locais em 31 documentos encontrou zero caminhos quebrados.
