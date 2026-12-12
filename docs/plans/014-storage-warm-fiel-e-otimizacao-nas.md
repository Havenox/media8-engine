# Plano 014 · WARM fiel e otimização do NAS

Auditoria do runtime Media8 Engine 1.3.0 e investigação de formatos de arquivo para uma hibernação editável. A meta de 30 dias serve ao planejamento de capacidade. A engine observada só muda o tier por pedido explícito.

O Plano 014 entrou em produção com a engine `1.4.0` após validação em ambiente descartável. O operador aprovou a cobertura de arquivos regulares e diretórios padrão expostos pelo bind mount 9p, com ADS fora do snapshot e segundos inteiros truncados para o mtime restaurado nesse mount. O formato e os resultados ficam no [registro de implementação do Plano 014](../implementations/plano-014-storage-warm-fiel-e-cas.md).

## Contrato legado observado na engine 1.3.0

| Transição | O que o código transfere | O que se perde ou muda |
|---|---|---|
| HOT → WARM | A allowlist exata é `recipe/`, `derived/`, `hf/` e `renders/`, recursivamente. Abrange `hf/assets/`, B-rolls, recortes, fundos, máscaras, fontes, previews, render aninhado, áudio e arquivos ocultos dentro dessas árvores. Não há filtro de extensão nem teto por arquivo nesta rotina. | Exclui todo `inbox/`, inclusive `inbox/references/`, originais de áudio/vídeo e mídias de série sob esse caminho. Exclui também `qa/`, `feedback/`, `.transcode-cache/`, logs, EDL, JSON, transcrições, HTML e ocultos **quando estão fora das quatro árvores**. Assim, `recipe/qa`, `recipe/feedback` e `hf/.transcode-cache` entram se existirem, mas os respectivos diretórios fora da allowlist ficam de fora. O manifesto de inbox guarda caminhos, tamanhos e hashes, sem conteúdo. Depois da verificação do subconjunto, o código apaga o diretório inteiro no SSD. |
| WARM → HOT | Baixa os objetos do prefixo, verifica tamanhos e os SHA-256 disponíveis, verifica entradas do manifesto quando presente, recria as cinco pastas padrão e publica por rename de `.<slug>.restoring`. Exclui o manifesto de transferência da árvore ativa e sobrescreve `recipe/storage_state.json`. Em S3, apaga o prefixo anterior após publicar HOT. | Um `inbox/` recriado vazio não repõe mídias do manifesto de entrada. O download recria time/modo locais. Diretórios vazios fora das pastas padrão, identidade de hardlinks e tags de reparse não existem no formato S3 atual. Um `hf/index.html` presente só prova uma entrada de composição. Abertura, render e troca de camada dependem dos assets que esse HTML e a receita realmente apontam. |
| HOT/WARM → COLD | Preserva `recipe/` e, por padrão, copia `renders/` e depois `hf/renders/` para o mesmo `renders/` do destino. Com `keep_renders_in_cold=false`, preserva apenas `recipe/`. A leitura seletiva em WARM ainda baixa `hf/renders/` por exceção, mesmo quando a cópia final descarta renders. | Deixa para trás as demais árvores, inclusive `inbox/`, `derived/` e toda a composição `hf/` fora dos renders copiados. Dois renders com o mesmo caminho relativo podem colidir, com o segundo sobrescrevendo o primeiro. A origem escolhida é excluída após publicar COLD. |
| COLD → WARM/HOT | O código permite a transição usando os arquivos que ainda existem em COLD. HOT cria pastas padrão. | O tier de volta por si só não recupera brutos, composição ou dependências. `hydrate-check` compara a pasta HOT de inbox com o manifesto quando disponível. Esse cheque não restaura nem prova os demais arquivos. |
| PURGE | Exige `confirm=true` e `confirm_slug` idêntico ao slug. Apaga a origem encontrada e os restos em ambos os buckets S3 quando configurados. Registra o evento em `state/purge_audit.jsonl`. | Não exclui registros do SQLite nem bibliotecas compartilhadas. A busca escolhe HOT antes de WARM/COLD em S3 e depois diretórios locais de arquivo. Se houver cópias em múltiplos tiers **locais**, só a origem selecionada é removida. Em S3, a verificação final é a ausência das chaves correntes do prefixo. |

