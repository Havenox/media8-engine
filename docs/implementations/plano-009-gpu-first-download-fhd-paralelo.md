# Plano 009 · GPU-first, Full HD e download paralelo

O lote de 58 episódios que motivou esta evolução levou 44 min 33 s. A gravação média caiu de 60,0 s em CPU para 11,3 s em NVENC, mas o script continuava com apenas uma transferência. A CLI passa a numerar e validar o lote antecipadamente e a manter a fila de transferências sem intervenção no meio do trabalho.

## Auditoria de mídia

| Caminho | Política |
| --- | --- |
| Downloader, normalização H.264 | Era `libx264` quando precisava converter. Passa a tentar NVENC sob lease `nvenc_fast`. Fallback real tem encoder e motivo no retorno e no log. |
| Engine, intermediários de recorte REST/MCP | Os dois caminhos usam o helper H.264 com NVENC primeiro, fallback explícito e lease curto para gerar a janela de entrada. O satélite continua emitindo alpha WebM/ProRes conforme o perfil. |
| Engine, B-roll e grade | B-roll usa o mesmo helper, inclusive ao preparar um asset por URL. `grade.py` e `render_cut.py` já usavam NVENC quando disponível e agora registram todo fallback H.264. |
| Engine, HyperFrames | Os encodes de prévia visual e demos passam a pedir GPU de acordo com a configuração. Os renders de entrega já pedem GPU por padrão. |
| Thumbnail, folha, rosto e QA | A extração de frames, composição de imagens e lógica de seleção continuam separadas de H.264. OCR no QA usa CUDA quando disponível. |
| Áudio, concat e remux | Mix, análise de onda, PCM/AAC e cópia de faixas mantêm seus filtros e codecs. NVENC codifica vídeo H.264. |
| CLI | Encaminha os perfis ao servidor e verifica os arquivos no cliente. O lote não abre um segundo encoder local. |

## Resolução e tempo

Padrão Full HD pelo lado menor. O downloader prefere uma stream dentro do teto e reduz proporcionalmente quando a origem excede o limite. `720p` e `light` são opções compactas. `4k` e `source` são pedidos explícitos. O modo `fast` remuxa faixas conformes com faststart. `edit` entrega MP4 H.264/AAC com cadência constante. A ingestão aceita `max_height` legado.

O retorno distingue espera, extração e download na origem, normalização, tamanho e resolução de entrada e saída, encoder, fallback e remux. O cliente registra também transferência HTTP e tempo total do lote. [Contrato REST e MCP](../api-and-mcp.md)

## Concorrência

O padrão é três extrações globais, duas de Instagram e um encode no downloader. O pool `nvenc_fast` da engine contabiliza o encode junto das demais reservas. Downloads, remux e FFprobe ficam fora do lease de NVENC. O gateway propaga `Retry-After`. Em 429, o serviço coloca a plataforma em pausa e o cliente espera, adiciona jitter e reduz o domínio temporariamente a um slot. Os subprocessos Linux usam prioridade reduzida.

A CLI mantém a numeração pela posição de entrada, verifica o MP4 em um temporário antes de publicar o nome final e retoma apenas os pendentes. [Guia de lote da CLI](../../../media8-engine-client/README.md)
