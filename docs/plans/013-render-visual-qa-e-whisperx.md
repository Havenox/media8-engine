# Plano 013 — Render, QA e WhisperX

Investigação para decisão de implementação. A coleta usa a RTX 5070 do host com fixtures descartáveis, instância local-SSD da engine, renderer Windows paralelo e imagem instalada do WhisperX. Os serviços ativos, os projetos reais e o RustFS são observados por leitura. A autorização de render se aplica aos fixtures desta investigação.

Os itens **1, 2 e 4** da matriz entraram em produção no **Plano 013A**, com engine `1.2.0` e wrapper WhisperX `0.2.0`. O **Plano 013B** abrange os itens **3 e 5**. O histórico abaixo conserva as medições da investigação inicial. [Validação e implantação do Plano 013A](../implementations/plano-013a-observabilidade-ocr-quente-e-whisperx.md)

Os itens **3 e 5** foram concluídos no **Plano 013B**. A engine `1.3.0` usa captura direta em composições elegíveis. No A2, o piloto mediu redução de 43,9% na captura fria e 21,8% na parede combinada até a entrega. A matriz manteve quatro workers para o delivery elegível. A extração amostrada do portão permaneceu em CPU. [Medições e decisão do Plano 013B](../implementations/plano-013b-checkpoints-diretos-e-renderer.md)

## Frente A · Caminho até a entrega

1. `scene-compile` resolve a receita e os perfis, escreve o HTML, os eventos, os checkpoints e o hash da composição. Essa rota é síncrona e não adquire lease GPU. [Compilador](../../src/media8_engine/scene_builder.py)
2. `visual-qa/capture` adquire `hf-renderer` por meio do cliente de render. O produtor renderiza um MP4 `draft` para a timeline inteira. A engine descarrega o lease após receber o MP4. Em seguida, abre o arquivo separadamente para cada checkpoint com FFmpeg, monta a folha com Pillow, verifica o hash e registra a evidência. O parecer valida revisão, hash e integridade dos arquivos. [Captura e parecer](../../src/media8_engine/visual_qa.py)
3. `render delivery` valida a autorização e a composição novamente no despacho. O Windows divide a timeline em chunks quando a duração em quadros supera o limiar configurado e o produtor roda Chromium, captura, áudio, H.264 e mux. A engine consome o SSE e transfere o MP4. A etapa final copia o MP4 ou faz a mixagem opcional. [Autorização](../../src/media8_engine/render_approval.py) · [Cliente de render](../../src/media8_engine/clients.py)
4. A QA técnica adquire `media8-qa` em separado. O wrapper chama `portao.py` em outro processo. O portão usa ffprobe, uma leitura FFmpeg para detecção de quadros pretos, uma passada para loudness, uma para envelope de áudio, uma para OCR amostrado a 3 fps e seeks para montar a folha. A rota inspecionada não executa `freezedetect`. RapidOCR tenta CUDA e a extração amostrada do helper usa FFmpeg sem `-hwaccel`. O wrapper local roda dentro da engine. [Wrapper](../../src/media8_engine/qa_gate.py) · [Portão](../../vendor_helpers/portao.py) · [Extração e OCR](../../vendor_helpers/conferir_dados.py)

### Método

A1 usa 18 s de fala real em 9:16, legendas e um cartão de vidro local. A2 preserva uma receita real de 69,56 s, com 12 cenas HTML, B-roll, camadas e áudio da timeline, a partir de cópias temporárias da receita e dos assets. Os nomes dos clientes e os arquivos de mídia ficam fora deste documento. A engine em container usa somente os diretórios temporários e fornece as rotas reais de compilação, captura, parecer, aprovação e render. A QA técnica é chamada separadamente após o `delivery` para medir a mesma função do portão por outro lease e obter a parede de cada bloco. O renderer paralelo usa o mesmo wrapper, a mesma instalação Chromium e o mesmo NVENC da produção, com diretórios próprios de projeto, saída e cache de extração.