O cliente envia `target_tier` e `keep_renders_in_cold`; `--no-keep-renders` altera este último. O AGENTS e a skill `editar-video-m8` exigem confirmação e slug para `purge-total`. A seleção de arquivos e a regra de apagar a origem estão na engine. O limite multipart é 16 MiB por parte, com até quatro transferências internas, e não é um limite de inclusão. As rotas REST e as ferramentas MCP chamam o mesmo gerenciador. [Backend e allowlists](../../src/media8_engine/storage_manager.py) · [Rotas REST](../../src/media8_engine/api.py) · [Ferramentas MCP](../../src/media8_engine/mcp_gateway.py)

O backend S3 escreve `<slug>/<arquivo relativo>` e `recipe/transfer_manifest.json` em claro. O manifesto lista tamanho e SHA-256 do staging, sem assinatura, timestamps ou tipos de entrada. Na ida, `HEAD` compara o tamanho e o campo SHA-256 que o próprio cliente enviou como metadado, e `LIST` compara contagem e volume. Isso não recomputa no servidor o SHA-256 do corpo recebido. Na volta, o cliente recomputa o SHA-256 quando o metadado existe e compara novamente as entradas do manifesto completo quando presente. A restauração legada aceita ausência de SHA remoto ou manifesto. A transferência remove chaves extras no prefixo de destino antes de terminar e não tem publicação por versão ou transação entre filesystem, S3 e SQLite. O backend local usa cópia e rename sem rehash do destino; `copytree` segue links de origem por padrão, em vez de registrar seus tipos. [Verificação na ida e na volta](../../src/media8_engine/storage_manager.py)

O inventário encontrou uma colisão concreta na política COLD: `hf/renders/portao.png` e `renders/portao.png` convergem ao mesmo nome. Os dois arquivos observados têm SHA-256 idêntico, mas um caminho desapareceria. O empacotamento COLD do ensaio manteve as duas árvores separadas para eliminar essa classe de sobrescrita.

**Efeito editorial.** Uma composição compilada pode renderizar de novo com os assets derivados que já tem. Recortar outro trecho do bruto, refazer uma remoção de fundo a partir da fonte, trocar um B-roll que só estava em referências ou repuxar áudio original exige que a fonte correspondente ainda exista. O estado atual não prova isso. Receitas, assets e transcrições mantidos dentro das árvores autorizadas entram por caminho, independentemente de seu valor editorial. Isso explica como um projeto restaurado pode abrir no Studio e ainda estar incompleto para uma revisão.

## WARM legado no RustFS

O inventário encontrou 24 prefixos, com 1.679 objetos e 5,318 GB em WARM. COLD estava vazio. Para cada objeto dos 24 prefixos, um GET em streaming recomputou o SHA-256 e comparou bytes, metadado SHA-256, tamanho e ETag da listagem. Os 24 manifestos completos também coincidiram com os corpos. Não houve divergências, metadado SHA ausente nem objetos extras. O ensaio leu os corpos em aproximadamente 388 s, média de 13,7 MB/s contando chamadas por objeto e hash, sem escrever no NAS nem no SSD de produção.

| Conteúdo legado | Observado |
|---|---:|
| `hf/`, incluindo outras linhas abaixo | 1.525 |
| `hf/assets/` | 1.129 |
| `hf/.transcode-cache/` | 228 |
| `hf/renders/` | 2 |
| `recipe/` | 106 |
| `renders/` | 48 |
| `inbox/`, `inbox/references/`, `derived/`, pastas e arquivos de raiz fora da política | 0 |
| `hf/index.html` | 24 projetos |
| `recipe/transfer_manifest.json` | 24 projetos |
| `recipe/inbox_manifest.json` | 24 projetos, todos sem entradas |

A integridade medida é a dos snapshots disponíveis, que foram gravados por objeto e sem compressão de pacote. Manifestos de inbox vazios não permitem inferir se houve ou não brutos antes da transição. Deve-se testar a restauração v1 a partir das chaves existentes e sinalizar que o legado não atesta a completude de entradas originais.

A inspeção estática de 38 HTML/CSS resolveu 241 referências pelo diretório de cada arquivo e encontrou 42 referências de fragmentos a `assets/finish.png`, `assets/hook.png` e `assets/info.png` que existem sob `hf/assets/`. Esses 42 caminhos só deixam de resolver quando os fragmentos são tratados como páginas independentes. O teste não inicializou o Studio nem executou animações. A checagem de compatibilidade visual do leitor v1 permanece como requisito de implantação.

