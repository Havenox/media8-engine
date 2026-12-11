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

### Operações auxiliares

- `asset_curator` extrai pôsteres JPEG e monta folhas com Pillow. `scene_builder` extrai a imagem estática usada no final. `visual_qa` extrai os checkpoints do vídeo já renderizado. Esses caminhos fazem imagem e amostras pontuais.
- `vendor_helpers/contact_sheet.py`, `face_layout.py`, `rastrear_rosto.py`, `conferir_dados.py` e o controle de quadros em `render_cut.py` decodificam para inspeção ou filtros de análise. A engine usa CUDA quando o backend de inferência oferece esse caminho. O perfil OS/codec e os filtros controlam a aceleração de decode.
- `edit_events.py`, `corte_por_onda.py`, `denoise.py`, `efeitos.py`, `speech_regions.py`, `voz_check.py`, `mixar_trilha.py`, `plano_sfx.py` e `portao.py` mantêm extração, filtros, análise e codificação de áudio em CPU. O vídeo é copiado nas operações de mix que preservam a faixa.
- `grade.py` e `render_cut.py` preservam os filtros de cor, concat, PCM e compatibilidade existentes. O encode de vídeo elegível tenta H.264 NVENC e registra o motivo de fallback. O encode de janela para recorte usa NVENC antes de chamar o satélite, que é responsável pelo formato com transparência.

As proteções reduzem contenção no desktop ao limitar o número de extratores e encoders, usar CPU em menor prioridade no Linux e evitar um segundo FFmpeg no Windows. Esses limites reduzem risco, e a responsividade durante lotes depende da carga concorrente.

## Resolução e tempo

Padrão Full HD pelo lado menor. O downloader prefere uma stream dentro do teto e reduz proporcionalmente quando a origem excede o limite. `720p` e `light` são opções compactas. `4k` e `source` são pedidos explícitos. O modo `fast` remuxa faixas conformes com faststart. `edit` entrega MP4 H.264/AAC com cadência constante. A ingestão aceita `max_height` legado.

O retorno distingue espera, extração e download na origem, normalização, tamanho e resolução de entrada e saída, encoder, fallback e remux. O cliente registra também transferência HTTP e tempo total do lote. [Contrato REST e MCP](../api-and-mcp.md)

## Concorrência

O padrão é três extrações globais, duas de Instagram e um encode no downloader. O pool `nvenc_fast` da engine contabiliza o encode junto das demais reservas. Downloads, remux e FFprobe ficam fora do lease de NVENC. O gateway propaga `Retry-After`. Em 429, o serviço coloca a plataforma em pausa e o cliente espera, adiciona jitter e reduz o domínio temporariamente a um slot. Os subprocessos Linux usam prioridade reduzida.

A CLI mantém a numeração pela posição de entrada, verifica o MP4 em um temporário antes de publicar o nome final e retoma apenas os pendentes. [Guia de lote da CLI](../../../media8-engine-client/README.md)

## Janela de 11/12/2026

O polling de 20 s chegou a 15 min com um render e quatro chunks ativos, um job em execução e zero itens aguardando no scheduler. A trava terminou a janela antes de qualquer build, pull, alteração de ambiente ou reinício. As revisões vigentes permanecem `360f843` (engine) e `973ebf9` (downloader).

A auditoria final retornou saúde ok na engine, no downloader, no renderer e no Studio, com os seis satélites acessíveis.

As suítes locais passaram com 95 testes na engine, 37 no downloader e 11 no cliente. A integração da CLI em loopback demonstrou duas transferências reais simultâneas, validação com FFprobe e retomada sem repetir itens. A confirmação do NVENC e da VRAM ociosa no container candidato, assim como o comparativo em produção, ficam para a janela de ativação.

<a id="ativação-pendente"></a>

### Procedimento de ativação

Use este procedimento em janela autorizada. Antes de **cada build ou recriação**, confira `GET http://localhost:8780/v1/scheduler` com `busy=false` e `waiting=0`, `GET http://localhost:9847/health` com `activeRenders=0` e `activeChunkSlots=0`, a ausência de jobs ativos e também `GET http://localhost:8790/health` com `active_downloads=0`. Use `/v1/jobs?status=queued` e `/v1/jobs?status=running` para conferir a fila, e as credenciais configuradas localmente nos pedidos autenticados.

