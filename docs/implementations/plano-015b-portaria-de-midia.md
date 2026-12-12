# Plano 015B · Portaria de Mídia

A Portaria centraliza a publicação em HOT nos uploads REST e nos intents de projeto do gateway por URL. Clientes e agentes referenciam o `stored_path` recebido, inclusive para imagens de stock e imagens geradas. O índice do projeto conserva SHA-256 e tamanho da fonte e da variante efetivamente armazenada. WARM v2 leva esse índice junto dos arquivos. [Contrato REST e MCP](../api-and-mcp.md#preflight-e-recibo-de-mídia)

## Perfis

| Entrada | Publicação |
| --- | --- |
| Vídeo opaco em `inbox/` | Preserva resolução editorial. Usa H.264 conforme, remux para ajustar contêiner ou áudio, ou H.264 NVENC p5 HQ VBR CQ 19 para SDR fora do perfil. O transcode usa CFR, YUV 4:2:0 de 8 bits, BT.709, AAC a 48 kHz e 192 kb/s e faststart. |
| Master HDR, Log, 10 bits ou 4:2:2 | Guarda os bytes de origem e marca `master_preserved`. Um bruto SDR explicitamente marcado BT.709 admite redução de precisão via `allow_sdr_master_transcode=true`. |
| Vídeo com alpha | Inspeciona o plano alpha, usando libvpx em VP8 e libvpx-vp9 em VP9. A declaração de opacidade requer decodificar toda a mídia. Guarda VP9 WebM conforme ou codifica VP9 com `yuva420p` e `auto-alt-ref=0`, no pool de CPU. Prioriza preservar a fonte se o canal declarado não puder ser verificado. |
| Asset opaco | Limita o lado menor a 1.080 px e o total a 4.147.200 pixels nas novas variantes, sem upscale. Transcode com NVENC CQ 19, GOP 30 e zero B-frames. O áudio é mantido, exceto no preparo explicitamente mudo de B-roll. |
| Referência | Limita o lado menor a 720 px por padrão, com 1.080 px sob opt-in. Usa H.264 NVENC CQ 23 a 30 fps quando precisa recodificar. Preserva MP4 VP9 leve e decodificável. |
| Imagem | SVG é preservado. WebP conforme passa intacto. Raster estático é normalizado para WebP com lado maior de até 2.160 px, orientação EXIF aplicada e cores em sRGB. Qualidade 89 para imagens opacas e lossless para transparência. Animações raster são preservadas. |
| Áudio | Ogg Opus a 48 kHz, 96 kb/s mono ou 128 kb/s nos demais casos, servido como `audio/ogg`. A conversão depende da flag de áudio. |

Nos encodes H.264 elegíveis, a engine reserva o pool `portaria_nvenc`, com um slot. Uma espera ou execução de render impede nova admissão da Portaria. O recibo identifica `encoder_used` e `gpu_fallback_reason` quando há fallback CPU. Os uploads fazem staging no mesmo volume, em `.media-portaria`, com guarda de espaço e reserva por transferência. A normalização ocorre sem o fence de storage. A publicação readquire o fence, revalida HOT e o destino, e serializa a atualização do índice.

O último quadro de composição usa libvpx para WebM com alpha e publica PNG RGBA. O cliente HTTP da engine envia o MIME real ao removedor de fundo. O fallback de concatenação do removedor seleciona o decoder VPx antes de cada entrada e mantém alpha na cadeia de filtros.

## Controle operacional

| Variável | Valor e efeito |
| --- | --- |
| `MEDIA_PORTARIA_MODE` | `active` aplica o perfil, `observe` conserva os bytes e devolve `planned_action`, `off` registra bypass. O padrão do código é `off`. |
| `MEDIA_PORTARIA_AUDIO_OPUS_ENABLED` | `false` conserva o áudio original. Ativação depende do gate empírico. |
| `MEDIA_PORTARIA_MIN_FREE_MB` | Reserva um piso de 1.024 MiB livres por padrão. |
| `MEDIA_PORTARIA_CPU_SLOTS` | Dois slots de CPU para probes e operações da Portaria por padrão. |
| `MEDIA_PORTARIA_ENV_FILE` | Caminho de configuração em leitura no Compose. O serviço relê as duas flags de modo e áudio nas novas requisições. |

Na imagem 1.6.0, altere `MEDIA_PORTARIA_MODE` na `.env` do clone de produção para `observe` ou `off` e confirme `media_portaria.mode` em `GET /health`. A troca vale para novas requisições. Para voltar a uma revisão anterior, use a revisão e a imagem registradas no backup e faça a comutação dos serviços afetados em janela ociosa.

## Provas isoladas de 12/12/2026

| Prova | Evidência |
| --- | --- |
| 1 · ProRes SDR | 4K BT.709 autorizado, NVENC CQ 19 em 5,55 s incluindo upload e validação. 38.159.222 → 11.958.902 bytes, economia de 26.200.320 bytes. VMAF 97,715080 na primeira geração. No controle de entrega de mesma configuração, 91,937599 direto do ProRes e 91,698438 a partir da variante, diferença de 0,239161 ponto. O cliente confirmou reuso de `inbox/camera.mp4` pelo SHA original, com zero bytes enviados e staging limpo. |
| 2 · Proteção de master | HLG de 3.503.576 bytes preservado. Bypass manteve SHA do bruto. `observe` indicou transcode e conservou os bytes. |
| 3 · Alpha | ProRes com alpha de 420.021 → 7.818 bytes em VP9. O checkpoint do Chromium leu alpha 0, 128 e 255. O último quadro foi PNG RGBA e a fonte WebM totalmente opaca foi identificada. O renderer isolado produziu 24 quadros. |
| 4 · Asset e REA | Asset 4K → 1080p NVENC, keyframes nos quadros 0, 30 e 60 e zero B-frames. Referências NVENC 720p e 1080p a 30 fps. MP4 VP9 720p de 107.737 bytes preservado byte a byte. |
| 5 · Imagens | PNG 4K de 18.112.896 → 1.068.124 bytes, economia de 17.044.772 bytes. WebP a 2.160 × 1.215, logo com alpha exato, JPEG com rotação EXIF aplicada e SVG intacto. Preflight resolveu PNG para WebP. |
| 6 · Gate Opus | WAV com fala e música de 1.197.910 → 168.731 bytes, economia de 1.029.179 bytes. A conversão permanece **desativada** devido à variação de alinhamento por palavra descrita abaixo. |
| 7 · Scheduler e WARM v2 | O lease NVENC aguardou em fila e durante render ativo. Destino de outro SHA respondeu 409. RustFS descartável gravou nove objetos e restaurou 14 arquivos com SHA-256 idênticos. O preflight reconheceu as quatro fontes de MP4, WebM, WebP e Opus pelo SHA original após restore. |

### Gate de áudio

O código de entrada relevante de `wave_cutter`, `edit_events`, `corte_por_onda`, `voz_check`, `speech_regions`, `denoise` e `mixar_trilha` decodifica com FFmpeg. O ensaio WAV/Opus a 48 kHz devolveu 598.916 amostras PCM em ambos, com atraso de 0 ms no começo, meio e fim. `corte_por_onda` produziu 1.247 janelas em cada lado. `voz_check`, `denoise` e os dois renders de `mixar_trilha` leram a faixa. A mixagem reportou desvio de voz de 0 ms em WAV e Opus. O Chromium reproduziu `audio/ogg`, o Studio isolado serviu o Opus e o WebM com HTTP 200 e MIME correto, e o renderer isolado incluiu áudio na saída.

`speech_regions` encontrou as mesmas seis regiões, com diferença máxima de 37 ms em uma borda. `edit_events` detectou 59 ataques em WAV e 54 em Opus. WhisperX alinhou 28 de 28 palavras nos dois formatos e retornou os mesmos quatro intervalos de segmento. A diferença máxima em uma borda de palavra foi de 100 ms, com 0 ms na primeira e na última palavra. A amostra de PCM exclui atraso cumulativo atribuível ao pre-skip. A variação nas marcações editoriais mantém `MEDIA_PORTARIA_AUDIO_OPUS_ENABLED=false` para a comutação.

## Publicação e validação ao vivo

Em 12/12/2026, o `bgremover 0.1.1` iniciou às 16h20 BRT na revisão `075f52d1da4b379663691f7dd72a6bafd025a05f`. O fix de alpha está em `63c474cb239eb2f1dc6450f048cf7e0726deb7ed`. O baseline `3ddb7f73bbf8c6fa7f826c9437713c277d18c4a8` foi conferido contra 37 arquivos originais do host antes de o clone fazer fast-forward.

A `media8-engine 1.6.0` iniciou às 16h21 BRT na revisão `7236eac4c0c5a9445e7385c0b68e4dd63f9b2cc4`. A implementação está em `d9e69270bbdcd5c5de0a62488f0161171abd8f5a`. `/health` confirmou `min_client_version=1.0.0`, Portaria `active` e Opus `false`. O OpenAPI e o MCP publicaram os novos campos, os dois docstrings foram conferidos e o MCP anunciou 38 ferramentas. O cliente confirmou 6/6 satélites. A engine passou 164 testes na candidata e 164 no container de produção com um ambiente de teste, estado e storage próprios. O `bgremover` passou 13 testes com a imagem candidata.

O `media8-engine-client 1.3.0` passou 29 testes e foi publicado após a validação da engine. A main do cliente ficou em `0c51529bd3accaddcfa8788c03388e762a3f5e48`. O `min_server_version` é `1.6.0` e o checkout local de uso conservou `7549547`.

## Integridade e purga

| Item | Antes | Depois |
| --- | --- | --- |
| HOT | 158 projetos e 11.184 entradas | Mesma assinatura de caminhos, tamanhos e mtimes `05e3e34acba82fdbf01313ce3995854884ebaaf2f03dadeeca492d5eb6a32c30`. |
| Bibliotecas | Dez entradas na raiz, 5.167 entradas com descendentes | Mesmas contagens e assinaturas por diretório, incluindo Brand Kits e perfis REA. |
| SQLite | 628 jobs, zero ativos, `quick_check=ok` | Mesma contagem, verificação e SHA-256 do dump lógico `ad39f22ac1660684b8c35870ed4bc0733ba288516493cf962b8720f4604ad0a7`. |
| RustFS | 1.679 objetos WARM e zero COLD | Mesmas contagens, chaves, tamanhos, ETags e timestamps. Assinatura WARM `a2451d51a8664d7cf0913a1b1cca96c137b448002d20c1dc4e6c0320f31d27b3`. |
| Containers | Dez serviços ativos | Engine `d36f723f8215` → `57b94e37bdf3` e bgremover `a3867e44c06d` → `6b88deece6522`. Os outros oito mantiveram ID, início e contador de reinícios. |
| Renderer nativo | PID 79548, início às 02h21min26s BRT | Mesmo PID e início. |
| Espaço livre C: | 104.538.607.616 bytes | 91.789.602.816 bytes. |
| Espaço livre D: | 374.410.600.448 bytes | 374.410.600.448 bytes. |
| Espaço livre G: | 28.335.288.320 bytes | 28.334.600.192 bytes. |
| Scratch e Docker descartável | Zero recursos do plano | Removidos 2.387 arquivos de scratch, 461.106.508 bytes lógicos e 123 marcadores de teste. Zero scratch, containers, redes, volumes, imagens de ensaio ou portas publicadas. |

A auditoria documental conferiu 408 links locais em 45 documentos da engine, cliente, bgremover e registros do host, com zero destinos quebrados.

## Reversão

O backup verificado em `C:\Users\Havenox\backups\media8\plano-015b-20261212-160852` contém os 61 arquivos originais do `bgremover`, cinco arquivos de configuração e estado da engine e o manifesto SHA-256 de conferência.

| Serviço | Fonte anterior | Imagem anterior |
| --- | --- | --- |
| `media8-engine` | `cee8197b34ea590f473ca5fd7b4d7f5bac0662e9` | `m8-media8-engine:rollback-pre-plano015b`, ID `sha256:ec0aaa89434d4b7c80014a32c8ca2691d4848d4577dd566881a4787f76cb5bc5` |
| `bgremover` | Baseline `3ddb7f73bbf8c6fa7f826c9437713c277d18c4a8` | `m8-bgremover:rollback-pre-plano015b`, ID `sha256:ed44c398e8a0efe42e47cd2ed83235e9fe08ae2d07431904570eeace0ad69efe` |

Para reverter, confirme ociosidade, selecione a revisão anterior via Git no clone afetado, aplique a configuração anterior a partir do backup quando necessária e use a imagem etiquetada. Recrie apenas o serviço afetado com `--no-deps --force-recreate --no-build`. Verifique `/health`, satélites e SQLite. Preserve o índice de mídia dos projetos e as gerações WARM e avalie dependências do cliente antes de reverter a engine para 1.5.0.

[Plano aprovado](../plans/015-dedup-hot-e-portaria-midia.md) · [Testes da Portaria](../../tests/test_media_portaria.py) · [Scheduler](../../src/media8_engine/scheduler.py)