A instrumentação temporária mede os limites dos métodos na engine e no portão. Os processos continuam executando as funções de produção disponíveis, com wrappers de cronômetro ao redor. A amostragem cruza GPU global (`nvidia-smi`), árvore do renderer Windows e cgroup do container da engine. A memória somada da árvore Windows pode contar páginas compartilhadas várias vezes. A amostragem de RAM/CPU começou após o início da primeira captura A1. As amostras iniciais de GPU dessa captura foram registradas.

### Primeira amostra A1

| Bloco | Parede (s) | VRAM pico (MiB) | GPU média/pico | NVENC pico | NVDEC pico | RAM pico (MiB) |
|---|---:|---:|---:|---:|---:|---:|
| Compilação | 1,26 | 2.021 | 2,2 / 3% | 0% | 2% | Sem amostra |
| Visual QA | 27,94 | 3.377 | 5,8 / 28% | 31% | 66% | 3.395, renderer parcial |
| Delivery | 27,60 | 3.447 | 5,8 / 27% | 50% | 72% | 5.381, renderer |
| QA técnica | 74,93 | 3.033 | 4,1 / 32% | 0% | 9% | 2.556, cgroup |

O draft rasterizou os mesmos 540 quadros verticais, 1080 × 1920 a 30 fps, que a entrega. Os **23,93 s** do stream do renderer representam um teto bruto de trabalho evitável (18,0% dos 132,86 s de parede medida), antes de contabilizar uma captura direta substituta. A captura de checkpoints levou outros 2,61 s na engine, com 1,35 s em três seeks FFmpeg. A QA técnica passou. O OCR consumiu 68,47 s, 91,4% do bloco. A detecção de quadros pretos, loudness, envelope, extração amostrada e folha somaram 3,89 s. Os leases ociosos ficaram em até 0,01 s no A1.

### A2 · Receita real, 69,56 s

A parede total foi de 274,77 s, incluindo parecer automático de ensaio (0,66 s) e registro de aprovação do fixture (2,82 s). Os pares nas colunas de recursos indicam média/pico. A CPU acumulada soma os segundos de execução dos processos, que podem exceder a parede por paralelismo. A RAM do render é RSS da árvore Windows, a da compilação e do portão é do cgroup da engine.

| Bloco | Parede (s) · % do total | VRAM global (MiB) | RAM (MiB) | GPU % | NVENC % | NVDEC % | CPU Windows / engine (s) |
|---|---:|---:|---:|---:|---:|---:|---:|
| Compilação | 9,79 · 3,6% | 2.169 / 2.281 | 854 / 861 | 3,7 / 6 | 0 / 0 | 5,9 / 9 | 0 / 1,29 |
| Visual QA | 112,22 · 40,8% | 3.163 / 4.473 | 3.569 / 6.797 | 7,2 / 18 | 1,6 / 28 | 34,3 / 92 | 634,52 / 5,89 |
| Delivery | 107,05 · 39,0% | 3.258 / 4.513 | 3.812 / 6.504 | 7,8 / 22 | 3,2 / 38 | 36,2 / 89 | 551,52 / 3,59 |
| QA técnica | 52,23 · 19,0% | 2.792 / 3.192 | 1.772 / 2.508 | 10,0 / 23 | 0 / 0 | 3,1 / 10 | 0 / 125,96 |

O draft levou 101,96 s no stream do renderer, 3,45 s de transferência local por HTTP e 4,41 s para extrair os checkpoints e montar a folha. O delivery levou 95,47 s no stream e 5,75 s de transferência. Ambos geraram 2.087 quadros em 1080 × 1920, 30 fps, quatro workers e quatro chunks, com `h264_nvenc` p1 no draft e p4 no delivery. A captura e o seek médios foram 101/6 ms e 113/6 ms. O stream duplicado do draft equivale ao teto bruto de 37,1% da parede do cenário. O cache de extração já estava quente no delivery, portanto esses tempos por si sós também carregam a diferença de cache. A espera dos leases arredondou para 0,00 s.

| Progresso observado no primeiro chunk (s) | Draft | Delivery |
|---|---:|---:|
| Compilação no produtor | 5,38 | 3,46 |
| Probe do Chromium | 3,51 | 3,27 |
| Extração de vídeo | 17,10 | 0,78 |
| Processamento de áudio | 9,59 | 2,53 |
| Captura | 62,55 | 67,98 |
| Encode | 5,24 | 9,25 |
| Montagem | 0,24 | 0,24 |

