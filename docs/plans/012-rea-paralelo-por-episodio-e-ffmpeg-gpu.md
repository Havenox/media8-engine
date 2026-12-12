# Plano 012 — REA paralelo por episódio e FFmpeg na GPU

**Estado** · Proposta de investigação e benchmark na RTX 5070 do Havenox-PC.

## Objetivo

Processar episódios da mesma série em paralelo, persistir as evidências assim que cada episódio terminar e publicar **um único ref-profile consolidado por série**. Usar o mesmo mecanismo para listas avulsas de vídeos. Medir quanto NVDEC e o redimensionamento na GPU reduzem o tempo total de uma série de 50 episódios.

## Estado atual

O fluxo de série aguarda cada episódio antes de enviar o próximo. O scheduler admite uma reserva de REA por vez, e o serviço rea-video consome sua fila com um único subprocesso ativo. O agrupamento em lotes permite acompanhar várias séries e alternar entre elas. Para executar dois episódios simultaneamente, as três camadas precisam admitir concorrência. [Fluxo de série](../../src/media8_engine/rea_series.py), [scheduler](../../src/media8_engine/scheduler.py), [Plano 010](../implementations/plano-010-cancelamento-e-ref-profile-serie.md)

A publicação de série já usa um manifesto ordenado e evidências reutilizáveis por episódio. Esse contrato é a base da proposta. [Arquitetura da engine](../architecture.md)

## Evidências e sequência de investigação

Nos 17 episódios observados, a mediana interna do REA foi 165,79 s. A telemetria do host registrou 11.541–11.706 MiB durante o estágio de stems e, em muitas amostras de vídeo, OCR e métricas, 1%–13% de utilização de GPU. Esses contadores são globais da placa e a atribuição da memória a uma alocação específica requer um ensaio isolado. A reserva declarada do REA era 1.500 MiB.

O subprocesso persistente pode permanecer ativo entre trabalhos. A sessão ONNX de stems é recriada a cada chamada de separação, e o OCR mantém cache por processo e idioma. A instrumentação deve distinguir inicialização do processo, inicialização da sessão, inferência e descarregamento.

Primeiro, medir e conter o pico de memória e testar as variantes de vídeo com um worker. Depois, comparar estágios quentes em micro-ondas e pipeline contínuo, com estados, reservas e progresso por episódio. Render e QA na fila devem sinalizar drenagem. A onda deve concluir apenas o trabalho admitido no checkpoint, liberar a VRAM antes de entregar a GPU e retomar automaticamente depois.

### Tolerâncias a aplicar antes do benchmark

- Usar os mesmos bytes e opções editoriais em todas as variantes. Selecionar um episódio curto, um longo e um denso em texto a partir das evidências existentes.
- Preservar a quantidade de cortes. Para cada corte correspondente, tolerar desvio de até um frame da fonte e usar PTS real em mídia VFR.
- Preservar as faixas de texto legíveis do baseline. Exigir pelo menos 95% de concordância de texto normalizado por faixa correspondente e comparar início e fim com tolerância de um passo de amostragem do OCR. Avaliar separadamente faixas novas ou ausentes.
- Validar contagem, tamanho e SHA-256 dos artefatos no destino antes de limpar o temporário. Comparar os stems em PCM, com a mesma duração e erro RMS relativo de até 1% na amostra de referência.
- Medir o pico de GPU com ocioso antes/depois e registrar granularidade da amostragem. Mudanças na arena ONNX não equivalem a um teto geral de VRAM.

### Medições isoladas da primeira rodada

O job de diagnóstico usou o áudio do Ether2050 ep. 04 (87,053 s), a RTX 5070 e ONNX Runtime 1.23.2. O modelo MDX-Net pesa 66.759.214 bytes. A métrica de VRAM é da GPU inteira e inclui o consumo de base do host.