## Dependências e acervo HOT

Não encontramos junctions ou outros pontos de reanálise nas entradas legíveis, nem arquivos com contagem de hardlinks acima de um. O inventário também não encontrou números de inode compartilhados. As inspeções de JSON, HTML e CSS abrangeram arquivos legíveis de até 8 MiB. Foram detectadas 1.467 ocorrências distintas por caminho de arquivo, chave e valor em JSON, distribuídas por 102 projetos, que correspondem a referências absolutas. Dessas, 1.095 apontam para o próprio projeto montado em `/data/m8studio/projects` e 11 para o `inbox/` de outro projeto, com os 11 alvos presentes. No próprio projeto, 21 alvos não estavam presentes com aquele caminho. As demais incluem 221 ocorrências no diretório de assets do helper da engine, caminhos de ferramentas locais e caminhos absolutos no host Windows.

Foram identificadas 52 ocorrências de seleção de Brand-Kit e 53 de edit-preset em 30 projetos. Não apareceu referência estruturada explícita a `ref-profile` nesse recorte. A biblioteca de `ref-profiles` existe separadamente. Isso não exclui referências informais em texto, código gerado ou metadados que não fizeram parte da varredura. As três referências relativas HTML com `../../` resolvem para dentro do projeto atual. Preservar o ponto de montagem e incluir um inventário de dependências por arquivo, revisão e SHA é necessário para compilar fora desse ambiente ou restaurar depois que outra pasta de projeto mudou de tier.

### Anatomia por pasta

GB decimais. As categorias não se sobrepõem. O cache foi destacado antes de classificar pelo diretório pai. Transcrições, EDLs, logs, assets com áudio ou imagem e outras entradas compiladas contam segundo seu caminho físico.

| Categoria | Arquivos | GB | % do volume legível |
|---|---:|---:|---:|
| `inbox/` fora de referências | 157 | 6,490 | 18,7% |
| `inbox/references/` | 33 | 1,029 | 3,0% |
| `derived/` | 1.001 | 8,648 | 25,0% |
| `hf/assets/` | 2.475 | 8,966 | 25,9% |
| `hf/` restante | 1.384 | 0,378 | 1,1% |
| `renders/` | 116 | 7,208 | 20,8% |
| `recipe/` | 1.014 | 0,143 | 0,4% |
| Caches, principalmente no HyperFrames | 2.590 | 1,770 | 5,1% |
| `qa/`, `feedback/` e outros caminhos de raiz fora das árvores acima | 0 | 0 | 0% |
| **Total legível** | **8.770** | **34,632** | **100%** |

O recorte por tipo encontrou 32,753 GB de vídeo (1.849 arquivos), 0,804 GB de WAV (419), 0,500 GB de áudio comprimido (50), 0,228 GB de imagens lossless (197), 0,167 GB de JPEG/WebP e formatos afins (957), 0,044 GB de texto e metadados (2.855) e 0,135 GB de outros formatos (2.443).