Os eventos do produtor agrupam operações de progresso, com chunks paralelos e etapas que podem se sobrepor. Os números dessa tabela não formam uma soma de parede nem uma separação exata entre abertura do browser e carregamento de assets. O portão registrou 41 ocorrências e reprovou o fixture. A medição inclui o caminho de verificação e ajuste de loudness da cópia. OCR de 209 frames somou 35,73 s (68,4% do portão), com 8,18 s na primeira imagem e 0,131 s por imagem nas demais. Detecção, classificação e reconhecimento reportaram 19,86/5,60/6,63 s internos. As três sessões ONNX listaram CUDA primeiro e CPU como fallback de operadores. Essa ordem confirma o provider disponível, sem atribuir cada operador à GPU. Extração de frames e montagem da folha levaram 2,25 s e 2,38 s.

### A3 · WebGL, 5 s

Cópia descartável de uma cena Three.js `k3d_explodida`, compilada como `webgl-heavy` em 1080 × 1920, 30 fps, 150 quadros. A parede combinada dos blocos medidos foi de 103,72 s, incluindo 1,16 s de parecer e aprovação. Mesmas convenções de recursos do A2.

| Bloco | Parede (s) · % do total | VRAM global (MiB) | RAM (MiB) | GPU % | NVENC % | NVDEC % | CPU Windows / engine (s) |
|---|---:|---:|---:|---:|---:|---:|---:|
| Compilação | 2,35 · 2,3% | 2.048 / 2.048 | 92 / 92 | 8,3 / 11 | 0 / 0 | 8,7 / 14 | 0 / 0,13 |
| Visual QA | 18,25 · 17,6% | 2.317 / 2.814 | 637 / 1.141 | 6,2 / 13 | 0,7 / 8 | 10,8 / 24 | 15,03 / 1,52 |
| Delivery | 15,54 · 15,0% | 2.370 / 2.809 | 720 / 1.124 | 4,1 / 8 | 1,6 / 12 | 9,7 / 28 | 16,91 / 0,13 |
| QA técnica | 66,40 · 64,0% | 2.449 / 2.852 | 1.389 / 2.224 | 3,1 / 27 | 0 / 0 | 3,4 / 12 | 0,02 / 85,40 |

Um worker, `h264_nvenc` p1/p4, captura/seek de 68/3 ms nos dois modos. A folha do draft levou 1,63 s e a transferência 0,12 s (delivery 0,17 s, cópia final 0,04 s). O portão passou. OCR 62,54 s, 94,2% do portão. O primeiro dos 15 frames levou 56,09 s e os demais 0,459 s em média. O tempo reportado pelos três modelos somou 5,77 s. A diferença entre tempo de parede e timers internos indica investigar o primeiro uso e o trabalho ao redor dos modelos, incluindo preparação de imagem, sincronização e configuração de sessões. A amostragem atual não identifica a causa desses 56,09 s.

| Estágio do produtor (s) | Draft | Delivery |
|---|---:|---:|
| Compilação do produtor, incluindo probe | 1,84 | 1,81 |
| Probe do Chromium, subconjunto | 0,10 | 0,10 |
| Extração de vídeo | 0,80 | 0,01 |
| Processamento de áudio | 1,13 | 1,13 |
| Preparação da captura | 0,94 | 0,78 |
| Captura de frames | 10,16 | 10,14 |
| Encode em paralelo à captura | 9,61 | 9,64 |
| Drenagem do encoder | 0,31 | 0,29 |
| Montagem | 0,19 | 0,20 |

### Frente A · Hipóteses e prioridades

