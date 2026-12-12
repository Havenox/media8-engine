# Plano 016 · Ingestão nativa do Google Drive

## Fluxo entregue

O scan registra a árvore de links públicos em `recipe/source_links.json` sem chamadas de mídia. O editor ou agente escolhe IDs e papéis e recebe um job `drive:ingest` com progresso e recibos por item. REST e MCP usam o mesmo serviço. A CLI consome as rotas REST com a biblioteca padrão. [Contrato REST e MCP](../api-and-mcp.md#google-drive-público) · [Plano aprovado](../plans/016-ingestao-google-drive.md)

A Portaria finaliza o arquivo verificado no volume HOT. A cópia da origem existe uma vez em staging. A variante, quando necessária, permanece temporária até o commit. MD5 e SHA-256 são calculados durante o download, com verificação de checksum publicado quando disponível. O fence protege a publicação contra transição de tier. Uma intenção recuperável liga o arquivo, `media_identity.json` e o recibo. A fila admite três downloads pequenos ou um grande exclusivo, separa o uso de rede dos leases de mídia e limpa parciais ao cancelar.

- `doc` grava em `recipe/docs/` até 50 MiB por arquivo e 250 MiB por projeto. O excesso fica registrado como `doc_retention_limit`.
- `recipe` grava JSON em `recipe/imports/` até 5 MiB. A importação nunca é aplicada à receita ativa automaticamente.
- Docs e Slides exportam PDF. Sheets exporta XLSX. Exportações não usam `Range` e têm limite de 10 MB. A engine cataloga o item e devolve `drive_export_auth_required` se o acesso público não autorizar a exportação. A pasta usada na prova não continha itens Workspace. Os caminhos de exportação e recusa foram testados por simulação. [Drive files.export](https://developers.google.com/workspace/drive/api/reference/rest/v3/files/export)

## Prova controlada

Em 12 de dezembro de 2026, a engine isolada escaneou a pasta pública fornecida e percorreu quatro pastas. Registrou 101 nós, com 38 MOV, 40 MP4 e 19 imagens. O teste forçou paginação da API e observou 48 páginas de continuação, além das quatro chamadas iniciais de listagem. O scan realizou zero chamadas de mídia, e a prova checou autenticação pelo cabeçalho `x-goog-api-key`. [Prova executável](../../scripts/verify_plano_016_drive.py)

| Vídeo selecionado | Original | Armazenado | Portaria | Economia |
| --- | ---: | ---: | --- | ---: |
| `IMG_7498.MOV` | 8.444.451 B | 8.444.451 B | `pass_through`. Master HLG BT.2020 de 10 bits preservado, SHA-256 idêntico. | 0 B |
| `20261206_012534.mp4` | 17.489.215 B | 14.595.246 B | `transcode` em `h264_nvenc`, SDR BT.709 sem fallback. | 2.893.969 B |

O lote recebeu 25.933.666 bytes em duas chamadas de mídia. Repetir a seleção em HOT e após WARM v2 → HOT retornou `downloaded_bytes=0` nas duas vezes. O manifesto foi verificado no RustFS descartável e a restauração verificou quatro arquivos. A prova também passou por COLD v2 e purgou o projeto descartável.

<details>
<summary>Vídeos detectados na prova</summary>

**MOV** `IMG_7431.MOV`, `IMG_7432.MOV`, `IMG_7433.MOV`, `IMG_7434.MOV`, `IMG_7437.MOV`, `IMG_7438.MOV`, `IMG_7441.MOV`, `IMG_7442.MOV`, `IMG_7443.MOV`, `IMG_7444.MOV`, `IMG_7445.MOV`, `IMG_7458.MOV`, `IMG_7459.MOV`, `IMG_7463.MOV`, `IMG_7469.MOV`, `IMG_7470.MOV`, `IMG_7474.MOV`, `IMG_7475.MOV`, `IMG_7477.MOV`, `IMG_7478.MOV`, `IMG_7479.MOV`, `IMG_7480.MOV`, `IMG_7486.MOV`, `IMG_7487.MOV`, `IMG_7488.MOV`, `IMG_7489.MOV`, `IMG_7491.MOV`, `IMG_7492.MOV`, `IMG_7493.MOV`, `IMG_7494.MOV`, `IMG_7496.MOV`, `IMG_7497.MOV`, `IMG_7498.MOV`, `IMG_7499.MOV`, `IMG_7500.MOV`, `IMG_7501.MOV`, `IMG_7502.MOV`, `IMG_7503.MOV`

**MP4** `20261206_012804.mp4`, `20261205_232604.mp4`, `20261205_232844.mp4`, `20261205_233429.mp4`, `20261205_233816.mp4`, `20261205_234028.mp4`, `20261205_234058.mp4`, `20261205_234133.mp4`, `20261205_234439.mp4`, `20261205_234514.mp4`, `20261205_234613.mp4`, `20261205_234715.mp4`, `20261205_234823.mp4`, `20261205_234900.mp4`, `20261205_235515.mp4`, `20261206_000012.mp4`, `20261206_000507.mp4`, `20261206_000801.mp4`, `20261206_001029.mp4`, `20261206_001201.mp4`, `20261206_001424.mp4`, `20261206_001642.mp4`, `20261206_002400.mp4`, `20261206_003244.mp4`, `20261206_003512.mp4`, `20261206_003612.mp4`, `20261206_003822.mp4`, `20261206_003939.mp4`, `20261206_004558.mp4`, `20261206_004653.mp4`, `20261206_004744.mp4`, `20261206_004832.mp4`, `20261206_010223.mp4`, `20261206_011125.mp4`, `20261206_011733.mp4`, `20261206_012207.mp4`, `20261206_012319.mp4`, `20261206_012406.mp4`, `20261206_012512.mp4`, `20261206_012534.mp4`

</details>

## Validação antes da publicação

A suíte da engine passou com 202 testes, sendo 169 anteriores e 33 do Drive. Os 32 testes do cliente incluíram três novos testes dos comandos Drive. O teste local cobriu WARM e COLD, quota, exportação, incidentes de integridade, retomada, cancelamento, reuso concorrente e recuperação do commit. [Testes da engine](../../tests/test_drive_ingest.py) · [Testes do cliente](../../../media8-engine-client/tests/test_drive_cli.py)

## Backup e reversão

O baseline de produção foi capturado com zero jobs ativos, scheduler ocioso e zero renders ou slots de chunks em uso. O backup verificado em `C:\Users\Havenox\backups\media8\plano-016-20261212-194128` contém a configuração, quatro arquivos raiz de estado e os manifestos de auditoria. A revisão anterior é `6ac04908d20e7b44ca02d0a0fdcfc53abef33b75`. A tag `m8-media8-engine:rollback-pre-plano016` aponta para `sha256:52b562a3636dbb680dd64abb94a5cebb467fa5bf44b16a19e4338c326bdec296`.

Em uma reversão, aguarde ociosidade, selecione a revisão anterior no clone de produção e a imagem da tag de rollback, e recrie só a engine. Use o backup de configuração ou estado se a auditoria identificar divergência que exija recuperação. Confira health, satélites e SQLite após a recriação.

## Publicação e integridade

A engine `1.7.0` (`53df8b4`) entrou em `:8780` às 19h44 BRT. A implementação está em `f71d23a` e a configuração Compose em `a435b58`. O clone de produção fez fast-forward e o Compose recriou somente `media8-engine` com `--no-deps`. O health confirmou a versão mínima de cliente `1.0.0`, `media_portaria.mode=active`, `audio_policy=role_based` e `google_drive.configured=true`. Foram verificados OpenAPI, 41 tools MCP incluindo as três do Drive, e 6/6 satélites. Os 202 testes passaram novamente no container com estado e mídia temporários. Depois desses gates, o cliente `1.4.0` (`9f68e90`) foi publicado em `main` com `min_server_version=1.7.0`, 32 testes verdes e `m8.py check` com 6/6 satélites.

| Superfície | Antes | Depois |
| --- | --- | --- |
| HOT | 158 projetos e 11.184 entradas | Mesma contagem e assinatura `65866fa833fe908c76707c9b9aba70b7314375dcff6557fc0f54d181d64e8ce6`. Duas entradas de cache de transcode já ilegíveis conservaram a mesma assinatura de erro. |
| Bibliotecas | 5.167 entradas | Mesma contagem e assinatura `7728f6b9e7d82adbb6a460b8798d65b31c52040bbadf9bb7d1064e77c8130f83`. |
| Jobs SQLite | 628 jobs, zero ativos, `quick_check=ok` | Mesmo dump lógico na produção e no backup, SHA-256 `ad39f22ac1660684b8c35870ed4bc0733ba288516493cf962b8720f4604ad0a7`. |
| RustFS | 1.679 objetos WARM, zero COLD | Mesmas contagens e assinaturas. WARM `fb555711d32030658c5a417ed7e1c36559bb130519664cdc9f7249bedb7bfd31`. |
| Containers e renderer | Dez containers, renderer PID 79548 | Engine `6795c7264da6` → `204a619c0ad2`. Os outros nove mantiveram ID, início e reinícios. O renderer manteve PID e início. |
| Espaço livre C: | 94.149.074.944 B | 93.402.656.768 B. |
| Espaço livre D: | 374.410.600.448 B | 374.410.600.448 B. |
| Espaço livre G: | 28.321.484.800 B | 28.321.165.312 B. |

A purga removeu o projeto de prova, os containers e o volume do RustFS descartável, a rede do ensaio, a imagem baixada e os diretórios temporários da suíte. A conferência final encontrou zero recursos do Plano 016 no Docker e zero scratch do plano no host ou dentro do container publicado. `inventario-pre.json`, `inventario-pos.json` e `prova-drive.json` estão no diretório do backup.

A auditoria conferiu 425 links locais e quatro âncoras em 36 documentos da engine e do Havenox-PC, com zero destinos quebrados.