Cinco entradas ficaram fora da medição integral. Duas geraram WinError 1392 na enumeração e três arquivos regulares, somando 64.010 bytes, foram reportados como CRC pelo `ReadFile`. O Event Log do Windows registrou eventos `disk` ID 7 no disco físico 0, que contém `D:`. A indicação geral de volume saudável não invalida esses erros por arquivo. O ensaio não reparou nem excluiu entradas. Dois JPGs apresentaram mudança de `atime` observada durante o primeiro inventário, embora a leitura tenha pedido a supressão de atualização por handle. A releitura dos dois preservou seus timestamps de acesso e modificação. A assinatura de integridade pré/pós compara caminhos, tamanhos e mtimes. Não serve para afirmar que todos os atimes permaneceram iguais. [Semântica do handle Win32](https://learn.microsoft.com/en-us/windows/desktop/api/fileapi/nf-fileapi-setfiletime)

### Deduplicação exata

| Indicador | Medição |
|---|---:|
| Bytes legíveis sem deduplicação | 34,632 GB |
| Bytes únicos depois de SHA-256 global | 23,447 GB |
| Cópias excedentes dentro de um mesmo projeto | 7,617 GB |
| Economia adicional entre projetos, depois do dedup interno | 3,568 GB |
| Economia total, sem compressão | **11,185 GB (32,3%)** |
| Arquivos adicionais em relação aos 4.689 hashes distintos | 4.081 |
| Menores que 1 MB | 7.237 arquivos · 0,589 GB |
| A partir de 1 MB | 1.533 arquivos · 34,042 GB |

O WARM v1 excluiria os 190 arquivos de `inbox/` observados, 7,519 GB ou 21,7% do total. Todos os 158 projetos tiveram algum arquivo atualizado nos 30 dias anteriores à coleta. Esse inventário é o teto imediato de uma janela com os projetos ativos simultaneamente hibernados. O recorte de 28 projetos com nome de entrega final soma 27,987 GB brutos. Usa-se esse recorte como cenário operacional ilustrativo, pois presença de um MP4 com nome de entrega não equivale a aprovação nem autoriza transição.

## Benchmark de formatos

A amostra usou cinco projetos íntegros e ativos. Continha um vertical curto (0,310 GB, 212 arquivos), uma edição densa com B-roll e fontes (1,810 GB, 263), dois cortes da mesma série de podcast (1,419 e 1,428 GB, 217 e 188) e um projeto com muitos arquivos pequenos (0,799 GB, 488). A massa total foi de 5,766 GB e 1.368 arquivos. Cada fonte foi copiada uma vez a partir de um handle de leitura que pede supressão do atime. Depois, toda escrita e extração ocorreu no scratch do Windows. Nenhum PUT, DELETE, transição ou render foi executado em produção. Usamos bsdtar/libarchive 3.8.9 com Zstd 1.5.7, ZIP DEFLATE 6/9 e 7z/LZMA2 nível 3 para a amostra curta.

Todos os caminhos, diretórios vazios e SHA-256 dos arquivos restaurados corresponderam aos da respectiva política. O campo de mtime dos monolitos perdeu precisão em 1.008 arquivos por modo ZIP e 868 por modo tar.zst. O protótipo D aplicou mtime por manifesto e teve zero divergências de mtime nos cinco projetos. O protótipo verificou HMAC do manifesto e SHA-256 do bundle com chave efêmera de teste. Ele não implementa ACL, ADS, recuperação de catálogo ou o commit remoto proposto.

| Estratégia | GB escritos na amostra | Economia | Pack → unpack (s) | CPU pack / unpack (s) | Pico RAM (MiB) | Máx. SSD na volta (GB) | Objetos de dados |
|---|---:|---:|---:|---:|---:|---:|---:|
| A · RAW local como proxy dos objetos individuais | 5,766 | 0% | 5,05 → 13,15 | 5,13 / 8,03 | 38 | 1,810 | 1.368 |
| B · ZIP 6 | 5,676 | 1,56% | 117,52 → 7,01 | 153,00 / 9,00 | 43 | 3,595 | 5 |
| B · ZIP 9 | 5,675 | 1,56% | 120,43 → 7,11 | 156,83 / 8,86 | 43 | 3,595 | 5 |
| C · tar.zst 3 | 5,652 | 1,98% | 11,83 → 5,04 | 14,92 / 5,86 | 46 | 3,593 | 5 |
| C · tar.zst 12 | 5,648 | 2,04% | 25,70 → 4,86 | 32,89 / 5,98 | 87 | 3,593 | 5 |
| 7z/LZMA2 · vertical curto | 0,298 | 4,03% | 135,61 → 1,75 | 172,72 / 2,17 | 71 | 0,608 | 1 |
| D1 · CAS + Zstd 3, 256 KiB | 4,016 | 30,35% | 10,38 → 5,72 | 9,23 / 5,77 | 47 | 1,830 | 214 |
| D1 · CAS + Zstd 3, 1 MiB | 4,017 | 30,34% | 9,74 → 5,34 | 9,00 / 5,48 | 47 | 1,834 | 156 |
| D1 · CAS + Zstd 3, 4 MiB | 4,070 | 29,42% | 9,70 → 5,43 | 9,72 / 5,56 | 46 | 1,859 | 107 |
| D2 · sem exclusão autorizada, equivalente a D1 | 4,017 | 30,34% | 9,74 → 5,34 | 9,00 / 5,48 | 47 | 1,834 | 156 |
| COLD · tar.zst 14, subset RAW de 1,555 GB | 1,552 | 0,18% do subset | 23,22 → 1,20 | 30,33 / 1,41 | 95 | 0,859 | 5 em vez de 178 |

Os tempos são somas por estratégia, com uma passagem por combinação. O pico é do processo e filhos, por amostragem; CPU é tempo acumulado aproximado. Não incluem a validação final de todos os arquivos, a cópia inicial dos fixtures ou RPCs de S3. O scratch de restauração considera o pacote e a árvore restaurada coexistindo onde aplicável. Na ida, o cliente precisa de até um pacote de 1,79 GB para B/C, até o bundle de cada projeto para D com blobs em streaming, ou buffers por objeto em A. A contagem de A/B/C é de objetos de dados. O catálogo e o manifesto anexado devem ter objetos próprios. Os números de D já incluem um bundle e um manifesto por projeto, além dos blobs novos no conjunto.

| Material isolado na amostra | RAW | ZIP 6 | Zstd 3 | Zstd 12 |
|---|---:|---:|---:|---:|
| Mídia já codificada | 5.551,5 MB | 5.541,1 MB | 5.526,2 MB | 5.522,2 MB |
| WAV e imagem lossless | 188,1 MB | 122,9 MB | 116,1 MB | 116,6 MB |
| Texto e outros auxiliares | 26,1 MB | 11,7 MB | 9,4 MB | 9,0 MB |

O limiar do CAS se aplica às extensões já comprimidas, além de WAV e imagens lossless grandes cujo SHA-256 se repete. O bundle reúne as demais entradas com Zstd 3. O limiar de 1 MiB mostrou o melhor compromisso nesta amostra. Contra 256 KiB, adicionou 1,1 MB em cinco projetos e retirou 58 objetos. Subir a 4 MiB acrescentou 53 MB a mais na amostra em troca de menos 49 objetos.

**Re-hibernação medida.** No exemplar denso, alteramos os bytes de um JSON de 18 KB e fizemos remux sem reencodificar um MP4 de entrega de 177,13 MB, produzindo novo SHA para simular uma nova entrega. D1 publicou apenas **201,34 MB em três objetos**, dos quais 24,16 MB são o bundle e 53 KB o manifesto. O pack incremental local levou 0,75 s e os 263 arquivos passaram no restore. Um ZIP ou tar.zst monolítico exigiria regravar o pacote completo, entre 1,783 e 1,785 GB por revisão desse exemplar e pack inicial de 3,77–37,10 s, conforme o codec. Com arquivo único, a regravação vale também para um ajuste apenas no JSON. No baseline A com reenvio total, seriam 1,810 GB e 263 objetos de dados. Um A diferente com referências imutáveis por arquivo poderia enviar só os dois objetos alterados e o manifesto, cerca de 177,2 MB, à custa de mais objetos por snapshot. Esse A incremental é uma estimativa, pois a implementação atual reenvia a árvore selecionada. Se uma entrega em COLD for substituída, o pacote único também precisa ser refeito.

### Extrapolação para 158 projetos e 30 dias

O modelo usa a composição real por tipo de arquivo, as razões medidas por categoria, a deduplicação exata por SHA da população e a razão de compressão dos bundles da amostra. Para tempo, usa 13,7 MB/s da leitura S3 medida como referência, um cenário de upload de 15 MB/s, leitura de volta para verificar bytes no arquivamento e tempos locais escalados por volume. São estimativas sequenciais, sem medir escrita no NAS, sem sobrepor rede e CPU e sem contar overhead físico de ext4/RustFS. Na volta de D, o modelo não reaproveita o cache entre projetos, por isso lê cerca de 26,55 GB para restaurar o conjunto.

| Formato | Projeção NAS (GB) | Economia vs. RAW equivalente | Objetos estimados | Ida / volta (min) | Janela entregue, 28 projetos (GB) |
|---|---:|---:|---:|---:|---:|
| A · RAW fiel | 34,632 | 0% | 8.770 + 158 manifestos | 81,1 / 43,4 | 27,987 |
| B · ZIP 6 | 34,112 | 1,50% | 158 pacotes | 91,2 / 42,2 | 27,512 |
| B · ZIP 9 | 34,111 | 1,50% | 158 pacotes | 91,5 / 42,2 | 27,512 |
| C · tar.zst 3 | 33,970 | 1,91% | 158 pacotes | 80,3 / 41,8 | 27,392 |
| C · tar.zst 12 | 33,946 | 1,98% | 158 pacotes | 81,6 / 41,8 | 27,374 |
| D1 · 256 KiB | 23,142 | 33,18% | 1.612 | — | 17,749 |
| D1/D2 · 1 MiB | **23,181** | **33,06%** | **1.244** | **54,9 / 32,8** | **17,777** |
| D1 · 4 MiB | 23,502 | 32,14% | 935 | — | 18,043 |
| COLD · RAW selecionado | 7,687 | 0% do subset | 1.139 dados | — | — |
| COLD · tar.zst 14 | 7,673 | 0,18% do subset | 153 pacotes | 19,8 / 9,4 | — |

A janela completa de 30 dias usa a coluna principal, pois todos os 158 projetos têm atividade local dentro da janela. Somados aos 5,318 GB dos 24 legados, a previsão conservadora é 28,499 GB lógicos em WARM, sem deduplicar entre formatos. No recorte entregue, a mesma soma dá 23,095 GB. Movimentos COLD e retenção de gerações precisam de orçamento separado e não devem ser somados como se todos os projetos estivessem simultaneamente em ambos os tiers.

### Decisão Go / No-Go

| Opção | Decisão |
|---|---|
| WARM integral D1, 1 MiB e Zstd 3 | **Go para implementação isolada**, sujeita aos gates de integridade, recuperação e leitura v1. Zero exclusões no WARM. |
| D2 com descarte de cache, rascunho ou QA | **No-Go.** Não há política de regeneração comprovada para todas as entradas observadas nem contrato que assegure ausência de referência editorial. D2 recebe a mesma lista integral de D1 neste plano. |
| WARM atual | **No-Go para hibernação editável.** A transição atual exclui fontes e dependências, mesmo quando o snapshot restante passa na validação. |
| ZIP/7z ou tar.zst monolítico como padrão WARM | **No-Go.** Economia pequena sobre mídia já comprimida, repack integral a cada mudança e maior scratch na volta. |
| COLD separado com pacote | **Go condicional pela redução de objetos.** O nível 14 ganhou apenas 0,18% de bytes no subset. Validar nível baixo em piloto separado antes de fixar codec e manter nomes originais e metadados no manifesto. COLD reduz conteúdo só por política explícita de retenção. |
| Projeto com entrada ilegível ou dependência sem origem verificada | **No-Go para liberar SSD.** Só promover quando todo o conteúdo estiver legível e os hashes estiverem confirmados. |
| GC físico | **No-Go para ativar junto ao primeiro rollout.** Primeiro publicar com coleta desativada e provar marcação, reconciliação, quarentena e recuperação de concorrência. |

## Desenho proposto para WARM fiel

### Formato v2 e regras de leitura

1. Grave um manifesto JSON canônico e assinado por snapshot. Inclua `schema_version`, slug, ID de geração, origem, destino, versão do leitor, dependências e identidade da chave de assinatura. Cada entrada guarda caminho relativo, tipo, tamanho, SHA-256, modo, atributos e mtime em nanossegundos, além da origem `blob` ou `bundle`. Diretórios vazios entram no manifesto. Symlinks, hardlinks, junctions e streams alternativos exigem semântica explícita e teste por plataforma. Se a engine encontrar um tipo que o leitor não sabe materializar com fidelidade, recuse a transição mantendo HOT. Revalide também colisões por normalização, case-insensitive do Windows, nomes reservados e caminhos que escapem da raiz.
2. Use chaves imutáveis e separadas dos prefixos legados, por exemplo `v2/blobs/sha256/<prefixo>/<sha>` e `v2/projects/<slug>/<geração>/{manifest.json,bundle.tar.zst}`. O manifesto aponta para o hash comprimido do bundle e para cada hash descompactado. O blob guarda bytes originais. O catálogo só expõe uma geração como WARM após o commit. Conteúdo leve repetido dentro do bundle pode virar um membro por digest com várias referências no manifesto apenas em uma revisão futura com benchmark próprio.
3. Empacote as dependências editoriais que poderiam sumir, fixadas por revisão e hash. Para referências entre projetos, proteja o blob independentemente do slug original e restaure uma cópia na raiz do projeto consumidor ou mantenha o caminho canônico por um mapa explícito. A correção de caminhos absolutos é uma operação separada, revisada antes da hibernação. Mantenha os bytes dos documentos sem edição espontânea. Fixe Brand-Kit, ref-profile, edit-preset, skills, fontes e efeitos usados. O catálogo preserva a versão necessária para recompilar, mesmo se um perfil corrente evoluir.
4. Leia primeiro o formato indicado pelo catálogo. O leitor v1 continua consumindo `<slug>/<caminho>` e `recipe/transfer_manifest.json` do legado. O leitor v2 não infere estado pela presença de chaves parciais. Nenhum dos 24 prefixos exige migração. Uma conversão opcional faz GET, verifica as entradas v1, publica v2 em chaves novas e compara os dois antes de desativar v1. O novo manifesto precisa declarar `proveniência=legacy` e a completude desconhecida quando as fontes não são recuperáveis. O rollback lê a geração legada pelo fluxo já suportado.

### Commit, restauração e coleta

- **Hibernação.** Reserve uma geração e bloqueie alterações concorrentes de receita, upload e render para o slug. Inventarie toda a árvore e compare o snapshot inicial com os arquivos ainda no SSD depois de ler, inclusive tamanho, SHA e mtime. A mesma transação curta no SQLite registra a intenção e todas as referências pendentes ao CAS antes de qualquer requisição de escrita. Grave blob novo e bundle em destino imutável, com mecanismos condicionais quando comprovados no backend. Caso o backend não garanta condicionais necessários, serialize as mutações em um único serviço proprietário. Nunca substitua bytes sob a mesma chave SHA.
- **Prova de publicação.** Use checksum nativo SHA-256 de corpo se o provedor confirmar semântica adequada para PUT simples e multipart. Quando essa garantia faltar, leia de volta o objeto integral e recompute seu SHA-256. Verifique tamanho, contagem, assinatura, manifesto e os objetos já existentes reutilizados, com evidência por chave e geração. Depois, publique um marcador de commit assinado e faça o CAS da geração no catálogo. O SSD ainda existe nessa etapa. Se o commit remoto e o registro local ficarem desencontrados por falha, reconcilie antes de aceitar uma nova transição. Apague HOT só após confirmação de geração publicada, manifesto/objetos válidos, inspeção final do snapshot local e estado estável. A exclusão parcial do SSD vira retomada idempotente de uma geração que já está validada. Um arquivo ilegível ou um único hash divergente bloqueia a liberação do SSD.
- **Restauração.** Baixe e verifique manifesto e bundle antes de extrair. Valide cada caminho, reproduza a estrutura e tipos e rehash de 100% dos arquivos em staging, inclusive blobs compartilhados. Aplique e confirme metadados. Publique HOT por rename no mesmo volume após garantir destino vazio. Mantenha a geração WARM durante o período de rollback de restauração e solte a referência apenas por operação posterior de catálogo. Um teste editorial deve abrir no Studio, recortar um trecho diferente do bruto, trocar B-roll e gerar outra entrega.
- **Raízes do GC.** Inclua gerações ativas e retidas, WARM e COLD que usam o mesmo CAS, restaurações em andamento, conversões, uploads e dependências de projetos HOT. A tabela `snapshot_refs(snapshot_id, sha256)` usa uma chave única por snapshot/digest e chaves estrangeiras. O contador é só uma visão derivada para acelerar consultas. PURGE lógico e migração COLD retiram uma raiz por transação, sem chamar remoção do blob. Um snapshot de A nunca é a unidade de exclusão física de hashes que B pode usar.
- **GC em duas passagens.** Congele candidatos por epoch e registre `quarantined_at` no catálogo, com carência inicial de 30 dias. Faça um mark a partir do SQLite e dos manifestos assinados, inclusive ponteiros remotos ainda não reconciliados e uploads pendentes. Só passe a `deleting` sob o mesmo lock/fence usado por quem cria referências, após um segundo mark completo e desde que nenhuma raiz tenha reaparecido. Novas referências esperam por um `deleting` ou readmitem um `quarantined` por transação. Mantenha exclusão pendente até confirmar a condição remota, inclusive timeout ambíguo, antes de permitir reuso da chave. Falha de paginação, catálogo de geração ambíguo, assinatura inválida, diferença entre raízes ou perda do fence interrompem a coleta. Se o bucket tiver versionamento, a política de remoção física trata versões e retenção separadamente com as mesmas travas. Os dois buckets atuais não reportaram versionamento ou regras de lifecycle configurados.

### Critérios de aceite antes de qualquer implantação

| Caso | Evidência exigida |
|---|---|
| Fidelidade | Inventário integral antes e depois com SHA-256, tamanho, tipo, mtime e atributos por entrada. Nenhum caminho editável omitido, incluindo bruto, transcrição, B-roll, máscaras, áudio, feedback e evidência QA. |
| Falhas e reinício | Falhar PUT/GET, multipart, validação, commit, rename e GC, reiniciar entre passos e provar recuperação idempotente. A falha mantém a última origem válida. |
| Concorrência | Com A e B compartilhando um blob, exercitar PURGE, COLD, captura de snapshot, download e falha de GC concorrentes. B restaura integralmente em todas as ordens controladas. |
| Retrocompatibilidade | Verificar 24/24 manifestos reais no leitor v1 e testar v1 e v2 em ambiente descartável. A leitura de gerações parcialmente publicadas não vira HOT. |
| Compatibilidade editorial | Demonstrar reedição que realmente usa o bruto, composição com B-roll compartilhado, fontes, versão de perfil e re-render, sem rede externa inesperada. |
| Capacidade | Projetar staging sobre a distribuição real, reservar espaço mínimo com concorrência, provar throughput/tamanho numa instância RustFS isolada e medir espaço físico pelo backend. |
| Segurança operacional | Usar credenciais mínimas separadas para ingestão e GC. Manter histórico append-only de publicações, falhas, tombstones e exclusões, além de titular da assinatura, rotação e procedimento de recuperação do catálogo. |

## Integridade e purga do ensaio

| Alvo | Antes | Após o ensaio e a purga |
|---|---|---|
| Projetos HOT | 158, com 11.182 entradas inventariáveis e duas entradas com WinError 1392 | Mesma assinatura de caminhos, tamanhos e mtimes e as mesmas duas exceções de enumeração |
| Bibliotecas | 4.717 entradas de ref-profile e 35 de Brand-Kit | Mesmas contagens e assinaturas |
| SQLite | 628 jobs, `PRAGMA quick_check=ok` | Mesmos IDs, mesmo dump lógico e `quick_check=ok` |
| Buckets da engine | WARM 24 prefixos e 1.679 objetos, COLD vazio | Mesmas chaves, tamanhos e ETags nos dois buckets |
| Serviços | 10 containers ativos, PID do renderer 79548 | Mesmos IDs, horários, contadores de reinício e PID. `m8.py check` confirmou engine 1.3.0, cliente 1.1.1 e 6/6 satélites. |
| SSD livre C: | 96.425.086.976 bytes | 98.169.909.248 bytes |
| SSD livre D: | 374.410.600.448 bytes | 374.410.600.448 bytes |
| SSD livre G: | 28.334.551.040 bytes | 28.334.518.272 bytes |
| Volume NAS, capacidade total | 983.347.249.152 bytes | 983.347.249.152 bytes |
| Volume NAS, ocupado / disponível no instantâneo | 95.405.322.240 / 877.923.143.680 bytes | 146.884.304.896 / 826.444.161.024 bytes |
| Arquivos gerados pela auditoria | Nenhum | Nenhum. Foram apagados os 472 arquivos restantes do scratch, com 11.722.651.917 bytes lógicos. Os pacotes e restaurações intermediários já haviam sido removidos por rodada. |

O HDD do NAS hospeda outros buckets. Durante a coleta, havia um backup Proxmox ativo com `vzdump-s3-hook` e `rclone`, e diretórios multipart com horários da janela. O volume inteiro ficou mais ocupado, enquanto a listagem S3 dos dois buckets da engine ficou idêntica. O benchmark não escreveu objetos de teste e não criou recursos nem reiniciou serviços. Tampouco tentou corrigir os cinco itens ilegíveis nem regravar os dois atimes observados.

Foram auditados 26 documentos e 221 links locais, sem links quebrados.