A repetição A1r mediu 74,80 s nos seis blocos. Compilação/Visual QA/delivery/portão levaram 1,30/26,19/25,51/20,53 s (1,7/35,0/34,1/27,5%). VRAM global média/pico de 2.041/2.041, 2.436/3.428, 2.487/3.375 e 2.629/2.832 MiB. GPU média/pico de 2/2, 7,3/37, 7,3/32 e 6,4/20%. NVENC médio/pico de 0/0, 1,5/31, 3,3/50 e 0/0%. NVDEC médio/pico de 3,2/4, 24,1/89, 24,0/76 e 3,1/6%. RAM média/pico de 259/259, 1.701/3.737, 1.889/3.723 e 1.205/1.785 MiB. CPU acumulada Windows/engine de 0/0,10, 92,08/3,10, 86,03/0,92 e 0/56,69 s. O portão passou nas duas rodadas A1. Na repetição, OCR caiu de 68,47 para 15,19 s, com 8,17 s no primeiro frame e 0,131 s nos demais. Isso mostra variabilidade do primeiro uso, sem estabelecer sua causa. O draft e o delivery ficaram na mesma ordem de grandeza. A1r usou NVENC p1/p4 e captura/seek 71/4 e 80/4 ms. O draft levou 22,39 s no stream, 0,89 s na transferência e 2,46 s na folha. Delivery levou 22,64 s no stream, 1,69 s na transferência e 0,29 s na cópia final.

1. **OCR e primeiro uso do portão.** O OCR foi 91,4% da QA técnica no A1, 68,4% no A2 e 94,2% no A3. O piloto deve separar startup do processo, carregamento das sessões, primeira imagem, pré/pós-processamento, placement dos operadores e inferência a quente. Comparar processo reaproveitável sob lease, lotes adequados à memória e saída de subprocesso quando outra operação pedir GPU. Usar a QA atual como oráculo para caixas, alertas e desfecho. Medir NVDEC para extração só depois de isolar a diferença de parede atribuível à decodificação. O portão chegou a 2.556 MiB de cgroup no A1. Medir incremental sobre o cgroup base antes de fixar uma nova reserva.
2. **Rasterização integral do draft.** Em A1/A2/A3, 23,93/101,96/15,55 s de stream correspondem a 18,0/37,1/15,0% do caminho medido. O piloto deve capturar checkpoints diretamente na composição, em ordem temporal e com avanço determinístico, preservando preview completo quando for evidência pedida. Validar o mesmo `composition_hash`, tempos, enquadramento, camadas e estado de GSAP/WebGL em cada checkpoint, incluindo pre-roll onde ele for necessário. O draft atual usa a mesma geometria e FPS do delivery, com diferente ajuste do encoder. A prova atual cobre render integral e o custo dos seeks. A equivalência da captura pontual exige um A/B específico.
3. **Captura e extração no cenário real.** No primeiro chunk do A2, captura foi 62,55/67,98 s. A extração caiu de 17,10 para 0,78 s com o cache já populado. NVDEC chegou a 92%, NVENC a 38% e GPU util a 22%; a captura e o custo acumulado em CPU merecem teste separado de browser/extração com 1, 2 e 4 workers e cache frio/quente. A eficiência de GPU costuma depender do caminho inteiro, incluindo áudio, CPU do browser e I/O. As filas medidas ociosas ficaram em 0,00–0,01 s e não explicam a demora.

O delivery aprovado e a QA técnica têm contratos próprios. A QA analisa o MP4 efetivamente produzido, inclusive áudio, sinais de quadros pretos e texto fora da área. A proposta é manter a verificação dessa saída e medir uma passada local compartilhada de decodificação quando as verificações conservarem a mesma amostragem e semântica. Um cache de frames atravessando a revisão e a aprovação adicionaria invalidação, armazenamento e risco de conferir a revisão errada. Priorizar OCR e captura pontual. Eventual checagem de congelamento precisa de caso de teste próprio, por ser uma ampliação do contrato da rota medida.

## Frente B · WhisperX

A engine oferece `transcribe` síncrono e `--async --batch`. Cada chamada adquire um lease `whisperx` e o libera após a resposta e a tentativa de apagar o job remoto. O agrupamento de jobs acompanha a fila. O satélite mantém um subprocesso entre requisições, com TTL ocioso de 30 s. A chave de cache do ASR considera modelo, idioma, compute type, VAD e prompt. O alinhador é cacheado pelo idioma detectado. Quando a diarização é solicitada, o pipeline libera ASR e alinhador antes de executar a diarização, que é opcional e vem desabilitada na engine. [Cliente WhisperX](../../src/media8_engine/clients.py) · [Reservas do scheduler](../../src/media8_engine/scheduler.py)

