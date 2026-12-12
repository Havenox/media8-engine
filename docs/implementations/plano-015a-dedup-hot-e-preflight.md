# Plano 015A · Deduplicação HOT e preflight

A engine `1.5.0` mantém `min_client_version: "1.0.0"`. O cliente `1.2.0` usa apenas a biblioteca padrão e exige engine `1.5.0`. Seu comando `upload-project` calcula SHA-256 uma vez por arquivo, consulta o preflight, reporta `stored_path` e evita o envio quando o servidor confirma reuso. Transferências a partir de 2 GiB exibem tamanho e tempo teórico em LAN gigabit no `stderr`. [Plano 015](../plans/015-dedup-hot-e-portaria-midia.md)

## Escritas em HOT

| Fluxo | Publicação |
| --- | --- |
| Wave-cut | `hf/assets/cut.mp4`. O helper recebe o destino do vídeo e o da timeline separadamente. O compilador, a transcrição, o alinhamento e o cutout leem o recorte legado em `derived/cut.mp4` quando preciso. |
| B-roll | `hf/assets/stock/` para preparo, slice e ingestão por URL. O catálogo devolve `role: broll` e `stored_path`, inclusive para o material legado em `derived/brolls/`. |
| Cutout | `hf/assets/cutouts/`. O cache verifica SHA de origem, janela, perfil, seleção de máscara, parâmetros e SHA atual da saída. A listagem e o download aceitam `derived/cutouts/`. |
| Render | A saída do renderer passa por staging em `renders/`. O FFprobe verifica a entrega antes do rename. Com trilha, o bruto de mixagem é removido ao sair do staging. `retain_intermediate=true` publica também o bruto para retenção explícita. |
| Portão | O remux é verificado antes de substituir o vídeo por rename, com a origem disponível durante a operação. A folha é publicada em `renders/portao.png`. O download aceita a folha legada em `hf/renders/portao.png`. |

As mudanças entram nas novas escritas. A engine conserva o mecanismo que preserva cenas `locked: true` na recompilação. O índice de mídia fica fora das entradas que compõem o `composition_hash`. [Wave-cut](../../src/media8_engine/wave_cutter.py) · [B-roll](../../src/media8_engine/asset_curator.py) · [Cutout](../../src/media8_engine/clients.py) · [Render e QA](../../src/media8_engine/qa_gate.py) · [Composição](../../src/media8_engine/composition.py)

## Índice de mídia e preflight

`recipe/media_identity.json` contém `schema_version: 1` e `records`. Cada registro guarda `original_sha256`, `original_size`, `stored_sha256`, `stored_size`, `stored_path`, `role`, `original_name`, `aliases`, `origin`, `action`, `status`, `created_at` e `updated_at`. Nesta fase os uploads usam `action: pass_through` e `status: committed`. Um alias registra o destino pedido e aponta para o arquivo publicado por meio do recibo.