```powershell
$engineRoot = 'C:\Users\Havenox\aplicacoes\media8-engine'
$downRoot = 'C:\Users\Havenox\aplicacoes\m8-media-downloader'

docker tag (docker inspect --format '{{.Image}}' media8-engine) m8-media8-engine:rollback-pre-gpu-first
docker tag (docker inspect --format '{{.Image}}' m8-media-downloader) m8-media-downloader:rollback-pre-gpu-first

git -C $downRoot pull --ff-only
git -C $engineRoot pull --ff-only
```

No `.env` do downloader, configure `MAX_CONCURRENT_DOWNLOADS=3`, `INSTAGRAM_DOWNLOADS=2`, `MAX_CONCURRENT_TRANSCODES=1`, `ENGINE_SCHEDULER_URL=http://media8-engine:8780` e `ENGINE_SCHEDULER_API_KEY` com a chave existente da engine, inserida localmente sem exibi-la.

```powershell
Push-Location $downRoot
docker compose build m8-media-downloader
# Reconfira ociosidade antes de recriar.
docker compose up -d --no-deps --no-build m8-media-downloader
curl.exe -fsS http://localhost:8790/health
Pop-Location

Push-Location $engineRoot
# Reconfira ociosidade antes de iniciar o build.
docker compose build media8-engine
# Reconfira ociosidade antes de recriar.
docker compose up -d --no-deps --no-build media8-engine
curl.exe -fsS http://localhost:8780/health
Pop-Location
```

Confira `GET /v1/satellites` e `GET /v1/scheduler`. Execute o smoke abaixo com um lease `nvenc-fast` e confirme a liberação ao concluir. Use o perfil `edit` com amostras públicas pequenas para confirmar `encoder_used=h264_nvenc` e comparar `--concurrency 1` e `2`. A verificação de repouso deve diferenciar o uso global da placa da memória atribuída ao processo de encode.

```powershell
docker exec m8-media-downloader ffmpeg -hide_banner -loglevel error -f lavfi -i "testsrc2=s=1280x720:r=30" -t 1 -c:v h264_nvenc -f null -
docker exec m8-media-downloader nvidia-smi --query-compute-apps=pid,process_name,used_gpu_memory --format=csv
```

## Ativação em produção · 11/12/2026

A nova janela confirmou zero renders, chunks, downloads, jobs ativos e espera no scheduler antes da intervenção. As imagens anteriores receberam as tags `m8-media8-engine:rollback-pre-gpu-first` e `m8-media-downloader:rollback-pre-gpu-first`. A engine `eb19b94` e o downloader `023ef0c` foram recriados após nova checagem de ociosidade. O PID do renderer Windows e o horário de início do Studio conferiram antes e depois.

- Saúde `ok` nas portas 8780, 8790, 9847 e 3010. A API da engine confirmou os seis satélites acessíveis, `vram_budget_mb=9500`, `webgl_extra_vram_mb=1500` e quatro slots no pool `nvenc_fast`.
- `h264_nvenc` codificou um vídeo sintético de 1280 × 720 a 30 fps dentro do downloader. O próprio downloader reservou e devolveu o lease via rede interna.
- Em repouso, o `nvidia-smi` do WSL2 retornou zero processos de compute. O controle positivo também retornou a lista vazia durante o encode, então essa interface não atribui VRAM por container. No host, o uso global foi de 2.011 MiB antes para 2.230 MiB durante o encode e retornou a 2.009 MiB em três amostras ociosas, com encoder a 0%. Nenhum processo vivo dos dois containers manteve descritores de GPU abertos. Não foi observada retenção após o teste. A checagem adicional em repouso confirmou zero sessões NVENC pelo contador `encoder.stats.sessionCount` no Windows e no WSL2. As consultas de memória por processo e de accounting retornaram listas vazias, sem uma leitura numérica por container.
- Pytest isolado nos containers aprovou 95 testes da engine e 37 do downloader. O downloader emitiu um aviso de descontinuação do TestClient. O teste legado da engine usou o orçamento padrão histórico apenas dentro do processo do pytest. A API de produção manteve 9.500 MB.