### Método e medidas

Seis recortes de fala real em português, três curtos (42–55 s) e três médios (123–205 s). Também se preservou uma janela independente para cada rodada do processo instrumentado. Ambos usaram a implementação do serviço instalado, pesos montados em leitura, `large-v3-turbo`, `float16`, VAD Silero, batch 16 e alinhamento PT. O controle descarregou os modelos depois de cada arquivo, mantendo o Python e o runtime CUDA no processo. A variante quente preservou o `ModelCache` até o fim. Os seis textos e vetores de palavras, timestamps e scores coincidiram exatamente entre os dois braços.

| Arquivo | Áudio (s) | Preparo quente (s) | Carga ASR/align quente (s) | Inferência ASR/align quente (s) | Total quente (s) | Carga ASR/align controle (s) | Inferência ASR/align controle (s) | Total controle (s) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| B1 | 42 | 0,41 | 4,73 / 2,23 | 15,99 / 1,68 | 25,06 | 3,43 / 1,48 | 15,62 / 1,77 | 22,69 |
| B2 | 52 | 0,42 | 0 / 0 | 0,77 / 0,54 | 1,73 | 1,37 / 0,64 | 0,83 / 0,55 | 3,87 |
| B3 | 55 | 0,39 | 0 / 0 | 0,77 / 0,46 | 1,61 | 1,36 / 0,65 | 0,88 / 0,48 | 3,81 |
| B4 | 123 | 0,83 | 0 / 0 | 1,58 / 1,16 | 3,58 | 1,34 / 0,59 | 1,82 / 1,20 | 5,70 |
| B5 | 160 | 0,82 | 0 / 0 | 1,96 / 1,73 | 4,51 | 1,50 / 0,72 | 2,16 / 1,58 | 6,91 |
| B6 | 205 | 1,09 | 0 / 0 | 2,34 / 1,83 | 5,25 | 1,49 / 0,71 | 3,49 / 1,98 | 8,72 |

O total do lote passou de 51,70 para 41,75 s (19,3%), com importação Python de 11,05–14,84 s fora do total. No primeiro arquivo, a interferência do aquecimento se concentra na primeira inferência muito mais do que na leitura dos pesos. Nos cinco seguintes, o tempo médio caiu de 5,80 para 3,34 s, economia de 2,46 s por corte. A carga repetida de ASR e alinhamento respondeu por 2,08 s dessa diferença. A escrita observada levou 2,5–7,6 ms por JSON, e a chamada de liberação/GC levou 0,38–0,47 s. A prova de liberação total deve usar a saída do subprocesso, já que a VRAM ainda estava acima da base na última amostra durante a liberação.

| Lote | Carga por episódio (s) | Sessão quente (s) | Economia |
|---|---:|---:|---:|
| 10 cortes | 77,28 | 55,10 | 22,18 s · 28,7% |
| 30 cortes | 193,33 | 121,87 | 71,46 s · 37,0% |

A projeção usa 25,06 s de primeiro arquivo em ambos os braços e repete a média medida de B2–B6. Exclui fila, HTTP, importação e nova partida de processo após preempção. Ela mede a oportunidade sobre recargas evitáveis. O serviço já tem esse benefício quando os jobs mantêm o cache compatível e entram com menos de 30 s de intervalo.

Na rodada quente, a VRAM global partiu de 2.205 MiB, ficou em aproximadamente 6.371–6.586 MiB durante a retenção e atingiu 7.754 MiB no pico. O incremento máximo em relação à base inicial foi 5.549 MiB. RAM de cgroup chegou a 5.284 MiB, com GPU média entre 4,1% e 37,8% por arquivo e pico de 100%. NVENC ficou em 0%. NVDEC ficou em 0–4% globais, compatível com o ruído da amostragem de uma transcrição que lê AAC. A reserva atual é 4.800 MiB de VRAM / 4.500 MiB de RAM. Diarização ficou desabilitada pelo contrato padrão. A medida de VRAM é global e serve para dimensionar margem, sem atribuição exclusiva de todas as alocações ao WhisperX.