| Configuração MDX-Net | Inicialização (s) | Separação total (s) | Pico VRAM (MiB) | Pico GPU |
|---|---:|---:|---:|---:|
| Lote 4, configuração atual | 1,147 | 56,513 | 10.964 | 99% |
| Lote 1, demais opções iguais | 0,386 | 52,134 | 3.943 | 59% |
| Lote 4, arena `kSameAsRequested` | 0,346 | 52,292 | 11.718 | 99% |
| Lote 4, arena 7.000 MiB, cuDNN heurístico sem workspace máximo | 0,329 | 53,499 | 8.018 | 89% |

O aumento ocorre na execução, depois do carregamento da sessão. Manter lote 4 e mudar só a estratégia de expansão reproduziu o pico observado em produção. Reduzir o lote para 1 eliminou 7.021 MiB do pico em relação ao controle e reduziu o tempo de separação nessa amostra. O RMS do instrumental mudou 0,00165% e o número de amostras permaneceu igual. O SHA-256 do PCM mudou com lote 1. As três variantes de lote 4 produziram o mesmo SHA-256. O ensaio com cuDNN e limite de arena muda três opções em conjunto, portanto não isola a contribuição de cada uma.

| Vídeo | CPU fria / aquecida (s) | NVDEC fria / aquecida (s) | NVDEC + `scale_cuda` fria / aquecida (s) |
|---|---:|---:|---:|
| Ether2050 ep. 04 | 5,46 / 5,35 | 10,22 / 10,21 | 15,08 / 10,31 |
| Amanak ep. 03 | 8,41 / 8,71 | 16,26 / 16,28 | 16,89 / 16,93 |
| Ether2050 ep. 07 | 9,99 / 9,47 | 15,66 / 15,80 | 17,45 / 17,36 |

Esta comparação mede detecção de cortes e duas passagens de decodificação amostrada em BGR e cinza. As rodadas aquecidas repetiram a entrada no mesmo processo. NVDEC com escala por CPU produziu os mesmos cortes e os mesmos bytes nas passagens amostradas. `scale_cuda` mudou os pixels nas passagens e detectou 64 cortes em Amanak ep. 03, ante 65 no controle. A repetição com NVML confirmou que as três amostras são VP9. A utilização de decoder foi de 23–24% com NVDEC e 22% com `scale_cuda`, ante 1–6% de base no controle. A VRAM global ficou em até 1.346 MiB na CPU, 1.597 MiB em NVDEC e 1.922 MiB com `scale_cuda`. A repetição manteve a ordem de desempenho e o resultado de cortes. O caminho de software para essas passagens permanece habilitado.

O RapidOCR 1.4.4 inclui detecção (4.745.517 bytes), reconhecimento (10.857.958 bytes) e classificação de orientação (585.532 bytes). A distribuição OpenCV 4.14.0 instalada retorna zero dispositivos CUDA e nenhum alvo DNN CUDA. O YuNet instalado pesa 232.589 bytes. Nenhum peso BandIt ou ASR foi encontrado nos diretórios de pesos do serviço.

### Comparação ponta a ponta inicial

No Ether2050 ep. 04, as duas configurações geraram 34 planos, 119 cues de OCR e 395 artefatos. Os cortes e os cues coincidiram, assim como o SHA-256 dos 68 JPEGs de início e fim de plano nas rodadas fria e aquecida. A extração agrupada substituiu 68 invocações por uma passagem de FFmpeg e uma consulta de timestamps. A parede total mudou pouco porque as extrações originais se sobrepunham às métricas na mesma execução.

| Configuração | Rodada | Parede (s) | Stems (s) | Packaging OCR (s) | Métricas de planos (s) | Pico RAM do cgroup (MiB) |
|---|---|---:|---:|---:|---:|---:|
| Controle, lote 4 e seeks individuais | Fria | 159,60 | 54,46 | 33,02 | 47,25 | 2.476 |
| Controle, lote 4 e seeks individuais | Aquecida | 95,94 | 5,87 | 19,64 | 2.804 |
| Lote 1 e extração agrupada | Fria | 157,37 | 53,99 | 32,31 | 45,66 | 2.279 |
| Lote 1 e extração agrupada | Aquecida | 98,34 | 5,81 | 19,92 | 47,16 | 2.534 |

