# Plano 014 · WARM fiel e CAS

Implementação candidata do [Plano 014](../plans/014-storage-warm-fiel-e-otimizacao-nas.md) para o backend S3. Os ensaios usaram outro RustFS, com volume e rede próprios. A comutação está retida pela perda reproduzida de um stream alternativo no bind mount Windows.

## Formatos e compatibilidade

| Artefato | Chave no bucket |
|---|---|
| Blob binário imutável | WARM `v2/blobs/sha256/<ab>/<cd>/<sha256>` |
| Geração WARM | WARM `v2/projects/<slug>/<geração>/{bundle.tar.zst,manifest.json,commit.json}` |
| Geração COLD | COLD `v2/cold/<slug>/<geração>/{cold.tar.zst,manifest.json,commit.json}` |
| Geração anterior ao Plano 014 | Prefixo direto `<slug>/<caminho>` com manifesto de transferência v1 quando disponível |

O manifesto usa JSON canônico UTF-8, HMAC-SHA256, `key_id`, `schema_version`, `reader_version`, slug, geração e tier. A lista ordenada registra arquivos e diretórios, inclusive vazios e ocultos, com caminho POSIX, modo e `mtime_ns`. Arquivos incluem tamanho, SHA-256 e origem. O bundle inclui SHA-256 dos bytes armazenados e da sequência tar descompactada. O marcador assinado referencia o SHA-256 do manifesto. O índice de dependências registra referências detectadas a inbox de terceiros e seleções de perfis. Nenhum JSON ou HTML do projeto é reescrito pelo storage. [Formato e validação](../../src/media8_engine/storage_format.py)

WARM guarda toda a árvore visível no filesystem e usa CAS para mídia já codificada a partir de 1 MiB. Para WAV e imagens lossless desse tamanho, o CAS é usado quando o conteúdo se repete no projeto, consta de outro snapshot commitado ou já existe como blob. Uma geração anterior do próprio projeto, por si só, mantém o lossless único no bundle. O restante entra no bundle Zstd 3. O leitor valida soma, tipo, colisões Unicode/casefold, nomes reservados do Windows e caminhos. Hardlinks, links, junctions e streams alternativos sem suporte são recusados quando o filesystem ou a integração NTFS os expõem. COLD guarda a árvore `recipe/` e opcionalmente `renders/` e `hf/renders/`, cada qual no caminho original. Com `keep_renders_in_cold=false`, o leitor não pede blobs de render nem baixa chaves legadas de `hf/renders/`. Um arquivo pequeno dentro do bundle único WARM pode viajar no stream comprimido compartilhado, mesmo quando não é materializado.

O catálogo distingue gerações ativas e retidas de v2. A engine continua lendo prefixos v1 em ambos os tiers, sem migração. Uma restauração v1 sinaliza `provenance=legacy` e `original_inputs_attested=false`. O backend local-SSD mantém seu contrato anterior. [Transições e leitura de status](../../src/media8_engine/storage_manager.py)

## Publicação, falhas e restauração

1. A engine usa um fence exclusivo de CAS e lock de projeto. As mutações REST, MCP e jobs assíncronos passam por admissão compartilhada. A verificação de referências entre projetos usa um fence próprio. Os locks ficam em `STATE_DIR`, que precisa ser compartilhado por qualquer processo autorizado a escrever nesse mesmo namespace S3. Use um único escritor se as instâncias não compartilham estado e locks.
2. Antes de enviar qualquer objeto, a transação de catálogo grava a intenção e os hashes em `snapshot_refs(snapshot_id, sha256)` com chave composta e FKs. O escritor verifica qualquer blob reutilizado pelo corpo e valida todos os bytes novos com GET em streaming. O RustFS v1.0.7 reconheceu SHA-256 e rejeitou o checksum errado no PUT simples e nas partes multipart. Para multipart, devolveu SHA-256 composto com sufixo `-2`. A engine confirma o SHA-256 integral do objeto por GET em ambos os caminhos, sem tomar ETag, metadado enviado pelo cliente ou checksum composto como hash integral.
3. A engine verifica novamente a origem, publica o marcador assinado e confirma a geração em SQLite. Na saída do HOT, verifica as referências ao inbox, renomeia a origem para staging no mesmo volume e revalida o inventário. Só então persiste a autorização para concluir a remoção local. Ao retomar uma intenção com marcador presente, verifica a geração e completa a publicação. Um upload sem marcador nunca se torna visível como geração ativa.
4. A restauração verifica assinatura, bundle e SHA-256 de todos os arquivos, aplica modo e mtime em staging e compara o inventário inteiro. O HOT nasce via rename no mesmo volume. O snapshot WARM e suas referências continuam retidos. `recipe/storage_state.json` volta byte a byte se fazia parte do projeto. O tier ativo vem da localização HOT e do catálogo. [Protocolo de publicação e recuperação](../../src/media8_engine/storage_v2.py)

### Fidelidade de timestamps no host Windows