| Modo | Arquivo | VRAM média/pico (MiB) | RAM média/pico (MiB) | GPU média/pico | CPU cgroup (s) |
|---|---|---:|---:|---:|---:|
| Quente | B1 | 4.029 / 6.366 | 3.396 / 5.240 | 4,1 / 40% | 25,75 |
| Quente | B2 | 6.421 / 6.644 | 5.247 / 5.253 | 33,0 / 86% | 2,18 |
| Quente | B3 | 6.420 / 6.630 | 5.252 / 5.263 | 33,4 / 90% | 1,65 |
| Quente | B4 | 6.567 / 7.139 | 5.262 / 5.264 | 36,9 / 100% | 4,38 |
| Quente | B5 | 6.761 / 7.514 | 5.271 / 5.277 | 32,0 / 100% | 5,41 |
| Quente | B6 | 6.822 / 7.754 | 5.274 / 5.284 | 37,8 / 100% | 6,17 |
| Controle | B1 | 4.070 / 6.328 | 1.104 / 2.156 | 4,7 / 82% | 24,21 |
| Controle | B2 | 3.998 / 6.277 | 1.835 / 3.056 | 20,8 / 78% | 5,57 |
| Controle | B3 | 3.971 / 6.410 | 1.867 / 2.968 | 16,4 / 96% | 5,23 |
| Controle | B4 | 4.485 / 7.111 | 1.760 / 3.078 | 24,0 / 100% | 9,50 |
| Controle | B5 | 4.536 / 6.658 | 1.766 / 3.045 | 27,0 / 100% | 11,57 |
| Controle | B6 | 4.704 / 7.160 | 1.730 / 3.087 | 24,6 / 100% | 16,74 |

**Decisão B.** Go para expor cache hit/miss e tempos por estágio e para pilotar propriedade exclusiva da GPU com descarga cooperativa entre arquivos. No-Go para reescrever ASR ou adicionar paralelismo sem medir capacidade. No piloto, começar com uma sessão por chave de cache e reservar provisoriamente 6.000 MiB de VRAM e 6.000 MiB de RAM, com confirmação de folga na RTX antes de fixar limites. Reter ambos os modelos apenas enquanto a janela tiver direito à GPU. Um render ou outro serviço já enfileirado interrompe o despacho de novos arquivos, aguarda o atual, confirma a saída do subprocesso e recebe o lease. O lote continua do próximo arquivo por ordem e sem repetir resultados confirmados. Validar 10 e 30 cortes, equivalência de palavras/timestamps e concorrência GPU zero entre serviços. Reportar a latência de preempção separada da média de transcrição.

## Matriz de decisão

Todas as metas percentuais abaixo são critérios de piloto a aprovar. A coleta atual fornece a comparação inicial e a ordem de trabalho.