A variante agrupada atingiu 3.509 MiB de VRAM na rodada fria e 3.918 MiB na aquecida. A coleta da linha de controle não capturou NVML no ensaio ponta a ponta devido ao valor da variável de ambiente do container isolado. A tabela MDX-Net acima contém o controle pareado com VRAM. O carregamento da sessão na primeira execução completa levou 0,39 s. A fase de inferência medida a frio levou 49,92 s no controle e 49,53 s na variante de lote 1. Na rodada aquecida do controle, o tempo de inferência caiu para 1,66 s mesmo com uma nova sessão. Esse resultado indica aquecimento de runtime dentro do processo e justifica medir o benefício adicional de reter a mesma sessão.

Na rodada fria do controle, o RapidOCR mediu 23,69 s em chamadas que incluem inferência e pré/pós-processamento, dos 33,02 s de packaging. Detecção, classificação e reconhecimento reportaram CUDA ativo. O YuNet levou 1,65 s de inferência dos 47,25 s de métricas de planos. A fase de OCR por plano consumiu 0,01 s nessa amostra porque reutilizou as leituras da passagem de vídeo inteiro.

As chamadas de fluxo óptico PyrLK em `features.py` somaram 1,36–1,83 s nas quatro rodadas do Ether2050 ep. 04. O serviço mede esse tempo separado da leitura e seleção dos quadros. O RapidOCR chama a detecção por quadro e agrupa recortes de texto na etapa de reconhecimento. O ganho validado nesta entrega vem de limitar a inferência MDX-Net, agrupar a extração de quadros e sobrepor episódios na fase de vídeo.

### Escolha da topologia

Nos três episódios, abrir uma sessão MDX-Net por arquivo levou 62,89 s com o mesmo processo aquecido e prefetch de áudio. Manter uma única sessão levou 63,00 s. A inicialização acumulada caiu de 0,62 s para 0,38 s, mas a primeira inferência ainda consumiu aproximadamente 51 s nas duas variantes. A sessão quente reduz carga repetida. A oportunidade de vazão medida está na fase de vídeo.

Com Ether2050 04 e 07, a onda isolada levou 380,14 s com um worker de vídeo e 292,30 s com dois, redução de 23,1%. Os dois processos começaram com 0,04 s de diferença e tiveram 132,74 s de sobreposição. O pico compartilhado do container de dois workers foi 5.436 MiB de RAM e 2.451 MiB de VRAM global na fase de vídeo. A fase serial de áudio atingiu 3.492 MiB de VRAM global. Esses valores sustentam duas vagas de vídeo por janela, uma vaga de áudio e descarregamento explícito entre fases e antes de ceder a GPU a outro serviço. A configuração de quatro episódios por onda limita temporários e reuniões de trabalho, com drenagem entre episódios quando chega um render.

## Protótipo de concorrência