O bind mount DrvFS/9p do Docker lê mtimes com fração de segundo, mas truncou a fração ao gravar pelo container. Por decisão do operador, o manifesto mantém o `mtime_ns` original. A restauração detecta essa montagem e aplica e verifica o segundo inteiro truncado, inclusive nos diretórios. O retorno informa `mtime_precision_ns=1000000000`. Em outras montagens, mantém a verificação em nanossegundos. Caminhos, modos, tamanhos, diretórios vazios e SHA-256 continuam sujeitos à comparação integral. A implementação roda dentro do container da engine. [Reprodução do truncamento no WSL](https://github.com/microsoft/WSL/issues/7581)

### Trava de comutação no bind mount Windows

Um arquivo descartável foi criado com um stream de dados alternativo `Plano014Test` no NTFS. No container, `listxattr` devolveu uma lista vazia e o stream ficou inacessível por caminho. O roundtrip WARM → HOT respondeu HTTP 200 nas duas transições e preservou os bytes do arquivo principal. A enumeração no Windows depois da restauração confirmou que `Plano014Test` desapareceu. A exceção de precisão aprovada pelo operador cobre apenas o `mtime`. A perda de bytes de uma entrada invisível ao container mantém a comutação bloqueada. O ensaio usou exclusivamente uma cópia descartável.

A liberação integral depende de uma montagem que exponha os tipos de entrada necessários à verificação. Uma política que limite a cobertura aos arquivos e diretórios visíveis pelo 9p exige decisão explícita do operador, pois o serviço não consegue determinar se há streams fora dessa árvore antes de remover a origem.

Uma conferência posterior por enumeração de metadados do Windows em `D:\M8StudioData\projects` detectou quatro arquivos com streams alternativos em um projeto real, entre 8.773 arquivos e 2.410 diretórios enumerados. Duas entradas devolveram o erro Windows `1392` durante a enumeração. O comando foi pontual, em leitura, sem abrir o conteúdo dos streams nem instalar processo residente. O risco reproduzido na bancada está presente no acervo atual.

O serviço SMB nativo já atende na porta 445, acessível do container por `host.docker.internal`. O SMB2 oferece a consulta `FileStreamInformation`. O host não tem um compartilhamento dedicado a `M8StudioData` ou `projects`, e a conectividade observada ainda não comprova enumeração autenticada nem consistência com o 9p. A próxima prova depende de aprovar um compartilhamento SMB temporário e somente leitura de uma árvore descartável. A prova deve confirmar que o container enumera o stream, vincula a consulta ao mesmo arquivo da origem e aborta antes de liberar HOT em caso de stream, leitura indisponível ou divergência entre as duas visões. [Especificação SMB2 QUERY_INFO](https://learn.microsoft.com/en-us/openspecs/windows_protocols/ms-smb2/d623b2f7-a5cd-4639-8cc9-71fa7d9f9ba9)

Um ensaio local com um arquivo sintético no diretório temporário consultou o caminho UNC pelo compartilhamento `Users` já existente. O SMB retornou os mesmos dois streams (`:$DATA` e `Plano014Test`) e leu os bytes esperados do stream alternativo. Isso confirma a exposição de streams pelo servidor SMB deste host. A autenticação foi a da sessão Windows da bancada. A prova da identidade de arquivos e da trava dentro do container continua pendente. O arquivo sintético foi removido, sem mudanças em compartilhamentos ou permissões.

## Coleta de blobs compartilhados

`POST /v1/storage/gc?dry_run=true` exige `X-Admin-Key` e a credencial normal da engine quando configurada. O resultado informa blobs vivos, candidatos e exclusões. `dry_run=true` é somente leitura. O modo de marcação persiste a quarentena com `dry_run=false`. A carência padrão é de 30 dias. Novas referências removem a quarentena numa transação.

`PURGE` e a transição para COLD removem raízes e objetos exclusivos de geração. Eles não chamam exclusão de CAS. O GC reconciliará referências SQLite e marcadores remotos assinados, incluindo commits remotos ainda não registrados. Se um catálogo ou manifesto divergir, o sweep para. Se a exclusão estiver habilitada, uma segunda reconciliação sob o mesmo fence precede a marca durável de exclusão e a chamada S3. O blob fica bloqueado para novas referências enquanto sua exclusão remota não for confirmada. A trilha append-only fica em `state/storage_gc_audit.jsonl`. [Catálogo e chaves estrangeiras](../../src/media8_engine/storage_catalog.py)

| Variável | Padrão |
|---|---|
| `WARM_CAS_KEY_ID` | `local-v1` |
| `WARM_CAS_HMAC_KEY` | Vazia, com chave persistida em `STATE_DIR/storage-v2-hmac.key` |
| `WARM_CAS_GC_GRACE_DAYS` | `30` |
| `WARM_CAS_GC_PHYSICAL_DELETE_ENABLED` | `false` |

Preserve chave e catálogo junto com os backups após a primeira publicação. A rotação da chave precisa de um leitor que continue reconhecendo as gerações assinadas anteriormente.

## Provas no RustFS descartável

Engine candidata `1.4.0`, com versão mínima do cliente `1.0.0`. O RustFS descartável `1.0.7` usou o mesmo digest de imagem do servidor de produção. O `pytest -v` passou 141 testes no container da candidata, com diretório de estado e storage próprios.

| Prova | Resultado observado |
|---|---|
| 1. Restaurar e reeditar uma cópia real | 266 arquivos, 34 diretórios e zero divergência em caminhos, tamanhos, SHA-256 ou mtime na precisão autorizada. Arquivamento em 58,38 s e restauração em 28,06 s. Geração WARM retida, composição recompilada e novo recorte a partir do bruto restaurado com 7.046.168 bytes. |
| 2. Deduplicar e re-hibernar duas cópias reais | 2.854.882.906 bytes brutos, 1.793.602.104 bytes novos no RustFS, 54 objetos e economia de 37,17% entre deduplicação e compressão. Um WAV compartilhado foi armazenado uma vez. Após editar um JSON e remuxar `final.mp4`, a nova geração enviou um blob de 100.555.333 bytes, o bundle, o manifesto e o marcador, totalizando quatro objetos e 135.800.270 bytes. |
| 3. Checksum e recuperação | RustFS devolveu `BadDigest` para SHA-256 incorreto em PUT simples e em uma parte multipart. O checksum multipart válido foi composto. A engine verificou o corpo por GET e recusou o manifesto sem commit. Depois de reiniciar a engine descartável, reutilizou a geração já commitada e restaurou o projeto. |
| 4. GC e quarentena | Zero exclusões com a flag desabilitada, mesmo após a carência. Zero exclusões antes do prazo com a flag habilitada. Após simular 31 dias, excluiu um blob exclusivo, revivificou outro e restaurou integralmente o projeto que compartilhava o terceiro. |
| 5. Travas de integridade | O `OSError` injetado e a alteração concorrente detiveram o arquivamento. Uma referência ao inbox de outro projeto provocou HTTP 409 no arquivamento e no purge. |
| 6. Legado v1 | Fixture legado restaurado com proveniência e purgado no RustFS descartável. O leitor da candidata reconheceu 24 prefixos e os 1.679 objetos na listagem de produção capturada em leitura, todos com `hf/index.html`. |
| 7. COLD v2 | Dois arquivos de mesmo nome e bytes diferentes reapareceram nos caminhos originais. Com `keep_renders_in_cold=false`, foram feitas zero leituras de blobs de render. Bundle COLD com Zstd 3. |

A evidência da Prova 1 abrange a árvore visível no 9p. O ensaio separado de streams alternativos determina o bloqueio da comutação.

## Auditoria de produção e limpeza

| Item | Conferência antes e depois |
|---|---|
| Projetos | 158 projetos e 11.184 entradas no inventário, incluindo os mesmos registros de leitura indisponível. A assinatura de caminhos, tamanhos e mtimes permaneceu igual. |
| Biblioteca | 4.717 entradas de ref-profile e 35 de Brand-Kit, com as mesmas assinaturas de inventário. |
| SQLite | 628 jobs, mesmos IDs e mesmo SHA-256 do dump lógico (`3d004e8e620c1616c54ca093fc208005838de6236f58921eb54169bcf571cf83`). `PRAGMA quick_check` retornou `ok`. |
| S3 | WARM com 1.679 objetos e COLD vazio. Mesmas chaves, tamanhos e ETags nos dois buckets. |
| Serviços | Mesmos 10 containers de produção, IDs, horários e contadores de reinício. Renderer Windows com o mesmo PID `79548`. `m8.py check` confirmou 6/6 satélites saudáveis. |

A purga restringiu-se ao material descartável do Plano 014. O inventário do scratch antes da remoção registrou 861 arquivos, 168 diretórios e 5.137.683.909 bytes lógicos. A verificação final confirmou a ausência da pasta, dos containers, do volume, da rede e das imagens etiquetadas para os ensaios. As portas `19400` e `19480` deixaram de responder. A auditoria conferiu 291 destinos locais em 30 documentos, com zero caminhos quebrados.

## Comutação e reversão

A engine de produção segue em `1.3.0` (`a99f180`), na porta `8780`. A candidata está na branch local `codex/plano-014-storage`, a partir dos commits `7b4146e`, `1e40897` e `4e9a62d`. A comutação depende da resolução do bloqueio de fidelidade. O backup datado, a tag `m8-media8-engine:rollback-pre-plano014`, a atualização do `.env` e a recriação do container fazem parte da janela de comutação.

Quando liberada, a comutação deve confirmar ociosidade, capturar os inventários e o backup de `state` e `.env`, etiquetar a imagem atual e recriar somente `media8-engine` com `--no-deps`. Configure `WARM_CAS_GC_GRACE_DAYS=30` e `WARM_CAS_GC_PHYSICAL_DELETE_ENABLED=false`. Valide o health, o teste do cliente, o SQLite e a igualdade dos inventários. Durante a validação, mantenha o S3 em leitura. Se a engine falhar nesse ponto, pare somente a engine, restaure o `.env`, a revisão e a imagem guardadas e recrie com `--no-build --no-deps`. Após gravar gerações no formato novo, qualquer reversão precisa preservar catálogo, chave e leitura v2.