`POST /v1/projects/{project_id}/media/preflight` usa a política de autenticação dos uploads. Quando `API_KEY` está configurada, a rota exige a chave. A rota confirma integridade do arquivo e devolve `reused` ou `upload_required`. Um arquivo existente com outro SHA e sem autorização de substituição resulta em `409`. Com `overwrite=true`, a substituição de um destino ocupado tem prioridade. O preflight informa disponibilidade no momento da consulta. Os uploads multipart e bruto revalidam destino e identidade após o streaming e publicam sob lock por projeto. O fence do Plano 014 impede a comutação de tier durante a mutação. Em falha ou cancelamento, o staging do upload é removido. [API](../api-and-mcp.md#preflight-e-recibo-de-mídia) · [Índice](../../src/media8_engine/media_identity.py) · [Transferência](../../src/media8_engine/transfer.py) · [Fence](../../src/media8_engine/storage_guard.py)

O WARM v2 leva o índice na árvore assinada do projeto. A restauração recoloca arquivo e índice juntos, sem depender de um índice global. [WARM v2](plano-014-storage-warm-fiel-e-cas.md)

## Provas isoladas

| Prova | Resultado |
| --- | --- |
| 1. Cinco pontos de escrita | FFmpeg e Portão reais em scratch, com renderer e resposta do removedor de fundo simulados. A varredura SHA-256 confirmou uma publicação por asset e a ausência dos caminhos redundantes. |
| 2. Compatibilidade | Uma cópia de projeto real listou 195 arquivos nas áreas de mídia e recompilou dez cenas. Uma cena travada para o ensaio conservou o HTML byte a byte e a cópia de referência em leitura conservou o `composition_hash`. O teste automatizado também compila um layout com somente `derived/cut.mp4` e lê B-rolls, cutouts e Portão legados. |
| 3. Preflight | Engine e CLI no loopback isolado registraram 13.312 bytes de corpo no primeiro upload e zero no segundo, com o mesmo `stored_path`. A tentativa de substituir o conteúdo sem `overwrite` recebeu `409`. Os testes confirmaram `401` com chave habilitada e recusaram reuso após apagar ou corromper o arquivo. |
| 4. Concorrência | Para dois corpos diferentes no mesmo destino, um upload publicou e o outro recebeu `409`; retries do mesmo SHA convergiram para um caminho. O cancelamento deixou zero arquivos `.part`. |
| 5. RustFS isolado | `14.942.208` bytes em `hf/assets/cut.mp4`, quatro objetos WARM e árvore restaurada idêntica. O preflight confirmou reuso com o índice restaurado. |

| Fluxo | Bytes de cópias e intermediários evitados no ensaio |
| --- | ---: |
| Wave-cut | 509.670 |
| B-roll inteiro e slice | 681.029 |
| Cutout | 1.966 |
| Render sem trilha e com trilha | 591.696 |
| Portão, backup e eventual espelho da folha | 1.034.197 |
| Total para a amostra | 2.818.558 |

Os bytes correspondem aos artefatos da amostra que o padrão de duplicação conservaria. A medição do Portão inclui o tamanho do vídeo antes do remux e o da folha que seria espelhada. [Testes de caminho](../../tests/test_hot_media_paths.py) · [Testes de identidade e concorrência](../../tests/test_media_identity.py)

## Publicação e verificação de produção

Em 12 de dezembro de 2026 às 15h09 BRT, o clone de produção fez fast-forward para `cee8197b34ea590f473ca5fd7b4d7f5bac0662e9` e apenas `media8-engine` foi recriado com `--no-build --no-deps`. A janela registrou zero renders, chunks, jobs ativos e espera no scheduler. `/health` confirmou `engine_version: "1.5.0"` e `min_client_version: "1.0.0"`. O OpenAPI publicou o preflight e `m8.py check` confirmou 6/6 satélites. A implantação LAN usa `API_KEY` vazia. O teste de autenticação usou uma chave isolada.

Os 156 testes passaram na candidata e também no container de produção, com jobs, estado, storage e temporários próprios para a suíte. Os 28 testes do cliente passaram. A versão `1.2.0` foi publicada em `main` no commit `6d7bed774c12338359d620d2a1bf3ca0ffb24744` depois da validação da engine. O checkout de uso no host estava em `7549547` ao fim da auditoria.

| Item | Antes | Depois |
| --- | --- | --- |
| Projetos HOT | 158 projetos e 11.184 entradas | Mesma assinatura de caminhos, tamanhos e mtimes `09a0507edd8af81808cc39a58ee242168d666a6b627e35d0c9a44010e7c139aa`. As duas entradas com erro Windows 1392 foram contabilizadas pelo marcador de leitura indisponível nas duas passagens. |
| Biblioteca | 5.167 entradas | Mesma assinatura `7f26d307dbfa8a5ebbc3f38443129898b06077bde72ea4784df983b2c70df7dc`. |
| SQLite | 628 jobs, zero ativos e `quick_check = ok` | Mesma contagem, mesmo resultado e mesmo dump lógico SHA-256 `61d158f2dd2481e5a8f5126f19466e1d98b4f9bfaf1667e3ac460b9023abd67e`. |
| RustFS | 1.679 objetos em WARM e zero em COLD | Mesmas chaves, tamanhos, ETags e datas. Assinatura WARM `31dbbe5da1078fd51ba8e32e3fa456139454114c681e1f2474b09ae2941f9962`. |
| Processos | 10 containers e renderer nativo PID 79548 iniciado às 02h21min26s BRT | Apenas `media8-engine` mudou de ID, de `5a0e830f5584` para `d36f723f8215`. Os nove restantes conservaram IDs, inícios e contadores de reinício. O renderer conservou PID e início. |
| Espaço livre em C: | 104.789.405.696 bytes | 104.626.884.608 bytes |
| Espaço livre em D: | 374.410.600.448 bytes | 374.410.600.448 bytes |
| Espaço livre em G: | 28.335.632.384 bytes | 28.335.419.392 bytes |
| Resíduos de ensaio | Zero recursos do Plano 015A | Zero scratch, containers, volumes, redes, imagens de ensaio ou portas publicadas. O teste no container de produção também removeu seu diretório temporário. |

A auditoria documental conferiu 350 links locais em 34 documentos da engine, do cliente e dos registros operacionais, com zero destinos quebrados.

## Reversão

O backup verificado em `C:\Users\Havenox\backups\media8\plano-015a-20261212-150708` guarda quatro arquivos de estado, `.env` e a revisão `909cce9334afb59c48ae1f6491c707190e50108c`. A tag `m8-media8-engine:rollback-pre-plano015a` aponta para `sha256:ec0aaa89434d4b7c80014a32c8ca2691d4848d4577dd566881a4787f76cb5bc5`.

O serviço monta fontes do clone local. Na reversão, use a imagem etiquetada junto da revisão anterior e do estado de produção preservado. O backup serve para recuperar configuração e estado em caso de divergência. Recrie somente `media8-engine` com `--no-build --no-deps` e confira `/health`, o SQLite e os satélites. Guarde o índice de mídia nos projetos e nas gerações WARM. Antes de reverter após novos trabalhos em 1.5.0, verifique o uso dos caminhos canônicos e a compatibilidade dos clientes publicados.