1. **Orquestrador.** Manter um job pai por série e representar cada episódio como uma unidade com estado persistido. Enviar até N episódios por vez, inclusive da mesma série. Aplicar o mesmo limite global a uma lista avulsa. Manter a posição no manifesto separada da ordem em que os episódios terminam.
2. **Scheduler.** Tornar configurável o limite global de REAs ativos. Começar com 1 e 2, com limites de CPU, RAM e VRAM medidos. Toda admissão continua passando pelo scheduler. Preservar a política de exclusão entre REA, render e outros serviços de GPU.
3. **Worker rea-video.** Prototipar dois subprocessos com execução e cancelamento isolados por episódio. Medir o custo de manter dois processos e seus modelos carregados. Se dois episódios completos disputarem os mesmos recursos e a vazão cair, testar a sobreposição de etapas, como preparar quadros do próximo episódio enquanto o atual faz OCR.
4. **Persistência e retomada.** Gravar o breakdown, os artefatos e os hashes assim que cada episódio terminar. Validar contagem, tamanho e SHA-256 antes de limpar temporários. Reaproveitar evidências compatíveis após interrupção. Um episódio concluído deve continuar acessível durante a retomada dos demais.
5. **Publicação.** Após obter a cobertura exigida, ordenar pelo manifesto e publicar atomicamente uma revisão consolidada com escopo de série. As evidências individuais continuam internas e consultáveis pelo perfil publicado. Com cobertura incompleta, preservar a retomada e exigir a autorização de publicação parcial prevista no contrato atual.

## Benchmark de FFmpeg na RTX 5070

Usar os mesmos arquivos e opções de análise em todas as variantes. Medir cada variante com **1 e 2 workers**.

| Variante | Alteração | Medição principal |
|---|---|---|
| A · Referência | Extração atual de quadros | Tempo de referência por etapa e por lote |
| B · NVDEC | Decodificação por hardware, seguida de transferência dos quadros para a CPU | Ganho após contabilizar a transferência |
| C · NVDEC e scale_cuda | Decodificação e redimensionamento na GPU antes da transferência | Ganho total e redução do volume transferido |

Confirmar o uso efetivo de NVDEC para os codecs testados dentro do container. Registrar os casos de fallback e seus motivos. Avaliar NVENC somente em etapas que geram vídeo comprimido. Se a análise de quadros continuar sendo o gargalo, medir se vale migrar etapas específicas para CUDA antes de ampliar o escopo. [Guia da NVIDIA para FFmpeg com GPU](https://docs.nvidia.com/video-technologies/video-codec-sdk/13.1/ffmpeg-with-nvidia-gpu/index.html)

### Protocolo de teste

- Usar um conjunto fixo de episódios curtos, longos e com bastante texto na tela. Repetir as medições com worker frio e aquecido. Manter cache e versões comparáveis entre variantes e registrar as condições de cada rodada.
- Validar a configuração vencedora em 50 episódios ou apresentar projeção calibrada com uma série real executada de ponta a ponta. Submeter um render durante o lote e verificar a fila, a exclusão e a retomada conforme a política do scheduler.
- Registrar tempo de parede do lote, episódios por hora, espera e execução por episódio, duração por etapa, pico de VRAM, uso de CPU e GPU, atividade de disco, falhas e fallbacks.
- Comparar timestamps e quantidade de cortes, cobertura de OCR e integridade dos artefatos. Documentar as tolerâncias antes da comparação e justificar as diferenças observadas.

## Critérios de aceite

- [x] Uma única série demonstra dois episódios realmente em execução ao mesmo tempo. O registro de início e término dos workers comprova a sobreposição.
- [x] Cada episódio disponibiliza suas evidências ao concluir. A regressão automatizada força a conclusão fora de ordem e verifica a publicação na ordem do manifesto.
- [x] Cancelamento e retomada reais preservam os episódios concluídos e publicam uma única revisão consolidada.
- [x] A limpeza dos jobs remotos foi confirmada no ensaio real. Os testes verificam os hashes e o acesso às evidências do perfil consolidado.
- [x] A configuração recomendada reduziu o tempo da onda controlada e da série completa. Os ensaios verificaram cortes, OCR, hashes e a prioridade de um render na fila.

A entrega da investigação deve incluir resultados brutos e comparativos da RTX 5070, limite de concorrência recomendado e decisão sobre NVDEC, scale_cuda e sobreposição de etapas.

Os ensaios de preempção, retomada e implantação estão registrados no [relatório de implementação](../implementations/plano-012-rea-otimizacao-gpu-e-lote-por-estagio.md).
