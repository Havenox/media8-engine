# Plano 018 · Limites de mídia e seleção de resolução

A engine 1.8.1 preserva `MIN_CLIENT_VERSION=1.0.0`. O downloader 0.1.1 seleciona as mesmas faixas em `inspect` e `download`. As duas rotas da engine, `/v1/ingest-url` e `/v1/ingest/url`, encaminham a resolução e o modo.

## Limites e armazenamento

| Entrada | Antes | Depois |
| --- | --- | --- |
| Downloader e URLs diretas | `MAX_FILESIZE_MB=350`, `--max-filesize`, checagem de comprimento e contagem de bytes com `413` | Checagens de espaço livre e margem no volume da requisição. Inspeção só consulta metadados. |
| Staging do downloader | `tmpfs` de 2 GiB | Bind de disco dedicado, `D:/M8DownloaderStaging` por padrão. Diretórios da requisição são descartados após uso, no boot ou pelo reaper. |
| REA por URL e por série | `tmpfs` de 1 GiB na engine | Staging reservado em `.media-portaria` no volume HOT. O stream grava em blocos com verificação SHA-256. |
| Google Drive | Limite de 20 GiB para mídia, reduzido quando `MAX_UPLOAD_MB` era menor | `inbox`, `asset` e `reference` usam reserva no volume HOT. A concorrência de blobs grandes e a transferência em blocos permanecem. |
| Preflight, upload e save por URL | `MAX_UPLOAD_MB` podia bloquear mídia | Mídia usa a margem de disco da Portaria. `upload-raw` grava o corpo em staging. Multipart usa spool em disco antes da publicação HOT. |

O limite de 50 MiB por documento do Drive, a retenção de 250 MiB por projeto, o limite de 5 MiB por receita e o limite de exportação do Google Workspace continuam aplicáveis. `MAX_UPLOAD_MB` continua opcional em uploads de `doc` e `recipe`. A API usa `507` quando falta espaço para a mídia ou para uma etapa intermediária. O código de erro legado `TMPFS_EXHAUSTED` e os campos `tmpfs_*_mb` do downloader agora descrevem o volume de staging.

Os timeouts de conexão permanecem. A resposta binária do downloader começa após o preparo da mídia. A engine aguarda essa resposta sem prazo de leitura fixo por padrão. O yt-dlp mantém timeout de rede e pode receber um prazo total explícito. A engine e o downloader leem e escrevem a mídia por blocos.

## Seleção

`max_resolution` (`480p`, `720p`, `1080p`, `4k`/`2160p`, `source`) precede `max_height`. Os aliases HTTP são `resolution` e `mode`. A seleção usa o lado menor da imagem para acomodar vídeos verticais. Quando as faixas disponíveis ultrapassam o perfil, o downloader escolhe a menor e redimensiona depois. `inspect` mostra as dimensões reais, `format_id` e o tamanho agregado estimado das faixas selecionadas. URLs diretas têm uma única variante.

Para `rea_analyze`, `ref_resolution` vale na ausência de limite explícito. O padrão é `720p`. Os intents `save_*` continuam pedindo a origem quando nenhuma política do downloader é especificada. Quando há política explícita, o satélite a aplica e a Portaria decide o que publicar em HOT.

## Prova controlada

O vídeo `pXssVl0mt0s` reproduziu em produção três respostas `413`, todas com 543,8 MiB. Após o corte, o gateway publicado respondeu pelo endpoint `POST /v1/ingest-url` com os resultados abaixo. A prova consultou somente metadados. O cliente instalado 1.5.0 (`ccdde53`) também retornou o formato `18` com `m8.py ingest-url --intent inspect --max-height 480 --mode light`.

| Pedido | HTTP | Formato | Dimensões | Bytes estimados |
| --- | --- | --- | --- | ---: |
| Padrão | 200 | `137+140` | 1920 × 1080 | 569.061.972 |
| `480p` com `light` | 200 | `18` | 640 × 360 | 128.796.375 |
| `720p` com `light` | 200 | `136+140` | 1280 × 720 | 342.496.078 |
| `1080p` com `light` | 200 | `137+140` | 1920 × 1080 | 569.061.972 |

## Comutação em 12/12/2026 às 23h39 BRT

- Engine `1.8.1` em `6200766` (`6684139` backend, `64ebf3f` Compose). Downloader `0.1.1` em `7b5e819` (`a3310e3` backend, `b137690` Compose). Somente esses dois containers foram recriados. O renderer manteve a continuidade e os demais containers conservaram seus IDs.
- A fila, o scheduler e o renderer estavam ociosos antes e depois do corte. A engine e os seis satélites responderam com saúde. As suítes dos containers publicados passaram com 216 testes da engine e 45 do downloader, com estado e staging de teste descartáveis.
- Os dois inventários de projetos HOT têm a mesma assinatura e 163 diretórios. O SQLite preservou o mesmo esquema e o conteúdo das quatro tabelas, incluindo 635 registros de jobs. No RustFS, nomes, tamanhos e ETags coincidem com o inventário do Plano 017, com 1.679 objetos WARM e zero COLD. Os hashes dos arquivos de ambiente coincidem com a baseline.
- Ao final, o staging estava vazio e os ambientes descartáveis de teste tinham sido removidos. A auditoria dos links locais nos documentos do Plano 018, nos índices e nos registros operacionais encontrou zero destinos quebrados.
- Backup em `C:\Users\Havenox\backups\media8\plano-018-20261212-233507`. O manifesto cobre os bundles Git, o snapshot consistente do SQLite e as evidências. Imagens de rollback `m8-media8-engine:rollback-pre-plano018` e `m8-media-downloader:rollback-pre-plano018`. Para reverter, use as revisões de produção anteriores `f75e5f5` e `023ef0c` com as imagens correspondentes. Os containers montam o checkout, portanto a tag por si só não reverte o código.

[Contrato REST e MCP](../api-and-mcp.md)