| Ordem | Proposta | Decisão | Critério para promover |
|---|---|---|---|
| 1 | Instrumentação estruturada por job nas duas frentes | **Go** | Tempos de fila/lease, Chromium/asset/captura/encode/mux/transferência, OCR e ASR/align com cache hit, cold start e fallback. Parede concilia etapas exclusivas e anota sobreposição, inclusive por chunk. Registrar p50/p95 e backend efetivo, sem mídia ou credenciais nos eventos. Custo em parede de até 2% no teste repetido. Estimativa de esforço inicial de 2–4 dias de engenharia. |
| 2 | Diagnóstico e piloto de OCR quente sob lease | **Go** | Medir 5 repetições frias e quentes por cena e reduzir p95 do portão em pelo menos 25% no conjunto fixo. Preservar o desfecho em A1/A3 e as ocorrências esperadas do A2. Registrar tempo da primeira inferência, conversão, fallback, sessões e recursos. Validar encerramento antes de ceder GPU. |
| 3 | Checkpoints sem render integral para Visual QA | **Go para piloto, condicionado à equivalência** | Produzir evidências no mesmo hash e nos mesmos tempos. Aprovação visual lado a lado em A1/A2/A3 e redução de pelo menos 25% na parede da captura no A2. Testar replay temporal, áudio quando necessário para revisão, motion blur e cenas stateful. Preservar preview integral como modo suportado. |
| 4 | WhisperX em lotes com ownership exclusivo e preempção | **Go para piloto** | Saída idêntica em lotes reais de 10 e 30. Medir p95 de espera do próximo satélite e demonstrar que nenhuma nova mídia inicia após pedido de preempção. O limite de espera é o término do arquivo ativo mais a descarga, medidos separadamente. Demonstrar recuperação após cancelamento, falha e timeout, com VRAM devolvida e zero solapamento entre serviços. Comparar com o cache atual já quente e com o controle de recarga. |
| 5 | Ajuste de workers, cache de extração e NVDEC no portão | **Medir antes** | A/B com diferentes codecs e taxas, matriz de 1/2/4 workers e cache frio/quente. Preservar os frames e timestamps conferidos, registrar pressão de RAM e fallback, promover apenas com redução estável de parede. |
| 6 | Reusar frames do draft no delivery ou validar prévia como se fosse a saída final | **No-Go** | O custo de invalidar por composição e o risco de verificar um artefato diferente do entregue superam o ganho já medido. |
| 7 | Paralelizar serviços de GPU ou reescrever a inferência WhisperX | **No-Go** | A carga quente medida preserva os resultados com o pipeline instalado. Um novo desenho requer evidência de gargalo adicional e isolamento compatível com 12 GiB. |

## Purga e integridade

A consulta pré-GPU exigiu scheduler livre, fila vazia, zero jobs ativos e zero renders/chunks no renderer de produção. As operações usaram a engine e o renderer paralelos e a imagem instalada do WhisperX em container descartável com pesos em leitura. A coleta reutilizou as imagens existentes. A QA técnica e todos os outputs foram para o armazenamento temporário. A comparação repetiu as consultas após encerrar os containers e o renderer de teste. O diretório de trabalho foi então removido e a ausência foi confirmada no filesystem, assim como o fechamento das portas dos ensaios.

| Verificação | Antes | Depois da purga |
|---|---|---|
| Projetos reais no SSD | 158 pastas, 11.184 entradas | 158 pastas e inventário idêntico, 0 projetos de teste |
| Perfis no SSD | 4.717 entradas de `ref-profile`, 35 de `Brand-Kit` | Inventários idênticos |
| SQLite de produção | 628 jobs, `quick_check = ok` | Mesma lista de IDs, 628 jobs, `quick_check = ok` |
| RustFS `m8studio-warm` / `m8studio-cold` | 1.679 objetos em 24 prefixos / 0 objetos | Inventário de chaves, tamanhos e ETags idêntico, 0 objetos de teste |
| Docker de produção | 10 containers ativos | Mesmos IDs, imagens, horários de início e contadores de reinício |
| Renderer de produção | PID 15912 desde 11/12/2026 13:34:48 BRT | Mesmo PID e início |
| Recursos de teste | 0 antes de criar | 0 containers, redes, volumes, imagens, diretórios temporários ou portas de teste abertas |
| Espaço livre C: | 106.133.458.944 bytes | 105.400.180.736 bytes |
| Espaço livre D: | 378.957.058.048 bytes | 378.957.058.048 bytes |
| Espaço livre G: | 28.335.308.800 bytes | 28.335.284.224 bytes |
| `m8.py check` ao encerrar | Consulta inicial de ociosidade separada | **6/6 verdes** · bgremover, WhisperX, REA-Video, HyperFrames Studio, HyperFrames renderer e downloader. Engine 1.1.0, cliente 1.1.1 |

Os inventários do SSD comparam nomes relativos, tamanhos e datas de modificação. A verificação do SQLite compara a lista de IDs e a checagem de integridade. O espaço livre é global ao host e pode variar por atividade externa à coleta. A prova de remoção é a ausência dos recursos identificados; o C: recuperou 3.752.194.048 bytes entre a última leitura com o diretório temporário presente e a verificação posterior. A entrega neste checkout consiste neste documento e na entrada do índice de planos.
